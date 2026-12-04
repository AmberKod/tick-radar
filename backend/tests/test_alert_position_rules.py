import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from pydantic import ValidationError
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from cross_market.modules.alerts.application import service
from cross_market.modules.alerts.application.evaluation import (
    evaluate_rules,
    position_snapshot,
    sample_for,
)
from cross_market.modules.alerts.application.schemas import AlertRuleCreate, AlertRuleUpdate
from cross_market.modules.alerts.domain.engine import Rule, Sample, State, evaluate
from cross_market.modules.alerts.infrastructure.models import (
    AlertEvent,
    AlertRule,
    AlertRuleState,
)

# 该用例断言「最新迁移后的结构与模型完全一致」，必须把所有模型模块都导入，
# 否则 Base.metadata 里缺表会被误判成数据库多出来的表。
from cross_market.modules.analytics.infrastructure import observation_models  # noqa: F401
from cross_market.modules.market_data.application.schemas import QuoteDTO, QuotesResponse
from cross_market.modules.notifications.infrastructure.models import NotificationOutbox
from cross_market.modules.portfolio.application.accounts import delete_account
from cross_market.modules.portfolio.infrastructure.models import Account, PositionProjection
from cross_market.modules.securities.infrastructure.models import Security
from cross_market.shared.database import SCHEMA_REVISION, Base
from cross_market.shared.exceptions import AppError

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 24, 12, tzinfo=UTC)
SECURITY_ID, ACCOUNT_ID, OTHER_ACCOUNT_ID = str(uuid4()), str(uuid4()), str(uuid4())
BODY = dict(
    name="止损观察",
    security_id=SECURITY_ID,
    account_id=ACCOUNT_ID,
    rule_type="POSITION_PNL_BELOW",
    threshold="-5",
    reset_threshold="-3",
    enabled=True,
    cooldown_seconds=0,
)
SECURITY = SimpleNamespace(symbol="US:AAPL", market="US", currency="USD", exchange="NASDAQ")


def quote(price, second=0):
    return QuoteDTO(
        symbol="US:AAPL",
        market="US",
        currency="USD",
        provider_symbol="usAAPL",
        provider_exchange="NASDAQ",
        price=price,
        prev_close="100",
        received_at=NOW + timedelta(seconds=second),
        quality_status="UNKNOWN",
        source_time_raw=str(second),
    )


def step(rule, state, value, second):
    moment = NOW + timedelta(seconds=second)
    return evaluate(rule, state, Sample(Decimal(value), f"{value}-{second}", moment), moment)


@pytest.mark.parametrize(
    "kind,hit,hold,reset_threshold,reset",
    [
        ("POSITION_PNL_ABOVE", "20", "25", "15", "15"),
        ("POSITION_PNL_BELOW", "-5", "-9", "-3", "-3"),
    ],
)
def test_position_levels_trigger_once_until_reset(kind, hit, hold, reset_threshold, reset):
    rule = Rule(kind, Decimal(hit), Decimal(reset_threshold), 0)
    first = step(rule, State(), hit, 0)
    assert first.triggered and first.state.phase == "TRIGGERED"
    assert not step(rule, first.state, hold, 1).triggered
    armed = step(rule, first.state, reset, 2)
    assert not armed.triggered and armed.state.phase == "ARMED"
    assert step(rule, armed.state, hit, 3).triggered


@pytest.mark.parametrize(
    "changes",
    [
        {"account_id": None},
        {"rule_type": "PRICE_CROSS_UP", "threshold": "10", "reset_threshold": "9"},
        {"reset_threshold": "-5"},
        {"reset_threshold": "-6"},
        {"account_id": "not-a-uuid"},
    ],
)
def test_schema_requires_account_only_for_position_rules(changes):
    with pytest.raises(ValidationError):
        AlertRuleCreate(**{**BODY, **changes})


def test_unrealized_percent_uses_total_cost_and_position_changes_sample_key():
    position = (Decimal("100"), Decimal("1000.5"))
    sample, _ = sample_for(quote("12"), SECURITY, "POSITION_PNL_ABOVE", NOW, position)
    # (12*100 - 1000.5) / 1000.5 * 100，八位 HALF_EVEN。
    assert sample.value == Decimal("19.94002999")
    loss, _ = sample_for(quote("9"), SECURITY, "POSITION_PNL_BELOW", NOW, position)
    assert loss.value == Decimal("-10.04497751")
    rebuilt, _ = sample_for(
        quote("12"), SECURITY, "POSITION_PNL_ABOVE", NOW, (Decimal("200"), Decimal("2200"))
    )
    assert rebuilt.key != sample.key and rebuilt.value == Decimal("9.09090909")
    missing, reason = sample_for(quote("12"), SECURITY, "POSITION_PNL_ABOVE", NOW, None)
    assert missing is None and "没有该证券持仓" in reason
    assert sample_for(
        quote("12"), SECURITY, "POSITION_PNL_ABOVE", NOW, (Decimal("1"), Decimal("0"))
    )[0] is None
    # 价格类规则不受持仓参数影响。
    assert sample_for(quote("12"), SECURITY, "PRICE_CROSS_UP", NOW)[0].value == Decimal("12")
    assert position_snapshot(ACCOUNT_ID, (Decimal("3"), Decimal("10"))) == {
        "account_id": ACCOUNT_ID,
        "quantity": "3",
        "total_cost": "10",
        "average_cost": "3.33333333",
    }
    assert position_snapshot(None, None) is None


