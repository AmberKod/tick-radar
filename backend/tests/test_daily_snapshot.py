"""日终自动快照专项：交易日判定、幂等、窗口、空组合跳过，以及「第二条快照可比」。

这些断言的目标不是「能冻结」，而是**不会写出错误的日终记录**：
非交易日不写、错过窗口不补写、重跑不写第二条、账户为空不写平点。
"""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import fakeredis.aioredis
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cross_market.apps.worker.runtime import WorkerRuntime
from cross_market.apps.worker.snapshot_task import snapshot_once
from cross_market.apps.worker.task_registry import registered_tasks
from cross_market.modules.market_data.application.schemas import QuoteDTO, QuotesResponse
from cross_market.modules.portfolio.application import accounts, ledger
from cross_market.modules.portfolio.application.daily_snapshot import (
    freeze_daily_snapshots,
    request_id_for,
)
from cross_market.modules.portfolio.application.schemas import (
    PortfolioAccountCreate,
    PortfolioEntryCreate,
)
from cross_market.modules.portfolio.infrastructure.snapshot_models import ObservationSnapshotRow
from cross_market.modules.securities.application.schemas import SecurityCreate
from cross_market.modules.securities.application.service import create_security
from cross_market.modules.system.infrastructure.task_status import task_statuses
from cross_market.shared.config import Settings

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]
TRADE_DATE = date(2026, 12, 4)
# 北京时间 2026-12-05 08:30 = UTC 2026-12-05 00:30，此时 trade_date 是 12-04。
IN_WINDOW = datetime(2026, 12, 5, 0, 30, tzinfo=UTC)


class FakeCalendar:
    """按日期给出交易时段：命中返回一段时段，未命中返回 ()；`unknown` 模拟日历不可用。"""

    def __init__(self, trading_dates=None, unknown=False):
        self.trading_dates = set(trading_dates or ())
        self.unknown = unknown

    def session_segments(self, market, local_date):
        if self.unknown:
            return None
        if local_date in self.trading_dates:
            moment = datetime.now(UTC)
            return ((moment, moment),)
        return ()


@pytest.fixture
def db_url(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'daily-snapshot.db'}"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = url
    command.upgrade(config, "head")
    return url


