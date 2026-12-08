"""后端 analytics 模块专项测试：纯 Decimal 计算、回撤、缺汇率降级与鉴权路由。"""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cross_market.apps.api.main import create_app
from cross_market.modules.analytics.application.calculations import (
    compute_allocations,
    compute_drawdown,
)
from cross_market.modules.analytics.application.schemas import NavTrendPoint
from cross_market.modules.market_data.application.schemas import QuoteDTO, QuotesResponse
from cross_market.modules.portfolio.application import accounts, ledger, snapshots
from cross_market.modules.portfolio.application.consolidated_schemas import (
    ConsolidatedAccountValuation,
    ConsolidatedValuationResponse,
)
from cross_market.modules.portfolio.application.fx_schemas import FxLatestResponse
from cross_market.modules.portfolio.application.schemas import (
    PortfolioAccountCreate,
    PortfolioEntryCreate,
    PortfolioSummary,
)
from cross_market.modules.portfolio.application.snapshot_schemas import SnapshotCreate
from cross_market.modules.portfolio.application.valuation_schemas import ValuedPortfolioPosition
from cross_market.modules.securities.application.schemas import SecurityCreate
from cross_market.modules.securities.application.service import create_security
from cross_market.shared.config import Settings

ROOT = Path(__file__).resolve().parents[1]


def test_compute_allocations_returns_hhi_and_breakdown():
    now = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
    pos_cn = ValuedPortfolioPosition(
        security_id="s1",
        symbol="CN:600519",
        name="贵州茅台",
        currency="CNY",
        quantity="10",
        total_cost="14000.00000000",
        average_cost="1400.00000000",
        realized_pnl="500.00000000",
        dividend_income="200.00000000",
        price="1500.00000000",
        market_value="15000.00000000",
        unrealized_pnl="1000.00000000",
        quote=None,
    )
    pos_us = ValuedPortfolioPosition(
        security_id="s2",
        symbol="US:AAPL",
        name="Apple",
        currency="USD",
        quantity="10",
        total_cost="2000.00000000",
        average_cost="200.00000000",
        realized_pnl="100.00000000",
        dividend_income="0.00000000",
        price="250.00000000",
        market_value="2500.00000000",
        unrealized_pnl="500.00000000",
        quote=None,
    )
    valuation = ConsolidatedValuationResponse(
        base_currency="CNY",
        checked_at=now,
        complete=True,
        known_cash_balance="7000.00000000",
        known_market_value="33000.00000000",
        known_net_asset_value="40000.00000000",
        cash_balance="7000.00000000",
        market_value="33000.00000000",
        net_asset_value="40000.00000000",
        total_accounts=2,
        valued_accounts=2,
        fx=FxLatestResponse(
            status="REFERENCE", batch=None, age_days=0, checked_at=now, warnings=[]
        ),
        accounts=[
            ConsolidatedAccountValuation(
                account_id="a1",
                name="A股",
                is_active=True,
                currency="CNY",
                cash_balance="7000.00000000",
                known_market_value="15000.00000000",
                market_value="15000.00000000",
                net_asset_value="22000.00000000",
                base_cash_balance="7000.00000000",
                base_known_market_value="15000.00000000",
                base_market_value="15000.00000000",
                base_net_asset_value="22000.00000000",
                fx_rate_to_base="1.00000000",
                fx_status="IDENTITY",
                complete=True,
                valued_positions=1,
                total_positions=1,
                positions=[pos_cn],
            ),
            ConsolidatedAccountValuation(
                account_id="a2",
                name="美股",
                is_active=True,
                currency="USD",
                cash_balance="0.00000000",
                known_market_value="2500.00000000",
                market_value="2500.00000000",
                net_asset_value="2500.00000000",
                base_cash_balance="0.00000000",
                base_known_market_value="18000.00000000",
                base_market_value="18000.00000000",
                base_net_asset_value="18000.00000000",
                fx_rate_to_base="7.20000000",
                fx_status="REFERENCE",
                complete=True,
                valued_positions=1,
                total_positions=1,
                positions=[pos_us],
            ),
        ],
    )
    native = {
        "a1": PortfolioSummary(
            account={
                "id": "a1",
                "name": "A股",
                "currency": "CNY",
                "is_active": True,
                "created_at": now,
                "updated_at": now,
            },
            cash_balance="7000.00000000",
            total_cost="14000.00000000",
            realized_pnl="500.00000000",
            dividend_income="200.00000000",
            standalone_fees="50.00000000",
            external_net_flow="20000.00000000",
            internal_net_flow="0.00000000",
            positions=[],
            entry_count=2,
            checked_at=now,
        ),
        "a2": PortfolioSummary(
            account={
                "id": "a2",
                "name": "美股",
                "currency": "USD",
                "is_active": True,
                "created_at": now,
                "updated_at": now,
            },
            cash_balance="0.00000000",
            total_cost="2000.00000000",
            realized_pnl="100.00000000",
            dividend_income="0.00000000",
            standalone_fees="10.00000000",
            external_net_flow="2000.00000000",
            internal_net_flow="0.00000000",
            positions=[],
            entry_count=1,
            checked_at=now,
        ),
    }

    by_currency, by_market, by_account, top_positions, hhi, top_pct, returns = compute_allocations(
        valuation, native
    )
    assert [b.key for b in by_currency] == ["CNY", "USD"]
    assert by_currency[0].weight_pct == "55.00"
    assert by_currency[1].weight_pct == "45.00"
    assert {b.key: b.weight_pct for b in by_market} == {
        "US": "45.00",
        "CN": "37.50",
        "CASH": "17.50",
    }
    assert len(by_account) == 2
    # US:AAPL 45% + CN:600519 37.5% -> 均超过 35% 集中度阈值，HHI = 45^2 + 37.5^2 = 3431.25
    assert top_positions[0].symbol == "US:AAPL" and top_positions[0].concentration_warning is True
    assert top_positions[1].symbol == "CN:600519" and top_positions[1].concentration_warning is True
    assert top_pct == "45.00"
    assert hhi == "3431.25"
    # 回报拆解：未实现 1000+500*7.2=4600；已实现 500+100*7.2=1220；
    # 分红 200；独立费用 50+10*7.2=122。
    assert returns.complete is True
    assert returns.unrealized_pnl == "4600.00000000"
    assert returns.realized_pnl == "1220.00000000"
    assert returns.dividend_income == "200.00000000"
    assert returns.standalone_fees == "122.00000000"
    assert returns.total_observation_return == "5898.00000000"


