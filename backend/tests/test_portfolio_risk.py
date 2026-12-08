"""组合风险与暴露专项测试（V2.50）。

覆盖价格覆盖分类、最差亏损持仓、五类旗标的阈值与「缺证据必须 unavailable」语义，
以及端点鉴权与响应结构。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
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
from cross_market.modules.analytics.application.risk import (
    build_risk_flags,
    compute_price_coverage,
    worst_unrealized_pct,
)
from cross_market.modules.analytics.application.risk_schemas import RiskCoverage
from cross_market.modules.market_data.application.schemas import QuoteDTO, QuotesResponse
from cross_market.modules.portfolio.application import accounts, ledger
from cross_market.modules.portfolio.application.schemas import (
    PortfolioAccountCreate,
    PortfolioEntryCreate,
)
from cross_market.modules.securities.application.schemas import SecurityCreate
from cross_market.modules.securities.application.service import create_security
from cross_market.shared.config import Settings

ROOT = Path(__file__).resolve().parents[1]


def _position(symbol, cost, pnl, price, quality="UNKNOWN"):
    quote = None if quality is None else SimpleNamespace(quality_status=quality)
    return SimpleNamespace(
        symbol=symbol,
        total_cost=cost,
        unrealized_pnl=pnl,
        price=price,
        quote=quote,
    )


def _valuation(*positions):
    return SimpleNamespace(accounts=[SimpleNamespace(positions=list(positions))])


def test_price_coverage_classifies_missing_stale_and_priced():
    valuation = _valuation(
        _position("CN:600519", "14000", "1000", "1500", "UNKNOWN"),
        _position("US:AAPL", "2000", None, None, None),
        _position("HK:00700", "1000", "-50", "300", "STALE"),
        _position("US:IWM", "1000", None, "200", "UNAVAILABLE"),
    )
    coverage = compute_price_coverage(valuation)
    assert coverage.total_positions == 4
    # 缺价与「报价无效」都计为缺价，且不重复计入可用。
    assert coverage.missing_price == 2
    assert coverage.stale_price == 1
    assert coverage.priced_positions == 2


def test_worst_unrealized_pct_picks_deepest_loss():
    valuation = _valuation(
        _position("CN:600519", "10000", "1000", "1500"),
        _position("US:AAPL", "2000", "-300", "170"),
        _position("HK:00700", "0", "-100", "300"),
        _position("US:IWM", "1000", None, None, None),
    )
    pct, symbol = worst_unrealized_pct(valuation)
    assert symbol == "US:AAPL"
    assert pct == Decimal("-15")


def test_risk_flags_thresholds_and_missing_evidence():
    coverage = RiskCoverage(total_positions=2, priced_positions=2, missing_price=0, stale_price=0)
    drawdown = SimpleNamespace(max_drawdown_pct="20.00", complete_snapshot_count=4)
    flags = build_risk_flags("42.10", drawdown, coverage, Decimal("-12.5"), "US:AAPL")
    by_key = {flag.key: flag for flag in flags}

    assert by_key["position_concentration"].status == "alert"
    assert by_key["sector_concentration"].status == "unavailable"
    assert "行业分类" in by_key["sector_concentration"].detail
    assert by_key["drawdown"].status == "alert"
    assert by_key["stop_loss"].status == "alert"
    assert "不设置止损价" in by_key["stop_loss"].detail
    assert by_key["price_quality"].status == "ok"

    # 预警档
    watch = build_risk_flags(
        "27.00",
        SimpleNamespace(max_drawdown_pct="9.00", complete_snapshot_count=3),
        RiskCoverage(total_positions=1, priced_positions=1, missing_price=0, stale_price=1),
        Decimal("-6.0"),
        "CN:600519",
    )
    watch_by_key = {flag.key: flag for flag in watch}
    assert watch_by_key["position_concentration"].status == "watch"
    assert watch_by_key["drawdown"].status == "watch"
    assert watch_by_key["stop_loss"].status == "watch"
    assert watch_by_key["price_quality"].status == "watch"

    # 缺证据：集中度/回撤/亏损必须 unavailable，绝不冒充 ok；空组合的价格质量是 ok。
    empty = build_risk_flags(
        None,
        SimpleNamespace(max_drawdown_pct=None, complete_snapshot_count=1),
        RiskCoverage(total_positions=0, priced_positions=0, missing_price=0, stale_price=0),
        None,
        None,
    )
    empty_by_key = {flag.key: flag for flag in empty}
    assert empty_by_key["position_concentration"].status == "unavailable"
    assert empty_by_key["drawdown"].status == "unavailable"
    assert empty_by_key["stop_loss"].status == "unavailable"
    assert empty_by_key["price_quality"].status == "ok"


def test_drawdown_gap_never_claims_a_normal_or_complete_risk_flag():
    flags = build_risk_flags(
        None,
        SimpleNamespace(
            max_drawdown_pct="20.00",
            complete_snapshot_count=5,
            recovery_status="DATA_GAP",
            excluded_intervals=2,
        ),
        RiskCoverage(total_positions=0, priced_positions=0, missing_price=0, stale_price=0),
        None,
        None,
    )
    flag = {item.key: item for item in flags}["drawdown"]
    assert flag.status == "unavailable"
    assert "覆盖缺口" in flag.detail
    assert flag.metrics["max_drawdown_pct"] == "20.00"


def test_drawdown_no_drawdown_keeps_gap_visible_as_unavailable():
    flags = build_risk_flags(
        None,
        SimpleNamespace(
            max_drawdown_pct="0.00",
            complete_snapshot_count=3,
            recovery_status="DATA_GAP",
            excluded_intervals=1,
        ),
        RiskCoverage(total_positions=0, priced_positions=0, missing_price=0, stale_price=0),
        None,
        None,
    )
    flag = {item.key: item for item in flags}["drawdown"]
    assert flag.status == "unavailable"
    assert "覆盖缺口" in flag.detail


def test_price_quality_alerts_on_missing_price():
    coverage = RiskCoverage(total_positions=3, priced_positions=2, missing_price=1, stale_price=0)
    flags = build_risk_flags(
        "10.00",
        SimpleNamespace(max_drawdown_pct="1.00", complete_snapshot_count=2),
        coverage,
        Decimal("2.0"),
        "CN:600519",
    )
    by_key = {flag.key: flag for flag in flags}
    assert by_key["price_quality"].status == "alert"
    assert "缺价" in by_key["price_quality"].detail


@pytest.fixture
def risk_db_url(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'risk.db'}"
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.attributes["connection_url"] = url
    command.upgrade(cfg, "head")
    return url


@pytest.mark.asyncio
async def test_risk_endpoint_auth_and_structure(risk_db_url):
    engine = create_async_engine(risk_db_url)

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
                session, PortfolioAccountCreate(name="A股账户", currency="CNY")
            )
            await ledger.create_entry(
                session,
                acc.id,
                PortfolioEntryCreate(
                    request_id="00000000-0000-4000-8000-000000000101",
                    kind="DEPOSIT",
                    occurred_at=now - timedelta(days=2),
                    amount="200000",
                ),
            )
            await ledger.create_entry(
                session,
                acc.id,
                PortfolioEntryCreate(
                    request_id="00000000-0000-4000-8000-000000000102",
                    kind="BUY",
                    occurred_at=now - timedelta(days=1),
                    security_id=sec.id,
                    quantity="100",
                    price="1400",
                    fee="100",
                ),
            )

    app = create_app(Settings(api_token="risk-secret"))
    app.state.engine = engine
    app.state.session_factory = factory
    app.state.quote_service = quote_service
    headers = {"Authorization": "Bearer risk-secret"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/api/v1/analytics/risk")).status_code == 401
        res = await client.get("/api/v1/analytics/risk?base_currency=CNY", headers=headers)
        assert res.status_code == 200
        body = res.json()
        assert body["observation_only"] is True
        keys = {flag["key"] for flag in body["flags"]}
        assert keys == {
            "position_concentration",
            "sector_concentration",
            "drawdown",
            "stop_loss",
            "price_quality",
        }
        by_key = {flag["key"]: flag for flag in body["flags"]}
        # 无行业数据源时必须显式 unavailable。
        assert by_key["sector_concentration"]["status"] == "unavailable"
        # 只有 1 只持仓且报价可用。
        assert body["coverage"]["total_positions"] == 1
        assert body["coverage"]["missing_price"] == 0
        assert by_key["price_quality"]["status"] == "ok"
        # 单只持仓占满市值 -> 集中度必然触发 alert。
        assert by_key["position_concentration"]["status"] == "alert"
        assert body["by_market"]
        assert body["by_currency"]
        assert (
            await client.get("/api/v1/analytics/risk?base_currency=EUR", headers=headers)
        ).status_code == 422

    await engine.dispose()