@pytest.fixture
async def factory(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'position-alerts.db'}"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = url
    await asyncio.to_thread(command.upgrade, config, "head")
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        session.add(
            Security(
                id=SECURITY_ID,
                symbol="US:AAPL",
                market="US",
                currency="USD",
                exchange="NASDAQ",
                name="Apple",
                security_type="STOCK",
                source="MANUAL",
            )
        )
        session.add(Account(id=ACCOUNT_ID, name="美元账户", name_key="usd", currency="USD"))
        session.add(Account(id=OTHER_ACCOUNT_ID, name="港元账户", name_key="hkd", currency="HKD"))
        await session.commit()
    yield factory
    await engine.dispose()


async def hold(session, quantity, total_cost):
    row = await session.scalar(select(PositionProjection))
    if row is None:
        row = PositionProjection(
            account_id=ACCOUNT_ID,
            security_id=SECURITY_ID,
            realized_pnl="0",
            dividend_income="0",
        )
        session.add(row)
    row.quantity, row.total_cost = quantity, total_cost
    await session.commit()


async def test_rule_follows_position_and_event_keeps_cost_snapshot(factory):
    async with factory() as session:
        created = await service.create_rule(session, AlertRuleCreate(**BODY))
        await session.commit()
        assert created.account_id == ACCOUNT_ID
        # 尚无持仓：跳过且不建立任何事件。
        counts = await evaluate_rules(session, [quote("90")], NOW)
        await session.commit()
        assert counts == {"evaluated": 1, "triggered": 0, "skipped": 1}
        state = await session.scalar(select(AlertRuleState))
        assert state.evaluation_status == "SKIPPED" and "没有该证券持仓" in state.evaluation_reason
        await session.rollback()

        await hold(session, "100", "10000")
        # 浮亏 4%：未达 -5% 阈值。
        assert (await evaluate_rules(session, [quote("96", 1)], NOW + timedelta(seconds=1)))[
            "triggered"
        ] == 0
        await session.commit()
        # 浮亏 6%：触发一次，持续低于阈值不重复。
        assert (await evaluate_rules(session, [quote("94", 2)], NOW + timedelta(seconds=2)))[
            "triggered"
        ] == 1
        await session.commit()
        assert (await evaluate_rules(session, [quote("93", 3)], NOW + timedelta(seconds=3)))[
            "triggered"
        ] == 0
        await session.commit()
        event = await session.scalar(select(AlertEvent))
        assert event.value == "-6.00000000" and event.rule_type == "POSITION_PNL_BELOW"
        assert event.position == {
            "account_id": ACCOUNT_ID,
            "quantity": "100.00000000",
            "total_cost": "10000.00000000",
            "average_cost": "100.00000000",
        }
        assert event.rule_snapshot["account_id"] == ACCOUNT_ID
        assert len(list(await session.scalars(select(NotificationOutbox)))) == 1
        history = await service.list_events(session)
        assert history.items[0].position.average_cost == "100.00000000"
        await session.rollback()

        # 源端内容不变但补仓摊低成本到 93：成本变化构成新样本，回到复位区后重新待命。
        await hold(session, "200", "18600")
        later = quote("93", 3).model_copy(update={"received_at": NOW + timedelta(seconds=4)})
        await evaluate_rules(session, [later], NOW + timedelta(seconds=4))
        await session.commit()
        state = await session.scalar(select(AlertRuleState))
        assert state.phase == "ARMED" and state.last_value == "0.00000000"
        await session.rollback()

        # 清仓后规则停止评估并打断基线，不沿用旧成本。
        await hold(session, "0", "0")
        counts = await evaluate_rules(session, [quote("50", 5)], NOW + timedelta(seconds=5))
        await session.commit()
        assert counts["triggered"] == 0 and counts["skipped"] == 1
        state = await session.scalar(select(AlertRuleState))
        assert state.last_value is None and state.trigger_count == 1


