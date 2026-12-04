"""V2.53 历史回测骨架专项：防未来函数、成本口径、指标边界与端点契约。"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from cross_market.apps.api.main import create_app
from cross_market.modules.analytics.application import backtest as backtest_service
from cross_market.modules.analytics.application.backtest_schemas import BacktestRequest
from cross_market.modules.analytics.domain import backtest as engine
from cross_market.shared.config import Settings
from cross_market.shared.exceptions import AppError

START = date(2026, 10, 1)


def _bar(index: int, open_price: str, close_price: str) -> engine.Bar:
    price_open, price_close = Decimal(open_price), Decimal(close_price)
    return engine.Bar(
        date=START + timedelta(days=index),
        open=price_open,
        high=max(price_open, price_close),
        low=min(price_open, price_close),
        close=price_close,
    )


def _series(rows: list[tuple[str, str]]) -> list[engine.Bar]:
    return [_bar(index, open_price, close) for index, (open_price, close) in enumerate(rows)]


def _crossover_rows() -> list[tuple[str, str]]:
    """前 5 根横盘、第 6 根收盘跳涨、第 7 根高开，用于验证成交落在次日开盘。"""
    return [
        ("10", "10"),
        ("10", "10"),
        ("10", "10"),
        ("10", "10"),
        ("10", "10"),
        ("10", "20"),
        ("20.5", "20.5"),
        ("20.5", "20.5"),
        ("20.5", "5"),
        ("5.5", "5.5"),
    ]


def _params(**overrides) -> engine.Params:
    base = dict(
        fast=2,
        slow=3,
        fee_rate=Decimal("0.0003"),
        slippage_rate=Decimal("0.0005"),
        initial_cash=Decimal("100000"),
    )
    base.update(overrides)
    return engine.Params(**base)


def test_sma_does_not_warm_up_with_fake_values():
    values = [Decimal(i) for i in range(1, 6)]
    line = engine.sma(values, 3)
    assert line[0] is None and line[1] is None
    assert line[2:] == [Decimal(2), Decimal(3), Decimal(4)]


def test_signal_from_previous_close_fills_at_next_open():
    bars = _series(_crossover_rows())
    result = engine.run_ma_cross(bars, _params())

    assert len(result.trades) == 1
    trade = result.trades[0]
    # 第 5 根收盘才出现金叉，成交必须落在第 6 根开盘 20.5，而不是第 5 根收盘 20。
    assert trade.entry_date == bars[6].date
    assert trade.entry_price == Decimal("20.5") * Decimal("1.0005")
    assert trade.entry_price != Decimal("20") * Decimal("1.0005")
    # 第 8 根收盘死叉，成交落在第 9 根开盘 5.5。
    assert trade.exit_date == bars[9].date
    assert trade.exit_price == Decimal("5.5") * Decimal("0.9995")
    assert trade.holding_bars == 3


def test_trade_return_deducts_both_sides_of_cost():
    bars = _series(_crossover_rows())
    result = engine.run_ma_cross(bars, _params())
    trade = result.trades[0]

    net_entry = Decimal("20.5") * Decimal("1.0005") * Decimal("1.0003")
    net_exit = Decimal("5.5") * Decimal("0.9995") * Decimal("0.9997")
    expected = (net_exit / net_entry - 1) * 100
    assert abs(trade.return_pct - expected) < Decimal("0.0000001")
    assert trade.return_pct < 0


def test_flat_series_produces_no_trade_and_no_fake_metrics():
    bars = _series([("10", "10")] * 8)
    result = engine.run_ma_cross(bars, _params())

    assert result.trades == []
    assert result.total_return_pct == 0
    assert result.win_rate_pct is None
    assert result.sharpe is None  # 零方差时不给数字，不伪造无穷大
    assert result.exposure_pct == 0
    assert result.open_position is False
    assert result.final_equity == Decimal("100000")


def test_max_drawdown_measured_on_marked_equity():
    rows = [
        ("10", "10"),
        ("10", "10"),
        ("10", "10"),
        ("10", "20"),
        ("20", "30"),
        ("30", "15"),
        ("15", "15"),
    ]
    result = engine.run_ma_cross(_series(rows), _params())
    # 持仓期净值从峰值回落到 15，回撤必然为正且不超过 100%。
    assert result.max_drawdown_pct > 0
    assert result.max_drawdown_pct <= 100
    assert result.open_position is True


def test_rejects_insufficient_sample_and_bad_params():
    with pytest.raises(ValueError, match="样本不足"):
        engine.run_ma_cross(_series([("10", "10")] * 4), _params())
    with pytest.raises(ValueError, match="快线窗口必须小于慢线窗口"):
        engine.run_ma_cross(_series(_crossover_rows()), _params(fast=3, slow=3))
    with pytest.raises(ValueError, match="初始资金"):
        engine.run_ma_cross(_series(_crossover_rows()), _params(initial_cash=Decimal(0)))


class _FakeHistory:
    def __init__(self, rows: list[tuple[str, str]], source: str = "tencent_history_public"):
        self._rows = rows
        self._source = source

    async def get_history(self, symbol: str, limit: int = 120, adjustment: str = "raw", **_):
        bars = [
            SimpleNamespace(
                date=START + timedelta(days=index),
                open=open_price,
                high=max(open_price, close),
                low=min(open_price, close),
                close=close,
                volume="1000",
            )
            for index, (open_price, close) in enumerate(self._rows)
        ]
        return SimpleNamespace(
            symbol=symbol,
            market="CN",
            currency="CNY",
            adjustment=adjustment,
            source=self._source,
            bars=bars,
        )


async def test_service_assembles_contract_and_discloses_limits():
    request = BacktestRequest(symbol="CN:600519", limit=60, fast=2, slow=3)
    response = await backtest_service.run_backtest(_FakeHistory(_crossover_rows()), request)

    assert response.bars_used == 10
    assert response.from_date == START
    assert response.metrics.trade_count == 1
    assert response.lookahead_guard == backtest_service.LOOKAHEAD_GUARD
    assert response.observation_only is True
    assert len(response.equity) == 10
    # 口径边界必须写进响应，不能被前端忽略。
    joined = " ".join(response.warnings)
    assert "复权口径" in joined and "不构成投资建议" in joined


async def test_service_marks_open_position_when_not_liquidated():
    rows = [("10", "10")] * 5 + [("11", "11"), ("12", "12"), ("13", "13"), ("14", "14")]
    response = await backtest_service.run_backtest(
        _FakeHistory(rows), BacktestRequest(symbol="CN:600519", limit=60, fast=2, slow=3)
    )
    assert response.open_position is True
    assert "未强制平仓" in " ".join(response.warnings)


async def test_service_rejects_non_positive_price_instead_of_dividing_by_zero():
    rows = [("10", "10")] * 5 + [("0", "0")]
    with pytest.raises(AppError) as exc:
        await backtest_service.run_backtest(
            _FakeHistory(rows), BacktestRequest(symbol="CN:600519", limit=60, fast=2, slow=3)
        )
    assert exc.value.status == 422
    assert exc.value.code == "BACKTEST_BAR_INVALID"


async def test_service_turns_unrecognized_symbol_into_422():
    """取数层对未知代码只抛 ValueError，不能让它变成 500。"""

    class _BadSymbol:
        async def get_history(self, *_, **__):
            raise ValueError("无法识别的标的代码")

    with pytest.raises(AppError) as exc:
        await backtest_service.run_backtest(_BadSymbol(), BacktestRequest(symbol="CN:999999"))
    assert exc.value.status == 422
    assert exc.value.code == "BACKTEST_SYMBOL_INVALID"
    assert "无法识别的标的代码" in exc.value.message


def test_backtest_endpoint_requires_auth_and_validates_params():
    app = create_app(Settings(api_token="test-token"))
    with TestClient(app) as client:
        app.state.history_service = _FakeHistory(_crossover_rows())

        assert (
            client.post("/api/v1/analytics/backtest", json={"symbol": "CN:600519"}).status_code
            == 401
        )

        headers = {"Authorization": "Bearer test-token"}
        ok = client.post(
            "/api/v1/analytics/backtest",
            json={"symbol": "CN:600519", "limit": 60, "fast": 2, "slow": 3},
            headers=headers,
        )
        assert ok.status_code == 200
        body = ok.json()
        assert body["symbol"] == "CN:600519"
        assert body["metrics"]["trade_count"] == 1
        assert isinstance(body["metrics"]["total_return_pct"], str)
        assert len(body["equity"]) == 10

        bad_window = client.post(
            "/api/v1/analytics/backtest",
            json={"symbol": "CN:600519", "limit": 60, "fast": 20, "slow": 5},
            headers=headers,
        )
        assert bad_window.status_code == 422

        too_short = client.post(
            "/api/v1/analytics/backtest",
            json={"symbol": "CN:600519", "limit": 60, "fast": 5, "slow": 200},
            headers=headers,
        )
        assert too_short.status_code == 422
