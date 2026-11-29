"""V2.41 智能预警专项测试：0016 迁移、跨夜静默窗、技术指标信号与 AND/OR 复合规则。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cross_market.modules.alerts.application import service as alert_service
from cross_market.modules.alerts.application.evaluation import evaluate_rules
from cross_market.modules.alerts.application.schemas import AlertRuleCreate
from cross_market.modules.alerts.domain.engine import Rule, Sample, State, evaluate
from cross_market.modules.alerts.domain.smart_engine import (
    IndicatorSnapshot,
    eval_composite,
    eval_indicator_signal,
    in_quiet_window,
)
from cross_market.modules.market_data.application.schemas import QuoteDTO
from cross_market.modules.securities.application.schemas import SecurityCreate
from cross_market.modules.securities.application.service import create_security
from cross_market.shared.exceptions import AppError

ROOT = Path(__file__).resolve().parents[1]


# --- 1. 跨夜静默窗与状态机 ---------------------------------------------------


def test_quiet_window_overnight_and_daytime():
    # 23:30 北京时间 = 15:30 UTC
    night_bj = datetime(2026, 11, 29, 15, 30, tzinfo=UTC)
    # 07:45 北京时间 = 23:45 UTC (前一日)
    early_bj = datetime(2026, 11, 28, 23, 45, tzinfo=UTC)
    # 10:00 北京时间 = 02:00 UTC
    day_bj = datetime(2026, 11, 29, 2, 0, tzinfo=UTC)

    assert in_quiet_window(night_bj, "23:00", "08:30") is True
    assert in_quiet_window(early_bj, "23:00", "08:30") is True
    assert in_quiet_window(day_bj, "23:00", "08:30") is False
    assert in_quiet_window(day_bj, "09:30", "11:30") is True

    rule = Rule(
        "DAY_CHANGE_ABOVE",
        Decimal("3"),
        Decimal("1"),
        cooldown_seconds=300,
        enabled=True,
        quiet_start="23:00",
        quiet_end="08:30",
    )
    sample = Sample(Decimal("5"), "k1", night_bj)
    res = evaluate(rule, State(), sample, night_bj)
    assert res.triggered is False
    assert res.state.evaluation_status == "QUIET"

    # 离开静默窗后（次日北京时间 10:00 = 11-30 02:00 UTC）可正常触发
    next_day_bj = datetime(2026, 11, 30, 2, 0, tzinfo=UTC)
    res2 = evaluate(rule, res.state, Sample(Decimal("5"), "k2", next_day_bj), next_day_bj)
    assert res2.triggered is True
    assert res2.state.phase == "TRIGGERED"


# --- 2. 技术指标信号 & AND/OR 复合条件纯函数 --------------------------------


def _snap(**overrides) -> IndicatorSnapshot:
    base = dict(
        bar_key="2026-11-28",
        prev_close=Decimal("100"),
        close=Decimal("105"),
        prev_ma=Decimal("102"),
        ma=Decimal("103"),
        prev_dif=Decimal("-0.1"),
        dif=Decimal("0.3"),
        prev_dea=Decimal("0.1"),
        dea=Decimal("0.2"),
        kdj_k=Decimal("18"),
        kdj_d=Decimal("22"),
        kdj_j=Decimal("12"),
        rsi=Decimal("28"),
        boll_upper=Decimal("104"),
        boll_lower=Decimal("95"),
    )
    base.update(overrides)
    return IndicatorSnapshot(**base)


def test_indicator_signals_and_composite_logic():
    snap = _snap()
    hit, reading, _ = eval_indicator_signal("MACD_GOLDEN_CROSS", snap)
    assert hit is True and "DIF=" in reading
    assert eval_indicator_signal("MACD_DEATH_CROSS", snap)[0] is False
    assert eval_indicator_signal("KDJ_OVERSOLD", snap)[0] is True
    assert eval_indicator_signal("RSI_OVERSOLD", snap)[0] is True
    assert eval_indicator_signal("MA_BREAK_UP", snap)[0] is True
    assert eval_indicator_signal("BOLL_BREAK_UPPER", snap)[0] is True

    # AND 复合：全部成立才触发
    ok_and, summary, _ = eval_composite(
        "AND",
        [
            {"kind": "PRICE_ABOVE", "value": "104"},
            {"kind": "MACD_GOLDEN_CROSS"},
            {"kind": "KDJ_OVERSOLD", "value": "20"},
        ],
        price=Decimal("105"),
        day_change_pct=Decimal("2.5"),
        indicator_snap=snap,
    )
    assert ok_and is True and "P=105" in summary

    # AND 复合：只要有一项为 False 即不触发
    fail_and, _, _ = eval_composite(
        "AND",
        [{"kind": "PRICE_ABOVE", "value": "200"}, {"kind": "MACD_GOLDEN_CROSS"}],
        price=Decimal("105"),
        day_change_pct=Decimal("2.5"),
        indicator_snap=snap,
    )
    assert fail_and is False

    # OR 复合：任一项成立即触发
    ok_or, _, _ = eval_composite(
        "OR",
        [{"kind": "PRICE_ABOVE", "value": "200"}, {"kind": "MACD_GOLDEN_CROSS"}],
        price=Decimal("105"),
        day_change_pct=Decimal("2.5"),
        indicator_snap=snap,
    )
    assert ok_or is True


# --- 3. 0016 迁移升降级与完整评估落库闭环 ------------------------------------


def test_0016_migration_upgrade_and_downgrade_guard(tmp_path):
    db_path = tmp_path / "m0016.db"
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.attributes["connection_url"] = f"sqlite+aiosqlite:///{db_path}"
    command.upgrade(cfg, "0016")
    engine = create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "0016"
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(t_alert_rule)"))}
        assert {"quiet_start", "quiet_end", "rule_config"} <= cols
    # 空表可正常降级回 0015 再升回 0016
    command.downgrade(cfg, "0015")
    with engine.begin() as conn:
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "0015"
    command.upgrade(cfg, "0016")
    engine.dispose()


async def test_smart_alert_crud_evaluate_trigger_reset_and_rejects_cx(tmp_path):
    import asyncio

    db_path = tmp_path / "smart_alerts.db"
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.attributes["connection_url"] = f"sqlite+aiosqlite:///{db_path}"
    await asyncio.to_thread(command.upgrade, cfg, "head")

    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async with factory() as session:
        async with session.begin():
            sec = await create_security(
                session,
                SecurityCreate(
                    symbol="US:AMD",
                    name="AMD",
                    exchange="NASDAQ",
                    security_type="STOCK",
                ),
            )
            cx = await create_security(
                session,
                SecurityCreate(
                    symbol="CX:BITGET:PERP:NVDAUSDT",
                    name="NVDA Perp",
                    exchange="BITGET",
                    security_type="STOCK_PERP",
                    underlying_symbol="US:NVDA",
                ),
            )

            # CX 标的必须拒绝技术指标规则
            with pytest.raises(AppError) as exc:
                await alert_service.create_rule(
                    session,
                    AlertRuleCreate(
                        name="CX 禁止指标",
                        security_id=cx.id,
                        rule_type="INDICATOR_SIGNAL",
                        rule_config={"timeframe": "day", "signal": "MACD_GOLDEN_CROSS"},
                        enabled=True,
                    ),
                )
            assert exc.value.code == "CX_RULE_TYPE_UNSUPPORTED"

            # 创建美股 AND 复合规则（带跨夜静默窗）
            rule = await alert_service.create_rule(
                session,
                AlertRuleCreate(
                    name="AMD 短线金叉+超卖",
                    security_id=sec.id,
                    rule_type="COMPOSITE",
                    quiet_start="23:00",
                    quiet_end="08:30",
                    rule_config={
                        "timeframe": "m15",
                        "operator": "AND",
                        "conditions": [
                            {"kind": "PRICE_ABOVE", "value": "140"},
                            {"kind": "MACD_GOLDEN_CROSS"},
                        ],
                    },
                    enabled=True,
                ),
            )
            assert rule.quiet_start == "23:00"
            assert rule.rule_config["operator"] == "AND"

    # 评估触发（北京时间 10:00 不在静默窗）
    t1 = datetime(2026, 11, 29, 2, 0, tzinfo=UTC)
    quote = QuoteDTO(
        symbol="US:AMD",
        market="US",
        currency="USD",
        source="finnhub_ws",
        provider_symbol="AMD",
        price="145.5",
        prev_close="140.0",
        received_at=t1 - timedelta(seconds=2),
        quality_status="UNKNOWN",
    )
    async with factory() as session:
        async with session.begin():
            counts = await evaluate_rules(
                session,
                [quote],
                t1,
                indicator_snapshots={rule.id: _snap(close=Decimal("145.5"))},
            )
            assert counts["triggered"] == 1
            events = await alert_service.list_events(session, rule_id=rule.id)
            assert events.total == 1
            assert "MACD 金叉成立" in events.items[0].reason

            # 条件不再满足后自动复位
            t2 = t1 + timedelta(seconds=10)
            q2 = quote.model_copy(
                update={"price": "135.0", "received_at": t2 - timedelta(seconds=1)}
            )
            counts2 = await evaluate_rules(
                session,
                [q2],
                t2,
                indicator_snapshots={rule.id: _snap(bar_key="2026-11-29", dif=Decimal("-0.5"))},
            )
            assert counts2["triggered"] == 0
            reloaded = await alert_service.get_rule(session, rule.id)
            assert reloaded.state.phase == "ARMED"
            assert reloaded.state.evaluation_status == "RESET"

    # 额外确认 list_indicator_targets 正确发现该规则
    async with factory() as session:
        targets = await alert_service.list_indicator_targets(session)
        assert len(targets) == 1 and targets[0][1] == "US:AMD"

    await engine.dispose()
    _ = SimpleNamespace  # keep import clean if extended
