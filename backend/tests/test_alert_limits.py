"""V2.43 专项：预警限频（每日上限 / 只提醒一次 / 分钟桶去重）、健康校验迁移版本与 SSE 帧序号。"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import create_async_engine

from cross_market.modules.alerts.application.evaluation import (
    beijing_day_start,
    trigger_bucket,
)
from cross_market.modules.alerts.domain.engine import Rule, Sample, State, evaluate
from cross_market.modules.market_data.application.stream import QuoteStreamSession
from cross_market.modules.system.infrastructure.probes import InfrastructureProbes
from cross_market.shared.config import Settings
from cross_market.shared.database import SCHEMA_REVISION

ROOT = Path(__file__).resolve().parents[1]


def _rule(**kwargs) -> Rule:
    defaults = dict(
        rule_type="PRICE_CROSS_UP",
        threshold=Decimal("100"),
        reset_threshold=Decimal("99"),
        cooldown_seconds=0,
    )
    defaults.update(kwargs)
    return Rule(**defaults)


def _state(**kwargs) -> State:
    values = dict(
        phase="ARMED",
        last_value="99.5",
        last_sample_key="old",
        last_received_at=datetime(2026, 11, 29, 1, 0, tzinfo=UTC),
    )
    values.update(kwargs)
    return State(**values)


def _sample(value="101", key="new", at=None) -> Sample:
    return Sample(Decimal(value), key, at or datetime(2026, 11, 29, 1, 1, tzinfo=UTC))


def test_once_rule_triggers_only_first_time():
    now = datetime(2026, 11, 29, 1, 1, tzinfo=UTC)
    first = evaluate(_rule(once=True), _state(), _sample(at=now), now)
    assert first.triggered is True
    assert first.state.trigger_count == 1

    # 复位后再次穿越也不能重复提醒：只提醒一次。
    armed = _state(trigger_count=1)
    second = evaluate(_rule(once=True), armed, _sample(key="again"), now + timedelta(minutes=5))
    assert second.triggered is False
    assert second.state.evaluation_status == "ONCE_REACHED"


def test_daily_limit_blocks_after_threshold_but_zero_means_unlimited():
    now = datetime(2026, 11, 29, 1, 1, tzinfo=UTC)
    capped = evaluate(_rule(max_triggers_per_day=3), _state(), _sample(), now, triggers_today=3)
    assert capped.triggered is False
    assert capped.state.evaluation_status == "DAILY_LIMIT"

    allowed = evaluate(_rule(max_triggers_per_day=3), _state(), _sample(), now, triggers_today=2)
    assert allowed.triggered is True

    unlimited = evaluate(_rule(max_triggers_per_day=0), _state(), _sample(), now, triggers_today=99)
    assert unlimited.triggered is True


def test_quiet_window_takes_precedence_over_limits():
    # 北京时间 23:30 位于 23:00–08:30 静默窗内。
    now = datetime(2026, 11, 29, 15, 30, tzinfo=UTC)
    result = evaluate(
        _rule(quiet_start="23:00", quiet_end="08:30", once=True),
        _state(last_received_at=now - timedelta(minutes=1)),
        _sample(at=now),
        now,
    )
    assert result.triggered is False
    assert result.state.evaluation_status == "QUIET"


def test_bucket_and_day_start_use_beijing_time():
    now = datetime(2026, 11, 29, 2, 30, tzinfo=UTC)  # 北京 10:30
    assert trigger_bucket(now) == "20261129103000"
    # 北京 2026-11-29 00:00 == UTC 2026-11-28 16:00
    assert beijing_day_start(now) == datetime(2026, 11, 28, 16, 0, tzinfo=UTC)


def test_0017_migration_columns_index_and_downgrade_guard(tmp_path):
    path = tmp_path / "alerts-0017.db"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = f"sqlite+aiosqlite:///{path}"
    command.upgrade(config, "head")
    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as connection:
        # 用常量比对，避免每加一个迁移就要改一次断言。
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == SCHEMA_REVISION
        rule_cols = {row[1] for row in connection.execute(text("PRAGMA table_info(t_alert_rule)"))}
        assert {"max_triggers_per_day", "once"} <= rule_cols
        log_cols = {row[1] for row in connection.execute(text("PRAGMA table_info(t_alert_log)"))}
        assert "trigger_bucket" in log_cols
        indexes = {row[1] for row in connection.execute(text("PRAGMA index_list(t_alert_log)"))}
        assert "uq_alert_log_rule_bucket" in indexes

        insert = text(
            "INSERT INTO t_alert_log (id, rule_id, rule_version, trigger_number, rule_name, "
            "security_id, symbol, rule_type, mode, value, threshold, reason, sample_key, "
            "trigger_bucket, rule_snapshot, quote, created_at) VALUES "
            "(:id, 'r1', 1, :n, 'x', 's1', 'CN:600519', 'PRICE_CROSS_UP', 'OBSERVATION', '1', "
            "'1', 'r', 'k', '202611291030', '{}', '{}', '2026-11-29 02:30:00')"
        )
        connection.execute(insert, {"id": "e1", "n": 1})
        with pytest.raises(sa.exc.IntegrityError):
            connection.execute(insert, {"id": "e2", "n": 2})

    # 已启用限频配置时拒绝降级，避免静默丢配置。
    engine.dispose()

    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO t_alert_rule (id, name, security_id, rule_type, mode, threshold, "
                "reset_threshold, cooldown_seconds, max_triggers_per_day, once, enabled, "
                "is_deleted, version, created_at, updated_at) VALUES ('r1', 'x', 's1', "
                "'PRICE_CROSS_UP', 'OBSERVATION', '1', '0', 300, 0, 1, 0, 0, 1, "
                "'2026-11-29 02:30:00', '2026-11-29 02:30:00')"
            )
        )
    engine.dispose()
    with pytest.raises(RuntimeError, match="拒绝降级"):
        command.downgrade(config, "0016")


def test_schema_revision_matches_latest_migration():
    revisions = {}
    referenced = set()
    for path in (ROOT / "migrations" / "versions").glob("*.py"):
        body = path.read_text(encoding="utf-8")
        revision = re.search(r'^revision = "([^"]+)"', body, re.MULTILINE)
        down = re.search(r'^down_revision = "([^"]+)"', body, re.MULTILINE)
        if revision:
            revisions[revision.group(1)] = path.name
        if down:
            referenced.add(down.group(1))
    heads = set(revisions) - referenced
    assert len(heads) == 1, f"迁移存在多个 head：{heads}"
    assert heads.pop() == SCHEMA_REVISION


async def test_mysql_probe_flags_unapplied_migration(tmp_path):
    path = tmp_path / "probe.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    async with engine.begin() as connection:
        await connection.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32))"))
        await connection.execute(text("INSERT INTO alembic_version VALUES ('0016')"))
    probes = InfrastructureProbes(engine, None, Settings(probe_timeout_seconds=2))
    status = await probes.mysql_status()
    assert status.status == "unhealthy"
    assert f"期望 {SCHEMA_REVISION}" in (status.detail or "")
    await engine.dispose()


def test_stream_events_carry_connection_id_and_increasing_sequence():
    class _Service:
        active = set()
        max_lifetime = 300
        read_interval = 0.5
        heartbeat_interval = 10
        batch_window = 0.25

        def keys(self, symbols):
            return set()

    session = QuoteStreamSession(_Service(), ["CN:600519"], None, None)
    first = session.event("heartbeat")
    second = session.event("heartbeat")
    assert first.connection_id == second.connection_id
    assert (first.sequence, second.sequence) == (1, 2)
    assert first.server_time is not None
