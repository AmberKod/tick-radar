"""V2.97 组合层网格寻优与样本外验证专项：切点语义、只吃样本内排序、异构轴展开。"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from cross_market.apps.api.main import create_app
from cross_market.modules.analytics.application import portfolio_grid as service
from cross_market.modules.analytics.application.portfolio_grid_schemas import (
    PortfolioGridRequest,
)
from cross_market.modules.analytics.domain import backtest as single
from cross_market.modules.analytics.domain import portfolio_backtest as engine
from cross_market.modules.analytics.domain import portfolio_grid as pg
from cross_market.shared.config import Settings
from cross_market.shared.exceptions import AppError

START = date(2026, 1, 5)


def _days(count: int) -> list[date]:
    return [START + timedelta(days=index) for index in range(count)]


def _bars(rows: list[tuple[date, str, str]]) -> tuple[engine.Bar, ...]:
    out = []
    for day, open_price, close_price in rows:
        price_open, price_close = Decimal(open_price), Decimal(close_price)
        out.append(
            engine.Bar(
                date=day,
                open=price_open,
                high=max(price_open, price_close),
                low=min(price_open, price_close),
                close=price_close,
            )
        )
    return tuple(out)


def _params(**overrides) -> single.Params:
    base = dict(
        fast=2,
        slow=3,
        fee_rate=Decimal(0),
        slippage_rate=Decimal(0),
        initial_cash=Decimal("100000"),
    )
    base.update(overrides)
    return single.Params(**base)


def _wave(symbol: str, weight: str, count: int = 160, phase: int = 0) -> engine.AssetSpec:
    """锯齿行情：保证均线有交叉，且两段都能跑出非零结果。"""
    rows = []
    for index in range(count):
        price = Decimal(10) + Decimal((index + phase) % 24 - 12) * Decimal("0.3")
        rows.append((_days(count)[index], str(price), str(price)))
    return engine.AssetSpec(symbol=symbol, weight=Decimal(weight), bars=_bars(rows))


def test_start_restarts_capital_at_the_cut():
    """样本外从切点重新起算：切点前涨了一倍也不继承，切点后平盘就该是 0%。"""
    days = _days(10)
    bars = _bars(
        [(day, "10", "10") for day in days[:5]]
        + [(days[5], "20", "20"), (days[6], "20", "20"), (days[7], "20", "20"),
           (days[8], "20", "20"), (days[9], "20", "20")]
    )
    other = _bars([(day, "10", "10") for day in days])
    assets = (
        engine.AssetSpec(symbol="CN:600000", weight=Decimal("0.5"), bars=bars),
        engine.AssetSpec(symbol="CN:600001", weight=Decimal("0.5"), bars=other),
    )
    params = _params()

    full = engine.run(assets, params, weight_mode="static", rebalance="none")
    out = engine.run(
        assets, params, weight_mode="static", rebalance="none", start=days[5]
    )

    assert full.total_return_pct == Decimal("50")
    # 切点后两只票都平盘，资金重新起算 → 0%。
    assert out.total_return_pct == 0
    assert out.start_date == days[5]
    assert out.trading_days == 5


def test_start_requires_at_least_two_common_days():
    days = _days(5)
    bars = _bars([(day, "10", "10") for day in days])
    assets = (
        engine.AssetSpec(symbol="CN:600000", weight=Decimal("0.5"), bars=bars),
        engine.AssetSpec(symbol="CN:600001", weight=Decimal("0.5"), bars=bars),
    )
    with pytest.raises(ValueError, match="不足 2 个"):
        engine.run(assets, _params(), weight_mode="static", rebalance="none", start=days[4])


def test_benchmark_follows_the_same_cut():
    days = _days(10)
    rising = _bars(
        [(day, "10", "10") for day in days[:5]]
        + [(days[5], "20", "20"), (days[6], "20", "20"), (days[7], "20", "20"),
           (days[8], "20", "20"), (days[9], "20", "20")]
    )
    flat = _bars([(day, "10", "10") for day in days])
    assets = (
        engine.AssetSpec(symbol="CN:600000", weight=Decimal("0.5"), bars=rising),
        engine.AssetSpec(symbol="CN:600001", weight=Decimal("0.5"), bars=flat),
    )
    params = _params()

    assert engine.benchmark_buy_and_hold(assets, params) == Decimal("50")
    # 切点后两只票都不动，等权基准也是 0%。
    assert engine.benchmark_buy_and_hold(assets, params, start=days[5]) == 0


def test_combinations_expand_only_the_live_strategies():
    base = _params()
    ma_only, ma_rejected = pg.combinations(
        ["ma_cross"],
        fast_values=[2, 3],
        slow_values=[3, 5],
        rsi_period_values=[7],
        oversold_values=[Decimal("20")],
        overbought_values=[Decimal("70")],
        base=base,
    )
    # fast=3 ≥ slow=3 被剔除。
    assert len(ma_only) == 3
    assert len(ma_rejected) == 1
    assert {item.strategy for item in ma_only} == {"ma_cross"}
    # 未用到的 RSI 轴不参与展开：周期保持 base 默认值。
    assert {item.rsi_period for item in ma_only} == {base.rsi_period}

    both, _ = pg.combinations(
        ["ma_cross", "rsi_reversal"],
        fast_values=[2, 3],
        slow_values=[3, 5],
        rsi_period_values=[7, 14],
        oversold_values=[Decimal("20")],
        overbought_values=[Decimal("70")],
        base=base,
    )
    # 异构组合两套轴相乘：3 组合法均线 × 2 组合法 RSI。
    assert len(both) == 6


def test_grid_request_rejects_oversized_mixed_grid():
    """异构组合默认取值相乘就是 144 组，超上限必须直接拒绝并说明原因。"""
    with pytest.raises(ValidationError, match="超过上限"):
        PortfolioGridRequest(
            symbols=[
                {"symbol": "CN:600000", "weight": "0.5", "strategy": "ma_cross"},
                {"symbol": "CN:600001", "weight": "0.5", "strategy": "rsi_reversal"},
            ]
        )


def test_grid_request_rejects_bad_legs():
    with pytest.raises(ValidationError, match="超过 1"):
        PortfolioGridRequest(
            symbols=[
                {"symbol": "CN:600000", "weight": "0.7"},
                {"symbol": "CN:600001", "weight": "0.5"},
            ],
            slow_values=[3],
            fast_values=[2],
        )
    with pytest.raises(ValidationError, match="重复"):
        PortfolioGridRequest(
            symbols=[
                {"symbol": "CN:600000", "weight": "0.4"},
                {"symbol": "cn:600000", "weight": "0.4"},
            ],
            slow_values=[3],
            fast_values=[2],
        )


class _FakeHistory:
    """按标的分派日线；`currency` 用来构造混币种组合。"""

    def __init__(self, series: dict[str, list[tuple[date, str, str]]], currency: str = "CNY"):
        self._series = series
        self._currency = currency
        self.calls: list[str] = []

    async def get_history(self, symbol: str, limit: int = 120, adjustment: str = "raw", **_):
        self.calls.append(symbol)
        rows = self._series[symbol]
        currency = "HKD" if symbol == "HK:00700" else self._currency
        bars = [
            SimpleNamespace(
                date=day,
                open=open_price,
                high=max(open_price, close_price),
                low=min(open_price, close_price),
                close=close_price,
                volume="1000",
            )
            for day, open_price, close_price in rows
        ]
        return SimpleNamespace(
            symbol=symbol,
            market=symbol.partition(":")[0],
            currency=currency,
            adjustment=adjustment,
            source="tencent_history_public",
            bars=bars,
        )


def _wave_rows(count: int = 160, phase: int = 0) -> list[tuple[date, str, str]]:
    days = _days(count)
    rows = []
    for index in range(count):
        price = Decimal(10) + Decimal((index + phase) % 24 - 12) * Decimal("0.3")
        rows.append((days[index], str(price), str(price)))
    return rows


def _request(**overrides) -> PortfolioGridRequest:
    body = {
        "symbols": [
            {"symbol": "CN:600000", "weight": "0.5"},
            {"symbol": "CN:600001", "weight": "0.5"},
        ],
        "limit": 160,
        "fast_values": [2, 3],
        "slow_values": [3, 5],
        "weight_mode": "static",
        "rebalance": "none",
        "fee_rate": "0",
        "slippage_rate": "0",
        "split_ratio": "0.6",
        "top_n": 3,
    }
    body.update(overrides)
    return PortfolioGridRequest(**body)


async def test_service_splits_on_common_days_and_reports_both_windows():
    fake = _FakeHistory({"CN:600000": _wave_rows(), "CN:600001": _wave_rows(phase=7)})
    response = await service.run_portfolio_grid(fake, _request())

    assert fake.calls == ["CN:600000", "CN:600001"]
    assert response.trading_days == 160
    assert response.split.in_sample_bars == 96
    assert response.split.out_sample_bars == 64
    assert response.split.out_sample_from > response.split.in_sample_to
    assert response.grid.strategies == ["ma_cross"]
    # 排序只吃样本内：候选按样本内总收益单调不增。
    in_returns = [Decimal(item.in_sample.total_return_pct) for item in response.candidates]
    assert in_returns == sorted(in_returns, reverse=True)
    assert response.best.rank == 1
    assert response.verdict in {"positive", "weaker", "negative"}
    assert len(response.best_out_sample_assets) == 2


async def test_service_reports_excess_against_equal_weight_benchmark():
    fake = _FakeHistory({"CN:600000": _wave_rows(), "CN:600001": _wave_rows(phase=7)})
    response = await service.run_portfolio_grid(fake, _request())

    assert response.benchmark.note.startswith("等权买入持有")
    expected = Decimal(response.best.out_sample.total_return_pct) - Decimal(
        response.benchmark.out_sample_return_pct
    )
    assert abs(Decimal(response.best.out_sample_excess_pct) - expected) < Decimal("0.01")


async def test_service_expands_both_axes_for_mixed_portfolio():
    fake = _FakeHistory({"CN:600000": _wave_rows(), "CN:600001": _wave_rows(phase=7)})
    response = await service.run_portfolio_grid(
        fake,
        _request(
            symbols=[
                {"symbol": "CN:600000", "weight": "0.5", "strategy": "ma_cross"},
                {"symbol": "CN:600001", "weight": "0.5", "strategy": "rsi_reversal"},
            ],
            fast_values=[2, 3],
            slow_values=[3, 5],
            rsi_period_values=[3, 5],
            oversold_values=["20"],
            overbought_values=["70"],
        ),
    )

    assert response.grid.strategies == ["ma_cross", "rsi_reversal"]
    # 生成 4 组均线 × 2 组 RSI = 8 组，其中 2 组快线≥慢线被剔除，实际评估 6 组。
    assert response.grid.combinations == 8
    assert response.grid.evaluated == 6
    assert response.best.params.fast is not None
    assert response.best.params.rsi_period is not None
    assert any("两套轴" in warning for warning in response.warnings)


async def test_service_rejects_mixed_currencies():
    fake = _FakeHistory({"CN:600000": _wave_rows(), "HK:00700": _wave_rows()})
    with pytest.raises(AppError) as exc:
        await service.run_portfolio_grid(
            fake,
            _request(
                symbols=[
                    {"symbol": "CN:600000", "weight": "0.5"},
                    {"symbol": "HK:00700", "weight": "0.5"},
                ]
            ),
        )
    assert exc.value.code == "PORTFOLIO_CURRENCY_MISMATCH"


async def test_service_rejects_when_in_sample_cannot_cover_warmup():
    # 100 个共同交易日、切分 50% → 样本内只有 50 天，装不下慢线 60 的预热。
    fake = _FakeHistory(
        {"CN:600000": _wave_rows(count=100), "CN:600001": _wave_rows(count=100)}
    )
    with pytest.raises(AppError) as exc:
        await service.run_portfolio_grid(
            fake,
            _request(fast_values=[2], slow_values=[60], split_ratio="0.5"),
        )
    assert exc.value.code == "PORTFOLIO_GRID_SAMPLE_INSUFFICIENT"
    assert "指标预热" in exc.value.message


def test_grid_endpoint_returns_split_and_candidates():
    app = create_app(Settings(api_token="grid-token"))
    with TestClient(app) as client:
        app.state.history_service = _FakeHistory(
            {"CN:600000": _wave_rows(), "CN:600001": _wave_rows(phase=7)}
        )
        res = client.post(
            "/api/v1/analytics/backtest/portfolio/grid",
            json={
                "symbols": [
                    {"symbol": "CN:600000", "weight": "0.5"},
                    {"symbol": "CN:600001", "weight": "0.5"},
                ],
                "limit": 160,
                "fast_values": [2, 3],
                "slow_values": [3, 5],
                "weight_mode": "static",
                "rebalance": "none",
                "fee_rate": "0",
                "slippage_rate": "0",
                "split_ratio": "0.6",
                "top_n": 2,
            },
            headers={"Authorization": "Bearer grid-token"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["observation_only"] is True
        assert body["split"]["in_sample_bars"] == 96
        assert len(body["candidates"]) == 2
        assert body["best"]["rank"] == 1
        assert body["grid"]["rank_by"] == "total_return"