def test_compute_drawdown_uses_exact_no_flow_intervals_and_reports_recovery():
    t0 = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    points = [
        NavTrendPoint(
            snapshot_id="s1",
            generated_at=t0,
            complete=True,
            net_asset_value="100000",
            known_net_asset_value="100000",
            comparison_status="FIRST_SNAPSHOT",
        ),
        NavTrendPoint(
            snapshot_id="s2",
            generated_at=t0 + timedelta(days=1),
            complete=True,
            net_asset_value="120000",
            known_net_asset_value="120000",
            interval_pnl="20000",
            external_net_flow="0",
            previous_snapshot_id="s1",
            comparison_status="COMPARABLE",
        ),
        NavTrendPoint(
            snapshot_id="s3",
            generated_at=t0 + timedelta(days=2),
            complete=True,
            net_asset_value="90000",
            known_net_asset_value="90000",
            interval_pnl="-30000",
            external_net_flow="0",
            previous_snapshot_id="s2",
            comparison_status="COMPARABLE",
        ),
        NavTrendPoint(
            snapshot_id="s4",
            generated_at=t0 + timedelta(days=4),
            complete=True,
            net_asset_value="120000",
            known_net_asset_value="120000",
            interval_pnl="30000",
            external_net_flow="0",
            previous_snapshot_id="s3",
            comparison_status="COMPARABLE",
        ),
    ]
    dd = compute_drawdown(points)
    assert dd.max_drawdown_pct == "25.00"
    assert dd.peak_nav == "120000.00000000"
    assert dd.trough_nav == "90000.00000000"
    assert dd.recovery_at == t0 + timedelta(days=4)
    assert dd.recovery_days == 3
    assert dd.recovery_status == "RECOVERED"
    assert dd.current_drawdown_pct == "0.00"
    assert len(dd.points) == 4


def test_compute_drawdown_breaks_on_external_flows_and_incomplete_snapshots():
    t0 = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    points = [
        NavTrendPoint(
            snapshot_id="s1",
            generated_at=t0,
            complete=True,
            net_asset_value="100",
            known_net_asset_value="100",
            comparison_status="FIRST_SNAPSHOT",
        ),
        NavTrendPoint(
            snapshot_id="s2",
            generated_at=t0 + timedelta(days=1),
            complete=True,
            net_asset_value="120",
            known_net_asset_value="120",
            interval_pnl="20",
            external_net_flow="0",
            previous_snapshot_id="s1",
            comparison_status="COMPARABLE",
        ),
        NavTrendPoint(
            snapshot_id="cash",
            generated_at=t0 + timedelta(days=2),
            complete=True,
            net_asset_value="170",
            known_net_asset_value="170",
            interval_pnl="50",
            external_net_flow="0",
            previous_snapshot_id="s2",
            external_flow_count=2,
            comparison_status="COMPARABLE",
        ),
        NavTrendPoint(
            snapshot_id="after-cash",
            generated_at=t0 + timedelta(days=3),
            complete=True,
            net_asset_value="130",
            known_net_asset_value="130",
            interval_pnl="-40",
            external_net_flow="0",
            previous_snapshot_id="cash",
            comparison_status="COMPARABLE",
        ),
        NavTrendPoint(
            snapshot_id="gap",
            generated_at=t0 + timedelta(days=4),
            complete=False,
            net_asset_value=None,
            known_net_asset_value="80",
            comparison_status="INCOMPLETE_VALUATION",
        ),
        NavTrendPoint(
            snapshot_id="after-gap",
            generated_at=t0 + timedelta(days=5),
            complete=True,
            net_asset_value="75",
            known_net_asset_value="75",
            interval_pnl="-55",
            external_net_flow="0",
            previous_snapshot_id="gap",
            comparison_status="INCOMPLETE_VALUATION",
        ),
    ]
    dd = compute_drawdown(points)
    assert dd.max_drawdown_pct == "23.53"
    assert dd.peak_nav == "170.00000000"
    assert dd.trough_nav == "130.00000000"
    assert dd.recovery_status == "DATA_GAP"
    assert dd.current_drawdown_pct is None
    assert dd.excluded_intervals >= 2