async def test_price_rule_event_stores_sql_null_position(factory):
    async with factory() as session:
        price_rule = {
            **BODY,
            "account_id": None,
            "rule_type": "DAY_CHANGE_ABOVE",
            "threshold": "-50",
            "reset_threshold": "-60",
        }
        await service.create_rule(session, AlertRuleCreate(**price_rule))
        await session.commit()
        assert (await evaluate_rules(session, [quote("96")], NOW))["triggered"] == 1
        await session.commit()
        # 必须是数据库 NULL 而不是 JSON null，否则降级保护会把普通事件当成持仓事实。
        assert await session.scalar(text("SELECT count(*) FROM t_alert_log")) == 1
        assert (
            await session.scalar(text("SELECT count(*) FROM t_alert_log WHERE position IS NULL"))
            == 1
        )
        assert (await service.list_events(session)).items[0].position is None


async def test_account_validation_and_preview(factory):
    async with factory() as session:
        with pytest.raises(AppError) as error:
            await service.create_rule(
                session, AlertRuleCreate(**{**BODY, "account_id": OTHER_ACCOUNT_ID})
            )
        assert error.value.code == "ALERT_ACCOUNT_CURRENCY_MISMATCH"
        await session.rollback()
        with pytest.raises(AppError) as error:
            await service.create_rule(
                session, AlertRuleCreate(**{**BODY, "account_id": str(uuid4())})
            )
        assert error.value.code == "ACCOUNT_NOT_FOUND"
        await session.rollback()
        created = await service.create_rule(session, AlertRuleCreate(**BODY))
        await session.commit()
        with pytest.raises(AppError) as error:
            await service.update_rule(
                session,
                created.id,
                AlertRuleUpdate(**{**BODY, "account_id": OTHER_ACCOUNT_ID, "version": 1}),
            )
        assert error.value.code == "ALERT_ACCOUNT_CURRENCY_MISMATCH"
        await session.rollback()
        await hold(session, "10", "1000")

        class Quotes:
            async def snapshot(self, symbols):
                now = datetime.now(UTC)
                item = quote("80").model_copy(update={"received_at": now})
                return QuotesResponse(quotes=[item], checked_at=now)

        preview = await service.preview_rule(session, created.id, Quotes())
        assert preview.would_trigger and preview.value == "-20.00000000"
        assert preview.position.quantity == "10.00000000"
        # 试算不写状态、事件或通知。
        assert (await session.scalar(select(AlertRuleState))).trigger_count == 0
        assert await session.scalar(select(AlertEvent)) is None


async def test_referenced_empty_account_cannot_be_deleted(factory):
    engine = factory.kw["bind"]

    @event.listens_for(engine.sync_engine, "connect")
    def foreign_keys(connection, record):
        connection.execute("PRAGMA foreign_keys=ON")

    await engine.dispose()
    async with factory() as session:
        created = await service.create_rule(session, AlertRuleCreate(**BODY))
        await session.commit()
        with pytest.raises(AppError) as error:
            await delete_account(session, ACCOUNT_ID)
        assert error.value.code == "ACCOUNT_REFERENCED" and error.value.status == 409
        await session.rollback()
        # 归档规则仍保留账户引用，历史事件可追溯，账户依然不能删除。
        await service.delete_rule(session, created.id, 1)
        await session.commit()
        with pytest.raises(AppError) as error:
            await delete_account(session, ACCOUNT_ID)
        assert error.value.code == "ACCOUNT_REFERENCED"
        await session.rollback()
        # 未被引用的空账户照常删除。
        await delete_account(session, OTHER_ACCOUNT_ID)
        await session.commit()
        assert await session.get(Account, OTHER_ACCOUNT_ID) is None
        assert await session.get(Account, ACCOUNT_ID) is not None


def test_downgrade_refuses_to_drop_position_rule_facts(tmp_path):
    path = tmp_path / "downgrade.db"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = f"sqlite+aiosqlite:///{path}"
    command.upgrade(config, "head")
    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == SCHEMA_REVISION
        # 最新迁移后的真实结构必须与模型完全一致。
        assert (
            compare_metadata(
                MigrationContext.configure(connection, opts={"compare_type": True}), Base.metadata
            )
            == []
        )
    with Session(engine) as session:
        session.add(
            Security(
                id=SECURITY_ID,
                symbol="US:AAPL",
                market="US",
                currency="USD",
                exchange="NASDAQ",
                name="Apple",
                security_type="STOCK",
                source="MANUAL",
            )
        )
        session.add(Account(id=ACCOUNT_ID, name="x", name_key="x", currency="USD"))
        session.flush()
        session.add(AlertRule(**{**BODY, "enabled": False}, mode="OBSERVATION"))
        session.commit()
    with pytest.raises(RuntimeError, match="拒绝降级"):
        command.downgrade(config, "0012")
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM t_alert_rule"))
    command.downgrade(config, "0012")
    with engine.begin() as connection:
        columns = {row[1] for row in connection.execute(text("PRAGMA table_info(t_alert_rule)"))}
        assert "account_id" not in columns
    command.upgrade(config, "head")
    engine.dispose()
