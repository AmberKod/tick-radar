"""V2.91 组合级回测专项：权重分配、再平衡算术、日历错位、贡献恒等式与端点契约。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from cross_market.apps.api.main import create_app
from cross_market.modules.analytics.application import portfolio_backtest as service
from cross_market.modules.analytics.application.portfolio_backtest_schemas import (
    PortfolioBacktestRequest,
)
from cross_market.modules.analytics.domain import backtest as single
from cross_market.modules.analytics.domain import portfolio_backtest as engine
from cross_market.shared.config import Settings
from cross_market.shared.exceptions import AppError

JAN = [date(2026, 1, 5 + index) for index in range(5)]
FEB = [date(2026, 2, 2 + index) for index in range(5)]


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


def _spec(symbol: str, weight: str, bars: tuple[engine.Bar, ...]) -> engine.AssetSpec:
    return engine.AssetSpec(symbol=symbol, weight=Decimal(weight), bars=bars)


def test_static_weights_hold_through_price_move():
    """固定权重、不再平衡：A 翻倍、B 不动，等权组合收益恰为 50%。"""
    asset_a = _spec(
        "CN:600000",
        "0.5",
        _bars([(day, "10", "10") for day in JAN[:4]] + [(JAN[4], "10", "20")]),
    )
    asset_b = _spec("CN:600001", "0.5", _bars([(day, "10", "10") for day in JAN]))

    result = engine.run(
        (asset_a, asset_b), _params(), weight_mode="static", rebalance="none"
    )

    assert result.total_return_pct == Decimal("50")
    assert result.final_equity == Decimal("150000")
    assert result.rebalance_count == 1
    assert result.skipped_rebalances == 0


def test_monthly_rebalance_trims_the_winner_and_lowers_return():
    """每月再平衡把涨多的 A 卖回目标权重，A 继续上涨时组合收益低于不再平衡。"""
    asset_a = _spec(
        "CN:600000",
        "0.5",
        _bars(
            [(day, "10", "10") for day in JAN]
            + [(FEB[0], "20", "20"), (FEB[1], "20", "25"), (FEB[2], "25", "30"),
               (FEB[3], "30", "40"), (FEB[4], "40", "40")]
        ),
    )
    asset_b = _spec("CN:600001", "0.5", _bars([(day, "10", "10") for day in JAN + FEB]))

    drifted = engine.run(
        (asset_a, asset_b), _params(), weight_mode="static", rebalance="none"
    )
    trimmed = engine.run(
        (asset_a, asset_b), _params(), weight_mode="static", rebalance="monthly"
    )

    # 不再平衡：5000 股 A × 40 + 5000 股 B × 10 = 250000。
    assert drifted.total_return_pct == Decimal("150")
    # 二月首日把 A 卖回 3750 股、B 买回 7500 股：3750 × 40 + 7500 × 10 = 225000。
    assert trimmed.total_return_pct == Decimal("125")
    assert trimmed.rebalance_count == 2
    assert trimmed.turnover_pct is not None and trimmed.turnover_pct > 0


def test_signal_mode_leaves_bearish_asset_in_cash():
    """信号为假的标的权重归零，资金回到现金；且建仓必须等指标预热完成。"""
    rising = _bars([(JAN[index], str(10 + index), str(10 + index)) for index in range(5)])
    falling = _bars([(JAN[index], str(20 - index), str(20 - index)) for index in range(5)])

    result = engine.run(
        (_spec("CN:600000", "0.5", rising), _spec("CN:600001", "0.5", falling)),
        _params(),
        weight_mode="signal",
        rebalance="none",
    )

    bearish = result.assets[1]
    assert bearish.final_value == 0
    assert bearish.trade_count == 0
    assert bearish.contribution_pct == 0
    # slow=3，第 3 根（index 2）才有均线，因此建仓日必须是 JAN[3] 而不是 JAN[0]。
    assert result.start_date == JAN[3]
    # 首日一半资金按目标权重买 A，另一半始终留作现金（按开盘价折算股数，允许分位误差）。
    assert abs(result.cash[0][1] - Decimal("50000")) < Decimal("0.01")
    assert abs(
        result.assets[0].final_value - Decimal("50000") * Decimal(14) / Decimal(13)
    ) < Decimal("0.01")


def test_missing_bars_are_marked_stale_and_skip_the_rebalance():
    """B 在二月整段没有 Bar：估值沿用最后收盘、不交易，该月再平衡整段跳过。"""
    asset_a = _spec(
        "CN:600000",
        "0.5",
        _bars([(day, "10", "10") for day in JAN + FEB]),
    )
    asset_b = _spec("CN:600001", "0.5", _bars([(day, "10", "10") for day in JAN]))

    result = engine.run(
        (asset_a, asset_b), _params(), weight_mode="static", rebalance="monthly"
    )

    assert result.skipped_rebalances == 1
    assert result.assets[1].stale_days == len(FEB)
    assert result.assets[1].max_stale_streak == len(FEB)
    assert result.assets[0].stale_days == 0
    # 只建仓一次，二月没有再平衡。
    assert result.rebalance_count == 1


def test_contributions_sum_to_total_return():
    """逐标的贡献之和必须恒等于组合总收益，否则资金流算错了。"""
    asset_a = _spec(
        "CN:600000",
        "0.5",
        _bars(
            [(day, "10", "10") for day in JAN]
            + [(FEB[0], "20", "20"), (FEB[1], "20", "25"), (FEB[2], "25", "30"),
               (FEB[3], "30", "40"), (FEB[4], "40", "40")]
        ),
    )
    asset_b = _spec("CN:600001", "0.5", _bars([(day, "10", "10") for day in JAN + FEB]))

    result = engine.run(
        (asset_a, asset_b), _params(), weight_mode="static", rebalance="monthly"
    )

    total = sum((asset.contribution_pct for asset in result.assets), Decimal(0))
    assert abs(total - result.total_return_pct) < Decimal("0.0000001")


def test_cash_buffer_is_never_invested():
    """权重合计 80% 时，剩余 20% 必须一直留在现金，不被悄悄投入。"""
    asset_a = _spec(
        "CN:600000", "0.4", _bars([(day, "10", "10") for day in JAN])
    )
    asset_b = _spec(
        "CN:600001", "0.4", _bars([(day, "10", "10") for day in JAN])
    )

    result = engine.run(
        (asset_a, asset_b), _params(), weight_mode="static", rebalance="none"
    )

    assert result.total_return_pct == 0
    assert result.cash_weight_avg_pct == Decimal("20")
    assert result.final_equity == Decimal("100000")


def test_benchmark_matches_equal_weight_buy_and_hold():
    asset_a = _spec(
        "CN:600000",
        "0.5",
        _bars([(day, "10", "10") for day in JAN[:4]] + [(JAN[4], "10", "20")]),
    )
    asset_b = _spec("CN:600001", "0.5", _bars([(day, "10", "10") for day in JAN]))

    benchmark = engine.benchmark_buy_and_hold((asset_a, asset_b), _params())
    assert benchmark == Decimal("50")


def test_rejects_illegal_portfolios():
    bars = _bars([(day, "10", "10") for day in JAN])
    with pytest.raises(ValueError, match="超过 100%"):
        engine.run(
            (_spec("CN:600000", "0.7", bars), _spec("CN:600001", "0.5", bars)),
            _params(),
            weight_mode="static",
            rebalance="none",
        )
    with pytest.raises(ValueError, match="重复"):
        engine.run(
            (_spec("CN:600000", "0.5", bars), _spec("CN:600000", "0.3", bars)),
            _params(),
            weight_mode="static",
            rebalance="none",
        )
    with pytest.raises(ValueError, match="目标权重"):
        engine.run(
            (_spec("CN:600000", "0", bars), _spec("CN:600001", "0.5", bars)),
            _params(),
            weight_mode="static",
            rebalance="none",
        )
    with pytest.raises(ValueError, match="样本不足"):
        engine.run(
            (
                _spec("CN:600000", "0.5", bars[:3]),
                _spec("CN:600001", "0.5", bars),
            ),
            _params(),
            weight_mode="static",
            rebalance="none",
        )


def test_rejects_unknown_mode_and_frequency():
    bars = _bars([(day, "10", "10") for day in JAN])
    specs = (_spec("CN:600000", "0.5", bars), _spec("CN:600001", "0.5", bars))
    with pytest.raises(ValueError, match="权重模式"):
        engine.run(specs, _params(), weight_mode="magic", rebalance="none")
    with pytest.raises(ValueError, match="再平衡频率"):
        engine.run(specs, _params(), weight_mode="static", rebalance="hourly")


def test_request_rejects_weight_sum_over_one_and_duplicates():
    with pytest.raises(ValidationError, match="超过 1"):
        PortfolioBacktestRequest(
            symbols=[
                {"symbol": "CN:600000", "weight": "0.7"},
                {"symbol": "CN:600001", "weight": "0.5"},
            ]
        )
    with pytest.raises(ValidationError, match="重复"):
        PortfolioBacktestRequest(
            symbols=[
                {"symbol": "cn:600000", "weight": "0.4"},
                {"symbol": "CN:600000", "weight": "0.4"},
            ]
        )


def test_request_normalizes_symbol_case():
    request = PortfolioBacktestRequest(
        symbols=[
            {"symbol": " cn:600000 ", "weight": "0.5"},
            {"symbol": "cn:600001", "weight": "0.5"},
        ]
    )
    assert [leg.symbol for leg in request.symbols] == ["CN:600000", "CN:600001"]


class _FakeHistory:
    """按标的分派日线；`currencies` 用来构造混币种组合。"""

    def __init__(self, series: dict[str, list[tuple[date, str, str]]], currency: str = "CNY"):
        self._series = series
        self._currency = currency
        self.calls: list[str] = []

    async def get_history(self, symbol: str, limit: int = 120, adjustment: str = "raw", **_):
        self.calls.append(symbol)
        rows = self._series[symbol]
        currency = self._currency
        if symbol == "HK:00700":
            currency = "HKD"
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
        market = symbol.partition(":")[0]
        return SimpleNamespace(
            symbol=symbol,
            market=market,
            currency=currency,
            adjustment=adjustment,
            source="tencent_history_public",
            bars=bars,
        )


async def test_service_assembles_contract_with_benchmark_and_warnings():
    fake = _FakeHistory(
        {
            "CN:600000": [(day, "10", "10") for day in JAN[:4]] + [(JAN[4], "10", "20")],
            "CN:600001": [(day, "10", "10") for day in JAN],
        }
    )
    request = PortfolioBacktestRequest(
        symbols=[
            {"symbol": "CN:600000", "weight": "0.5"},
            {"symbol": "CN:600001", "weight": "0.5"},
        ],
        limit=60,
        fast=2,
        slow=3,
        weight_mode="static",
        rebalance="none",
        fee_rate="0",
        slippage_rate="0",
    )

    response = await service.run_portfolio_backtest(fake, request)

    assert fake.calls == ["CN:600000", "CN:600001"]
    assert response.metrics.total_return_pct == "50.00"
    assert response.benchmark.total_return_pct == "50.00"
    assert response.benchmark.excess_pct == "0.00"
    assert response.currency == "CNY"
    assert response.start_date == JAN[0]
    assert len(response.equity) == len(JAN)
    assert [asset.target_weight_pct for asset in response.assets] == ["50.00", "50.00"]
    joined = " ".join(response.warnings)
    assert "不构成投资建议" in joined
    assert "再平衡只在所有标的当日均可交易的日期发生" in joined


async def test_service_rejects_mixed_currencies():
    fake = _FakeHistory(
        {
            "CN:600000": [(day, "10", "10") for day in JAN],
            "HK:00700": [(day, "10", "10") for day in JAN],
        }
    )
    request = PortfolioBacktestRequest(
        symbols=[
            {"symbol": "CN:600000", "weight": "0.5"},
            {"symbol": "HK:00700", "weight": "0.5"},
        ],
        limit=60,
        fast=2,
        slow=3,
    )

    with pytest.raises(AppError) as exc:
        await service.run_portfolio_backtest(fake, request)
    assert exc.value.status == 422
    assert exc.value.code == "PORTFOLIO_CURRENCY_MISMATCH"


def test_portfolio_endpoint_returns_metrics_and_equity():
    app = create_app(Settings(api_token="test-token"))
    with TestClient(app) as client:
        app.state.history_service = _FakeHistory(
            {
                "CN:600000": [(day, "10", "10") for day in JAN[:4]]
                + [(JAN[4], "10", "20")],
                "CN:600001": [(day, "10", "10") for day in JAN],
            }
        )
        res = client.post(
            "/api/v1/analytics/backtest/portfolio",
            json={
                "strategy": "ma_cross",
                "symbols": [
                    {"symbol": "CN:600000", "weight": "0.5"},
                    {"symbol": "CN:600001", "weight": "0.5"},
                ],
                "weight_mode": "static",
                "rebalance": "none",
                "limit": 60,
                "fast": 2,
                "slow": 3,
                "fee_rate": "0",
                "slippage_rate": "0",
            },
            headers={"Authorization": "Bearer test-token"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["metrics"]["total_return_pct"] == "50.00"
        assert body["observation_only"] is True
        assert len(body["assets"]) == 2
        assert len(body["equity"]) == len(JAN)