def test_compute_drawdown_zero_nav_breaks_segment_without_division_error():
    t0 = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    dd = compute_drawdown(
        [
            NavTrendPoint(
                snapshot_id="zero",
                generated_at=t0,
                complete=True,
                net_asset_value="0",
                known_net_asset_value="0",
                comparison_status="FIRST_SNAPSHOT",
            ),
            NavTrendPoint(
                snapshot_id="positive",
                generated_at=t0 + timedelta(days=1),
                complete=True,
                net_asset_value="100",
                known_net_asset_value="100",
                interval_pnl="100",
                external_net_flow="0",
                previous_snapshot_id="zero",
                comparison_status="COMPARABLE",
            ),
        ]
    )
    assert dd.max_drawdown_pct is None
    assert dd.recovery_status == "DATA_GAP"
    assert dd.excluded_intervals == 1


@pytest.fixture
def analytics_db_url(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'analytics.db'}"
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.attributes["connection_url"] = url
    command.upgrade(cfg, "head")
    return url


@pytest.mark.asyncio
async def test_analytics_overview_endpoint_auth_and_end_to_end(analytics_db_url):
    engine = create_async_engine(analytics_db_url)

    @event.listens_for(engine.sync_engine, "connect")
    def fk(conn, _):
        conn.execute("PRAGMA foreign_keys=ON")

    factory = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.now(UTC)

    quote = QuoteDTO(
        symbol="CN:600519",
        provider_symbol="sh600519",
        market="CN",
        currency="CNY",
        name="贵州茅台",
        price="1500.00",
        prev_close="1480.00",
        change="20.00",
        change_pct="1.35",
        source="tencent_public",
        received_at=now,
        quality_status="UNKNOWN",
    )
    quote_service = SimpleNamespace(
        snapshot=AsyncMock(return_value=QuotesResponse(quotes=[quote], checked_at=now))
    )

    async with factory() as session:
        async with session.begin():
            sec = await create_security(
                session,
                SecurityCreate(
                    symbol="CN:600519",
                    exchange="SSE",
                    security_type="STOCK",
                    name="贵州茅台",
                ),
            )
            acc = await accounts.create_account(
                session,
                PortfolioAccountCreate(name="A股账户", currency="CNY"),
            )
            await ledger.create_entry(
                session,
                acc.id,
                PortfolioEntryCreate(
                    request_id="00000000-0000-4000-8000-000000000001",
                    kind="DEPOSIT",
                    occurred_at=now - timedelta(days=2),
                    amount="200000",
                ),
            )
            await ledger.create_entry(
                session,
                acc.id,
                PortfolioEntryCreate(
                    request_id="00000000-0000-4000-8000-000000000002",
                    kind="BUY",
                    occurred_at=now - timedelta(days=1),
                    security_id=sec.id,
                    quantity="100",
                    price="1400",
                    fee="100",
                ),
            )
        async with session.begin():
            await snapshots.create_snapshot(
                session,
                SnapshotCreate(
                    request_id="00000000-0000-4000-8000-000000000003",
                    base_currency="CNY",
                    note="首条",
                ),
                quote_service,
            )

    app = create_app(Settings(api_token="analytics-secret"))
    app.state.engine = engine
    app.state.session_factory = factory
    app.state.quote_service = quote_service
    headers = {"Authorization": "Bearer analytics-secret"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        # 匿名必须 401
        assert (await client.get("/api/v1/analytics/overview")).status_code == 401
        res = await client.get("/api/v1/analytics/overview?base_currency=CNY", headers=headers)
        assert res.status_code == 200
        body = res.json()
        assert body["observation_only"] is True
        assert body["complete"] is True
        # 现金 200000 - 140100 = 59900; 持仓 100 * 1500 = 150000; NAV = 209900
        assert body["net_asset_value"] == "209900.00000000"
        assert body["returns"]["unrealized_pnl"] == "9900.00000000"
        assert body["returns"]["standalone_fees"] == "0.00000000"
        assert "E" not in body["returns"]["standalone_fees"]
        assert body["top_positions"][0]["symbol"] == "CN:600519"
        assert body["top_positions"][0]["concentration_warning"] is True
        assert len(body["nav_trend"]) == 1
        assert body["drawdown"]["complete_snapshot_count"] == 1
        assert (
            await client.get("/api/v1/analytics/overview?base_currency=EUR", headers=headers)
        ).status_code == 422

    await engine.dispose()