@pytest.fixture
async def factory(db_url):
    engine = create_async_engine(db_url)

    @event.listens_for(engine.sync_engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def quote_service(price="1500.00"):
    quote = QuoteDTO(
        symbol="CN:600519",
        provider_symbol="sh600519",
        market="CN",
        currency="CNY",
        name="贵州茅台",
        price=price,
        prev_close="1480.00",
        change="20.00",
        change_pct="1.35",
        source="tencent_public",
        received_at=datetime.now(UTC),
        quality_status="UNKNOWN",
    )
    return SimpleNamespace(
        snapshot=AsyncMock(
            return_value=QuotesResponse(quotes=[quote], checked_at=datetime.now(UTC))
        )
    )


async def seed_portfolio(factory, *, deposit="200000"):
    async with factory() as session:
        async with session.begin():
            security = await create_security(
                session,
                SecurityCreate(
                    symbol="CN:600519",
                    exchange="SSE",
                    security_type="STOCK",
                    name="贵州茅台",
                ),
            )
            owner = await accounts.create_account(
                session, PortfolioAccountCreate(name="A股账户", currency="CNY")
            )
            await ledger.create_entry(
                session,
                owner.id,
                PortfolioEntryCreate(
                    request_id="11111111-1111-4111-8111-111111111111",
                    kind="DEPOSIT",
                    occurred_at=datetime.now(UTC) - timedelta(days=2),
                    amount=deposit,
                ),
            )
            await ledger.create_entry(
                session,
                owner.id,
                PortfolioEntryCreate(
                    request_id="22222222-2222-4222-8222-222222222222",
                    kind="BUY",
                    occurred_at=datetime.now(UTC) - timedelta(days=1),
                    security_id=security.id,
                    quantity="100",
                    price="1400",
                    fee="100",
                ),
            )
    return owner


async def snapshot_count(factory):
    async with factory() as session:
        return await session.scalar(select(func.count()).select_from(ObservationSnapshotRow))


async def runtime_with_lock(settings):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    worker = WorkerRuntime(redis, settings)
    await redis.set(settings.worker_lock_key, worker.owner)
    return redis, worker


def test_request_id_is_a_deterministic_uuid():
    first = request_id_for(TRADE_DATE, "CNY")
    assert first == request_id_for(TRADE_DATE, "CNY")
    UUID(first)  # 必须是合法 UUID：快照请求体用 EntityId 校验
    assert first != request_id_for(TRADE_DATE, "HKD")
    assert first != request_id_for(date(2026, 12, 3), "CNY")


async def test_freezes_every_base_currency_once_and_is_idempotent(factory):
    await seed_portfolio(factory)
    service = quote_service()

    async with factory() as session:
        async with session.begin():
            first = await freeze_daily_snapshots(session, service, trade_date=TRADE_DATE)
    assert [item.currency for item in first] == ["CNY", "HKD", "USD"]
    assert all(item.status == "created" for item in first)
    assert await snapshot_count(factory) == 3

    # 同日重跑（机器重启、任务重试）不得写出第二条。
    async with factory() as session:
        async with session.begin():
            again = await freeze_daily_snapshots(session, service, trade_date=TRADE_DATE)
    assert all(item.status == "existing" for item in again)
    assert [item.snapshot_id for item in again] == [item.snapshot_id for item in first]
    assert await snapshot_count(factory) == 3


async def test_snapshot_outside_window_does_nothing(factory):
    await seed_portfolio(factory)
    settings = Settings(daily_snapshot_hour=8)
    redis, worker = await runtime_with_lock(settings)
    async with redis:
        state, count, errors, code = await snapshot_once(
            worker,
            session_factory=factory,
            quote_service=quote_service(),
            calendar=FakeCalendar([TRADE_DATE]),
            now=datetime(2026, 12, 5, 4, 30, tzinfo=UTC),  # 北京时间 12:30
        )
    assert (state, count, errors, code) == ("idle", 0, 0, "OUTSIDE_SNAPSHOT_WINDOW")
    assert await snapshot_count(factory) == 0


async def test_non_trading_day_is_not_frozen(factory):
    await seed_portfolio(factory)
    settings = Settings(daily_snapshot_hour=8)
    redis, worker = await runtime_with_lock(settings)
    async with redis:
        state, count, errors, code = await snapshot_once(
            worker,
            session_factory=factory,
            quote_service=quote_service(),
            calendar=FakeCalendar(),  # 三个市场都不是交易日
            now=IN_WINDOW,
        )
    assert (state, count, errors, code) == ("idle", 0, 0, "NOT_A_TRADING_DAY")
    assert await snapshot_count(factory) == 0


async def test_calendar_outage_does_not_guess(factory):
    """日历不可用时既不当作交易日也不当作非交易日，直接报不可用。"""
    await seed_portfolio(factory)
    settings = Settings(daily_snapshot_hour=8)
    redis, worker = await runtime_with_lock(settings)
    async with redis:
        state, _, _, code = await snapshot_once(
            worker,
            session_factory=factory,
            quote_service=quote_service(),
            calendar=FakeCalendar(unknown=True),
            now=IN_WINDOW,
        )
    assert (state, code) == ("idle", "CALENDAR_UNAVAILABLE")
    assert await snapshot_count(factory) == 0


async def test_empty_portfolio_is_not_frozen(factory):
    """没有账户时冻结会往净值曲线里塞平点，让回撤与归因失真。"""
    settings = Settings(daily_snapshot_hour=8)
    redis, worker = await runtime_with_lock(settings)
    async with redis:
        state, _, _, code = await snapshot_once(
            worker,
            session_factory=factory,
            quote_service=quote_service(),
            calendar=FakeCalendar([TRADE_DATE]),
            now=IN_WINDOW,
        )
    assert (state, code) == ("idle", "NO_PORTFOLIO")
    assert await snapshot_count(factory) == 0


async def test_task_freezes_then_reports_already_frozen(factory):
    await seed_portfolio(factory)
    settings = Settings(daily_snapshot_hour=8)
    redis, worker = await runtime_with_lock(settings)
    async with redis:
        first = await snapshot_once(
            worker,
            session_factory=factory,
            quote_service=quote_service(),
            calendar=FakeCalendar([TRADE_DATE]),
            now=IN_WINDOW,
        )
        assert first == ("success", 3, 0, f"DAILY_SNAPSHOT_FROZEN:{TRADE_DATE.isoformat()}")

        second = await snapshot_once(
            worker,
            session_factory=factory,
            quote_service=quote_service(),
            calendar=FakeCalendar([TRADE_DATE]),
            now=IN_WINDOW,
        )
    assert second[0] == "idle" and second[3] == "ALREADY_FROZEN:3"
    assert await snapshot_count(factory) == 3


async def test_second_trading_day_produces_comparable_snapshot(factory):
    """次日快照必须能与前一日比较——否则归因与回撤永远拿不到可比区间。"""
    await seed_portfolio(factory)
    service = quote_service()

    async with factory() as session:
        async with session.begin():
            await freeze_daily_snapshots(
                session, service, trade_date=TRADE_DATE, currencies=("CNY",)
            )

    # 第二天又入金，再冻结：外部净流入应被单独识别，区间盈亏仍可算。
    async with factory() as session:
        async with session.begin():
            owner = (await accounts.list_accounts(session))["items"][0]
            await ledger.create_entry(
                session,
                owner.id,
                PortfolioEntryCreate(
                    request_id="33333333-3333-4333-8333-333333333333",
                    kind="DEPOSIT",
                    occurred_at=datetime.now(UTC),
                    amount="50000",
                ),
            )
    async with factory() as session:
        async with session.begin():
            outcomes = await freeze_daily_snapshots(
                session, service, trade_date=TRADE_DATE + timedelta(days=1), currencies=("CNY",)
            )
    assert outcomes[0].status == "created"

    async with factory() as session:
        rows = list(
            await session.scalars(
                select(ObservationSnapshotRow).order_by(ObservationSnapshotRow.generated_at)
            )
        )
    assert len(rows) == 2
    latest = rows[-1].payload
    assert latest["comparison"]["status"] == "COMPARABLE"
    assert latest["comparison"]["external_net_flow"] == "50000.00000000"


def test_registry_includes_daily_snapshot_task():
    settings = Settings(
        market_observation_enabled=True,
        daily_snapshot_enabled=True,
        schedule_reminders_enabled=False,
        alert_observation_enabled=False,
    )
    tasks = registered_tasks(
        session_factory=object(),
        list_targets=object(),
        quote_service=object(),
        settings=settings,
        calendar=object(),
    )
    names = [task.func.__name__ for task in tasks]
    assert "daily_snapshot" in names

    disabled = registered_tasks(
        session_factory=object(),
        list_targets=object(),
        quote_service=object(),
        settings=Settings(daily_snapshot_enabled=False, alert_observation_enabled=False),
        calendar=object(),
    )
    assert "daily_snapshot" not in [task.func.__name__ for task in disabled]


async def test_health_status_exposes_daily_snapshot_task():
    """任务写 Redis 还不够：/health/ready 的任务清单是硬编码的，不加进去就等于静默运行。"""
    async with fakeredis.aioredis.FakeRedis(decode_responses=True) as redis:
        tasks = await task_statuses(redis, Settings(daily_snapshot_enabled=True))
        assert next(t for t in tasks if t.name == "daily_snapshot").status == "waiting"

        off = await task_statuses(redis, Settings(daily_snapshot_enabled=False))
        snapshot = next(t for t in off if t.name == "daily_snapshot")
        assert snapshot.status == "disabled"
        assert "日终" in snapshot.detail
