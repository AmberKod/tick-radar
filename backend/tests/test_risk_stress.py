"""VaR / CVaR 与情景压力测试专项（V2.56）。

覆盖经验分位数的取值位置（tail 天数）、VaR≤CVaR≤最差日的单调性、
线性情景冲击的算术正确性，以及端点鉴权、置信度门禁与 partial 降级。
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
from cross_market.modules.analytics.domain import risk_stress as engine
from cross_market.modules.analytics.domain.formatting import fmt_amount_2, fmt_pct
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
START = date(2026, 5, 1)


def _series(symbol: str, closes: list[str]) -> engine.PriceSeries:
    from cross_market.modules.analytics.domain.risk_contribution import PriceSeries

    return PriceSeries(
        symbol=symbol,
        points=tuple(
            (START + timedelta(days=index), Decimal(close)) for index, close in enumerate(closes)
        ),
    )


def _flat_returns(steps: int, rate: str, start: str = "100") -> list[str]:
    price = Decimal(start)
    step = Decimal(1) + Decimal(rate)
    closes = [format(price, "f")]
    for _ in range(steps):
        price *= step
        closes.append(format(price, "f"))
    return closes


def _two_phase(steps_down: int, down: str, steps_up: int, up: str) -> list[str]:
    price = Decimal("100")
    closes = [format(price, "f")]
    for _ in range(steps_down):
        price *= Decimal(1) + Decimal(down)
        closes.append(format(price, "f"))
    for _ in range(steps_up):
        price *= Decimal(1) + Decimal(up)
        closes.append(format(price, "f"))
    return closes


def test_flat_loss_series_gives_exact_quantile_and_tail_days():
    closes = _flat_returns(40, "-0.01")
    result = engine.compute({"A": _series("A", closes)}, {"A": Decimal("1000")})
    assert result.samples == 40
    assert fmt_pct(result.var_return_pct) == "-1.00"
    assert fmt_pct(result.cvar_return_pct) == "-1.00"
    assert fmt_pct(result.worst_return_pct) == "-1.00"
    # 95% 置信度：floor(0.05 × 40) = 2 → 覆盖 3 个尾部交易日
    assert result.tail_days == 3
    # 全序列收益完全相同，「最差日」不唯一，只要求落在样本区间内
    assert result.from_date <= result.worst_date <= result.to_date


def test_worst_day_points_at_the_single_crash():
    closes = _two_phase(5, "0.001", 1, "-0.08") + _flat_returns(34, "0.002")[1:]
    result = engine.compute({"A": _series("A", closes)}, {"A": Decimal("1000")})
    assert fmt_pct(result.worst_return_pct) == "-8.00"
    assert result.worst_date == START + timedelta(days=6)


def test_ninety_nine_confidence_uses_single_tail_day():
    closes = _flat_returns(40, "-0.01")
    result = engine.compute(
        {"A": _series("A", closes)},
        {"A": Decimal("1000")},
        confidence_pct=Decimal("99"),
    )
    assert result.tail_days == 1
    assert fmt_pct(result.var_return_pct) == "-1.00"


def test_var_is_not_worse_than_cvar_and_monotonic_in_confidence():
    closes = _two_phase(10, "-0.02", 30, "0.01")
    series = {"A": _series("A", closes)}
    weights = {"A": Decimal("1000")}

    at_95 = engine.compute(series, weights, confidence_pct=Decimal("95"))
    at_99 = engine.compute(series, weights, confidence_pct=Decimal("99"))

    assert at_95.cvar_return_pct <= at_95.var_return_pct
    assert at_95.worst_return_pct <= at_95.cvar_return_pct
    assert at_99.var_return_pct <= at_95.var_return_pct
    # 前 10 天每天 -2%，尾部必然落在 -2%
    assert fmt_pct(at_95.var_return_pct) == "-2.00"
    assert fmt_pct(at_95.cvar_return_pct) == "-2.00"


def test_scenario_impacts_are_linear_arithmetic():
    closes = _flat_returns(40, "0.001")
    result = engine.compute(
        {"A": _series("A", closes), "B": _series("B", _flat_returns(40, "0.001", "40"))},
        {"A": Decimal("300"), "B": Decimal("100")},
    )
    by_key = {item.key: item for item in result.scenarios}

    assert fmt_amount_2(by_key["market_down_10"].amount) == "-40.00"
    assert fmt_pct(by_key["market_down_10"].pct_of_market_value) == "-10.00"
    # 第一大持仓（A，300/400 = 75%）单独跌 20% → -60，占持仓市值 -15%
    assert fmt_amount_2(by_key["top_holding_down_20"].amount) == "-60.00"
    assert fmt_pct(by_key["top_holding_down_20"].pct_of_market_value) == "-15.00"


def test_rejects_bad_confidence_and_insufficient_samples():
    closes = _flat_returns(40, "-0.01")
    series = {"A": _series("A", closes)}
    with pytest.raises(ValueError, match="置信度"):
        engine.compute(series, {"A": Decimal(1)}, confidence_pct=Decimal("100"))
    with pytest.raises(ValueError, match="置信度"):
        engine.compute(series, {"A": Decimal(1)}, confidence_pct=Decimal("49"))

    short = {"A": _series("A", _flat_returns(10, "-0.01"))}
    with pytest.raises(ValueError, match="共同交易日"):
        engine.compute(short, {"A": Decimal(1)})

    with pytest.raises(ValueError, match="不能为负"):
        engine.compute(series, {"A": Decimal("-1")})
    with pytest.raises(ValueError, match="权重合计为零"):
        engine.compute(series, {"A": Decimal(0)})


# ---------------------------------------------------------------- 端点


@pytest.fixture
def stress_db_url(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'stress.db'}"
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

    async def get_history(self, symbol: str, limit: int = 120, adjustment: str = "raw", **_):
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
    app = create_app(Settings(api_token="stress-secret"))
    app.state.engine = engine_db
    app.state.session_factory = factory
    app.state.quote_service = quote_service
    app.state.history_service = history
    return app, factory


@pytest.mark.asyncio
async def test_endpoint_requires_auth_and_validates_confidence(stress_db_url):
    history = _FakeHistory(
        {
            "CN:600519": _two_phase(10, "-0.02", 30, "0.01"),
            "CN:000001": _flat_returns(40, "0.002", "10"),
        }
    )
    app, factory = _app(stress_db_url, history)
    await _seed(factory)
    headers = {"Authorization": "Bearer stress-secret"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/api/v1/analytics/stress-test")).status_code == 401
        assert (
            await client.get("/api/v1/analytics/stress-test?confidence=90", headers=headers)
        ).status_code == 422
        assert (
            await client.get("/api/v1/analytics/stress-test?window=20", headers=headers)
        ).status_code == 422

        res = await client.get("/api/v1/analytics/stress-test", headers=headers)
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "ok"
        assert body["confidence_pct"] == "95.00"
        assert body["window"]["samples"] == 40
        assert body["market_value"] is not None
        var = body["var"]
        assert var["method"] == "historical_simulation"
        assert var["horizon_days"] == 1
        assert Decimal(var["cvar_return_pct"]) <= Decimal(var["var_return_pct"])
        assert Decimal(var["var_loss_amount"]) > 0
        keys = {item["key"] for item in body["scenarios"]}
        assert keys == {"market_down_5", "market_down_10", "top_holding_down_20"}
        assert "不保证未来单日损失" in " ".join(body["warnings"])

        high = await client.get("/api/v1/analytics/stress-test?confidence=99", headers=headers)
        assert high.status_code == 200
        assert Decimal(high.json()["var"]["var_return_pct"]) <= Decimal(var["var_return_pct"])


@pytest.mark.asyncio
async def test_endpoint_degrades_to_partial_when_a_symbol_has_no_history(stress_db_url):
    history = _FakeHistory(
        {"CN:600519": _flat_returns(40, "-0.01"), "CN:000001": _flat_returns(40, "0.001")},
        fail={"CN:000001"},
    )
    app, factory = _app(stress_db_url, history)
    await _seed(factory)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        res = await client.get(
            "/api/v1/analytics/stress-test",
            headers={"Authorization": "Bearer stress-secret"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "partial"
        assert Decimal(body["coverage_weight_pct"]) < Decimal(100)
        assert "未纳入计算" in " ".join(body["warnings"])
