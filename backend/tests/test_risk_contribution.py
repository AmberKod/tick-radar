"""组合波动率与风险贡献专项（V2.55）。

覆盖纯函数引擎的数学恒等式（ΣCTR=σp、占比合计 100%）、共同交易日对齐、
退化与非法输入拒绝，以及端点的鉴权、参数门禁与 partial 降级语义。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cross_market.apps.api.main import create_app
from cross_market.modules.analytics.domain import risk_contribution as engine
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
START = date(2026, 6, 1)


def _series(symbol: str, closes: list[str], start: date = START) -> engine.PriceSeries:
    return engine.PriceSeries(
        symbol=symbol,
        points=tuple(
            (start + timedelta(days=index), Decimal(close)) for index, close in enumerate(closes)
        ),
    )


def _path(steps: int = 61, step: str = "0.01", start: str = "100") -> list[str]:
    """交替涨跌的确定性价格路径，避免随机数让断言飘。"""
    price = Decimal(start)
    delta = Decimal(step)
    closes: list[str] = []
    for index in range(steps):
        closes.append(format(price, "f"))
        price *= Decimal(1) + (delta if index % 2 == 0 else -delta)
    return closes


def test_identical_series_split_risk_evenly_and_ratio_is_one():
    closes = _path()
    result = engine.compute(
        {"A": _series("A", closes), "B": _series("B", closes)},
        {"A": Decimal("100"), "B": Decimal("100")},
    )
    assert result.samples == 60
    assert list(result.symbols) == ["A", "B"]
    for holding in result.holdings:
        assert holding.weight == Decimal("0.5")
        assert holding.contribution_pct is not None
        assert abs(holding.contribution_pct - Decimal("50")) < Decimal("0.0001")
    assert result.diversification_ratio is not None
    assert abs(result.diversification_ratio - Decimal(1)) < Decimal("0.0001")


def test_contributions_sum_to_portfolio_sigma_and_one_hundred_percent():
    left = _path(step="0.012")
    right = _path(step="0.007", start="40")
    result = engine.compute(
        {"A": _series("A", left), "B": _series("B", right)},
        {"A": Decimal("300"), "B": Decimal("100")},
    )
    total_pct = sum((item.contribution_pct for item in result.holdings), Decimal(0))
    total_daily = sum((item.contribution_daily for item in result.holdings), Decimal(0))
    assert abs(total_pct - Decimal(100)) < Decimal("0.0001")
    assert abs(total_daily - result.daily_sigma) < Decimal("1e-20")
    # 权重归一化：3:1
    assert result.holdings[0].weight == Decimal("0.75")
    assert result.holdings[1].weight == Decimal("0.25")
    # 年化只做等比缩放
    expected = result.daily_sigma * Decimal(252).sqrt() * Decimal(100)
    assert abs(result.annualized_sigma_pct - expected) < Decimal("1e-15")


def test_alignment_uses_common_dates_only():
    left = _series("A", _path(41))
    right_points = [
        point for point in _series("B", _path(41)).points if point[0] != START + timedelta(days=5)
    ]
    right = engine.PriceSeries(symbol="B", points=tuple(right_points))
    result = engine.compute({"A": left, "B": right}, {"A": Decimal(1), "B": Decimal(1)})
    assert result.samples == 39
    assert result.from_date == START
    assert result.to_date == START + timedelta(days=40)


def test_rejects_duplicate_date_non_positive_price_and_negative_weight():
    duplicated = _series("A", _path(35))
    duplicated = engine.PriceSeries("A", (*duplicated.points, duplicated.points[-1]))
    with pytest.raises(ValueError, match="重复日期"):
        engine.compute({"A": duplicated}, {"A": Decimal(1)})

    broken = _series("A", ["100"] * 34 + ["0"])
    with pytest.raises(ValueError, match="非正"):
        engine.compute({"A": broken}, {"A": Decimal(1)})

    ok = _series("A", _path(35))
    with pytest.raises(ValueError, match="不能为负"):
        engine.compute({"A": ok}, {"A": Decimal("-1")})


def test_rejects_insufficient_common_samples_and_zero_weight():
    short = _series("A", _path(20))
    with pytest.raises(ValueError, match="共同交易日"):
        engine.compute({"A": short}, {"A": Decimal(1)})

    ok = _series("A", _path(35))
    with pytest.raises(ValueError, match="权重合计为零"):
        engine.compute({"A": ok}, {"A": Decimal(0)})


def test_flat_prices_degrade_to_zero_instead_of_nan():
    flat = _series("A", ["100"] * 61)
    other = _series("B", ["50"] * 61)
    result = engine.compute({"A": flat, "B": other}, {"A": Decimal(1), "B": Decimal(1)})
    assert result.degenerate is True
    assert result.daily_sigma == 0
    assert result.diversification_ratio is None
    assert all(item.contribution_pct == 0 for item in result.holdings)


# ---------------------------------------------------------------- 端点


@pytest.fixture
def rc_db_url(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'risk-contribution.db'}"
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.attributes["connection_url"] = url
    command.upgrade(cfg, "head")
    return url


def _quote(symbol: str, price: str, name: str, now: datetime) -> QuoteDTO:
    return QuoteDTO(
        symbol=symbol,
        provider_symbol=symbol.split(":")[1],
        market="CN",
        currency="CNY",
        name=name,
        price=price,
        prev_close=price,
        change="0",
        change_pct="0",
        source="tencent_public",
        received_at=now,
        quality_status="UNKNOWN",
    )


class _FakeHistory:
    def __init__(self, frames: dict[str, list[str]], fail: set[str] | None = None):
        self._frames = frames
        self._fail = fail or set()
        self.calls: list[tuple[str, int, str]] = []

    async def get_history(self, symbol: str, limit: int = 120, adjustment: str = "raw", **_):
        self.calls.append((symbol, limit, adjustment))
        if symbol in self._fail:
            raise RuntimeError(f"{symbol} 行情源不可用")
        closes = self._frames[symbol][-limit:]
        bars = [
            SimpleNamespace(
                date=START + timedelta(days=index),
                open=close,
                high=close,
                low=close,
                close=close,
                volume="1000",
            )
            for index, close in enumerate(closes)
        ]
        return SimpleNamespace(
            symbol=symbol,
            market="CN",
            currency="CNY",
            adjustment=adjustment,
            source="tencent_history_public",
            bars=bars,
        )


async def _seed(factory) -> None:
    now = datetime.now(UTC)
    async with factory() as session:
        async with session.begin():
            first = await create_security(
                session,
                SecurityCreate(
                    symbol="CN:600519", exchange="SSE", security_type="STOCK", name="贵州茅台"
                ),
            )
            second = await create_security(
                session,
                SecurityCreate(
                    symbol="CN:000001", exchange="SZSE", security_type="STOCK", name="平安银行"
                ),
            )
            acc = await accounts.create_account(
                session, PortfolioAccountCreate(name="A股账户", currency="CNY")
            )
            await ledger.create_entry(
                session,
                acc.id,
                PortfolioEntryCreate(
                    request_id=str(uuid4()),
                    kind="DEPOSIT",
                    occurred_at=now - timedelta(days=3),
                    amount="400000",
                ),
            )
            await ledger.create_entry(
                session,
                acc.id,
                PortfolioEntryCreate(
                    request_id=str(uuid4()),
                    kind="BUY",
                    occurred_at=now - timedelta(days=2),
                    security_id=first.id,
                    quantity="100",
                    price="1500",
                    fee="10",
                ),
            )
            await ledger.create_entry(
                session,
                acc.id,
                PortfolioEntryCreate(
                    request_id=str(uuid4()),
                    kind="BUY",
                    occurred_at=now - timedelta(days=1),
                    security_id=second.id,
                    quantity="1000",
                    price="10",
                    fee="5",
                ),
            )


def _app(url: str, history: _FakeHistory):
    engine_db = create_async_engine(url)

    @event.listens_for(engine_db.sync_engine, "connect")
    def fk(conn, _):
        conn.execute("PRAGMA foreign_keys=ON")

    factory = async_sessionmaker(engine_db, expire_on_commit=False)
    now = datetime.now(UTC)
    quote_service = SimpleNamespace(
        snapshot=AsyncMock(
            return_value=QuotesResponse(
                quotes=[
                    _quote("CN:600519", "1600.00", "贵州茅台", now),
                    _quote("CN:000001", "11.00", "平安银行", now),
                ],
                checked_at=now,
            )
        )
    )
    app = create_app(Settings(api_token="rc-secret"))
    app.state.engine = engine_db
    app.state.session_factory = factory
    app.state.quote_service = quote_service
    app.state.history_service = history
    return app, factory


@pytest.mark.asyncio
async def test_endpoint_requires_auth_and_validates_window(rc_db_url):
    history = _FakeHistory({"CN:600519": _path(), "CN:000001": _path(start="10")})
    app, factory = _app(rc_db_url, history)
    await _seed(factory)
    headers = {"Authorization": "Bearer rc-secret"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/api/v1/analytics/risk-contribution")).status_code == 401
        assert (
            await client.get("/api/v1/analytics/risk-contribution?window=20", headers=headers)
        ).status_code == 422
        assert (
            await client.get("/api/v1/analytics/risk-contribution?window=251", headers=headers)
        ).status_code == 422

        res = await client.get("/api/v1/analytics/risk-contribution", headers=headers)
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "ok"
        assert body["observation_only"] is True
        assert body["fx_included"] is False
        assert body["window"]["samples"] == 60
        assert body["portfolio"]["holdings_total"] == 2
        assert body["portfolio"]["holdings_included"] == 2
        assert body["portfolio"]["annualized_volatility_pct"] is not None
        assert body["portfolio"]["coverage_weight_pct"] == "100.00"
        total = sum(Decimal(item["risk_contribution_pct"]) for item in body["holdings"])
        assert abs(total - Decimal(100)) < Decimal("0.02")
        assert all(item["included"] for item in body["holdings"])
        assert all(item["data_source"] == "tencent_history_public" for item in body["holdings"])
        assert "不构成风险预测" in " ".join(body["warnings"])


@pytest.mark.asyncio
async def test_endpoint_degrades_to_partial_when_one_symbol_has_no_history(rc_db_url):
    history = _FakeHistory(
        {"CN:600519": _path(), "CN:000001": _path(start="10")}, fail={"CN:000001"}
    )
    app, factory = _app(rc_db_url, history)
    await _seed(factory)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        res = await client.get(
            "/api/v1/analytics/risk-contribution",
            headers={"Authorization": "Bearer rc-secret"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "partial"
        assert body["portfolio"]["holdings_included"] == 1
        assert Decimal(body["portfolio"]["coverage_weight_pct"]) < Decimal(100)
        excluded = [item for item in body["holdings"] if not item["included"]]
        assert len(excluded) == 1
        assert "历史日线不可用" in excluded[0]["excluded_reason"]
        assert "未纳入计算" in " ".join(body["warnings"])


@pytest.mark.asyncio
async def test_endpoint_unavailable_when_no_positions(rc_db_url):
    history = _FakeHistory({"CN:600519": _path()})
    app, _factory = _app(rc_db_url, history)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        res = await client.get(
            "/api/v1/analytics/risk-contribution",
            headers={"Authorization": "Bearer rc-secret"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "unavailable"
        assert "当前没有持仓" in body["reason"]
        assert body["portfolio"]["annualized_volatility_pct"] is None


@pytest.mark.asyncio
async def test_endpoint_lists_holdings_when_all_unpriced(rc_db_url):
    """有仓但全部缺价时，必须把持仓列出来并说明原因，不能伪装成空仓。"""
    history = _FakeHistory({"CN:600519": _path(), "CN:000001": _path(start="10")})
    app, factory = _app(rc_db_url, history)
    await _seed(factory)
    now = datetime.now(UTC)
    app.state.quote_service = SimpleNamespace(
        snapshot=AsyncMock(return_value=QuotesResponse(quotes=[], checked_at=now))
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        res = await client.get(
            "/api/v1/analytics/risk-contribution",
            headers={"Authorization": "Bearer rc-secret"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "unavailable"
        assert "持仓均无可用估值" in body["reason"]
        assert body["portfolio"]["holdings_total"] == 2
        assert body["portfolio"]["holdings_included"] == 0
        assert {item["symbol"] for item in body["holdings"]} == {"CN:600519", "CN:000001"}
        assert all(not item["included"] for item in body["holdings"])
        assert all(item["excluded_reason"] for item in body["holdings"])
        # 缺价时不该去拉历史日线，省一次外部请求。
        assert history.calls == []
