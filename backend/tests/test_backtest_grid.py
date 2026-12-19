"""V2.59 参数网格寻优与样本外验证专项。

重点不是「能不能跑」，而是三条容易被写错的边界：

1. 样本外资金必须从切点重新起算，不能继承样本内已赚到的仓位；
2. 排序只能吃样本内指标，样本外只做检验；
3. 算不出来的指标（夏普/年化）排到末尾，不能用 0 冒充。
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from cross_market.apps.api.main import create_app
from cross_market.modules.analytics.application import backtest as backtest_service
from cross_market.modules.analytics.application import backtest_grid as grid_service
from cross_market.modules.analytics.application.backtest_grid_schemas import BacktestGridRequest
from cross_market.modules.analytics.domain import backtest as engine
from cross_market.modules.analytics.domain import backtest_grid as grid
from cross_market.shared.config import Settings
from cross_market.shared.exceptions import AppError

START = date(2026, 1, 5)


def _trend_bars(n_up: int, n_down: int, step: str = "0.1") -> list[engine.Bar]:
    """先单边上涨 n_up 根、再单边下跌 n_down 根；用于制造「样本内好、样本外差」。"""
    closes: list[Decimal] = []
    price = Decimal("10")
    for _ in range(n_up):
        price += Decimal(step)
        closes.append(price)
    for _ in range(n_down):
        price -= Decimal(step)
        closes.append(price)
    bars: list[engine.Bar] = []
    previous = Decimal("10")
    for index, close in enumerate(closes):
        bars.append(
            engine.Bar(
                date=START + timedelta(days=index),
                open=previous,
                high=max(previous, close),
                low=min(previous, close),
                close=close,
            )
        )
        previous = close
    return bars


def _base_params(**overrides) -> engine.Params:
    base = dict(
        fee_rate=Decimal("0.0003"),
        slippage_rate=Decimal("0.0005"),
        initial_cash=Decimal("100000"),
    )
    base.update(overrides)
    return engine.Params(**base)


# --- 引擎：样本外切点 ---------------------------------------------------------


def test_trade_start_index_skips_warmup_and_resets_capital():
    """切点前只当预热：不成交、不记净值；切点当天资金回到初始值。"""
    bars = _trend_bars(60, 20)
    params = _base_params(fast=3, slow=10)

    full = engine.run(bars, params)
    split = 40
    sliced = engine.run(bars, params, trade_start_index=split)

    # 全段会有成交，样本外段从切点开始重新计算，净值点数必须等于切点后的根数。
    assert len(full.equity) == len(bars)
    assert len(sliced.equity) == len(bars) - split
    assert sliced.equity[0][0] == bars[split].date
    # 关键：切点当天资金从 10 万重新起算，不继承样本内已经赚到的涨幅
    # （样本内 10 → 14 已 +40%，若继承则首点会在 14 万附近）。
    first_marked = sliced.equity[0][1]
    assert params.initial_cash * Decimal("0.98") < first_marked
    assert first_marked < params.initial_cash * Decimal("1.02")
    # 全段在切点处已经赚到 28%，正是「绝不能带进样本外」的那部分盈亏。
    assert full.equity[split][1] > params.initial_cash * Decimal("1.2")
    # 样本外 bars/年化/暴露度必须按实际交易段长度计算，而非全段含预热长度（P0 回归）。
    active_len = len(bars) - split
    assert sliced.bars == active_len
    assert sliced.annualized_return_pct == engine._annualized(
        sliced.final_equity / params.initial_cash - 1, active_len
    )
    # 样本外不能凭空多出「切点之前」的成交。
    assert all(trade.entry_date >= bars[split].date for trade in sliced.trades)


def test_trade_start_index_rejects_out_of_range():
    bars = _trend_bars(20, 10)
    params = _base_params(fast=3, slow=5)
    with pytest.raises(ValueError, match="不能为负"):
        engine.run(bars, params, trade_start_index=-1)
    with pytest.raises(ValueError, match="超出样本范围"):
        engine.run(bars, params, trade_start_index=len(bars))
    with pytest.raises(ValueError, match="可交易日不足"):
        engine.run(bars, params, trade_start_index=len(bars) - 1)


def test_default_start_index_keeps_original_behaviour():
    bars = _trend_bars(40, 10)
    params = _base_params(fast=3, slow=8)
    assert engine.run(bars, params) == engine.run(bars, params, trade_start_index=0)


# --- 组合生成 ----------------------------------------------------------------


def test_ma_grid_drops_fast_not_below_slow():
    accepted, rejected = grid.ma_combinations([3, 20], [5, 10], _base_params())
    combos = {(item.fast, item.slow) for item in accepted}
    assert combos == {(3, 5), (3, 10)}
    assert len(rejected) == 2
    assert all("快线窗口必须小于慢线窗口" in item.reason for item in rejected)


def test_rsi_grid_drops_invalid_threshold_pairs():
    accepted, rejected = grid.rsi_combinations(
        [7],
        [Decimal("70"), Decimal("30")],
        [Decimal("60"), Decimal("80")],
        _base_params(),
    )
    pairs = {(item.oversold, item.overbought) for item in accepted}
    # (70, 60) 超卖大于超买，必须剔除；(70, 80) 虽然偏高但仍然合法，不能误杀。
    assert pairs == {
        (Decimal("30"), Decimal("60")),
        (Decimal("30"), Decimal("80")),
        (Decimal("70"), Decimal("80")),
    }
    assert len(rejected) == 1


# --- 排序与基准 --------------------------------------------------------------


def test_sort_key_pushes_unavailable_metric_to_the_end():
    """夏普为 None 不等于「夏普最差」，但排序总得有个位置，显式压到末尾。"""
    bars_flat = [engine.Bar(START, Decimal(10), Decimal(10), Decimal(10), Decimal(10))] * 6
    flat = engine.run_ma_cross(bars_flat, _base_params(fast=2, slow=3))
    assert flat.sharpe is None

    trending = engine.run_ma_cross(_trend_bars(30, 5), _base_params(fast=3, slow=10))
    assert trending.sharpe is not None

    ordered = sorted(
        [(flat, _base_params(fast=2, slow=3)), (trending, _base_params(fast=3, slow=10))],
        key=lambda item: grid.sort_key(item[0], item[1], "sharpe"),
    )
    assert ordered[0][0] is trending
    assert ordered[1][0] is flat


def test_buy_and_hold_uses_range_endpoints():
    bars = _trend_bars(10, 0)
    # 起点开盘 10，终点收盘 11。
    assert grid.buy_and_hold_return_pct(bars) == Decimal(10)
    # 只算前 5 根：起点开盘 10，第 5 根收盘 10.5。
    assert grid.buy_and_hold_return_pct(bars, 0, 4) == Decimal("5")


def test_out_sample_verdict_reports_facts_not_advice():
    verdict, warning = grid.out_sample_verdict(Decimal("30"), Decimal("-5"), Decimal("2"))
    assert verdict == "negative"
    assert "过拟合风险" in (warning or "")

    verdict, warning = grid.out_sample_verdict(Decimal("30"), Decimal("1"), Decimal("5"))
    assert verdict == "weaker"
    assert "未创造超额收益" in (warning or "")

    verdict, warning = grid.out_sample_verdict(Decimal("30"), Decimal("12"), Decimal("5"))
    assert verdict == "positive"
    assert "衰减属正常范围" in (warning or "")


# --- 服务编排 ----------------------------------------------------------------


class _FakeHistory:
    def __init__(self, bars: list[engine.Bar], source: str = "tencent_history_public"):
        self._bars = bars
        self._source = source
        self.calls = 0

    async def get_history(self, symbol: str, limit: int = 120, adjustment: str = "raw", **_):
        self.calls += 1
        return SimpleNamespace(
            symbol=symbol,
            market="CN",
            currency="CNY",
            adjustment=adjustment,
            source=self._source,
            bars=[
                SimpleNamespace(
                    date=bar.date,
                    open=str(bar.open),
                    high=str(bar.high),
                    low=str(bar.low),
                    close=str(bar.close),
                    volume="1000",
                )
                for bar in self._bars
            ],
        )


async def test_service_ranks_by_in_sample_only_and_splits_bars():
    history = _FakeHistory(_trend_bars(100, 100))
    request = BacktestGridRequest(
        symbol="CN:600519",
        limit=200,
        fast_values=[3, 5, 10],
        slow_values=[20, 30],
        split_ratio=Decimal("0.6"),
        top_n=5,
    )
    response = await grid_service.run_grid(history, request)

    # 一次取数：网格不该为每组参数各取一次历史日线。
    assert history.calls == 1
    assert response.split.in_sample_bars == 120
    assert response.split.out_sample_bars == 80
    assert response.split.in_sample_from == response.from_date
    assert response.split.out_sample_to == response.to_date
    assert response.grid.evaluated == 6
    assert response.grid.combinations == 6
    assert len(response.candidates) == 5
    assert response.best.rank == 1

    # 排序只吃样本内：候选的样本内收益必须单调不增。
    returns = [Decimal(item.in_sample.total_return_pct) for item in response.candidates]
    assert returns == sorted(returns, reverse=True)
    # 样本外可以乱序——那正是要暴露的东西。
    assert all(item.out_sample.trade_count >= 0 for item in response.candidates)
    # 样本外收益 = 样本内 - 衰减。
    for item in response.candidates:
        assert Decimal(item.return_decay_pct) == Decimal(item.in_sample.total_return_pct) - Decimal(
            item.out_sample.total_return_pct
        )


async def test_service_marks_overfitting_when_out_sample_loses_money():
    """样本内单边上涨、样本外单边下跌：最优参数在样本外必然难看。"""
    history = _FakeHistory(_trend_bars(90, 90))
    response = await grid_service.run_grid(
        history,
        BacktestGridRequest(
            symbol="CN:600519",
            limit=200,
            fast_values=[3, 5],
            slow_values=[10, 20],
            split_ratio=Decimal("0.5"),
            top_n=3,
        ),
    )
    joined = " ".join(response.warnings)
    assert "样本外" in joined
    assert response.verdict in {"positive", "weaker", "negative"}
    assert response.benchmark.out_sample_return_pct.startswith("-")


async def test_service_rejects_when_no_combination_fits():
    history = _FakeHistory(_trend_bars(30, 30))
    with pytest.raises(AppError) as exc:
        await grid_service.run_grid(
            history,
            BacktestGridRequest(
                symbol="CN:600519",
                limit=120,
                fast_values=[2],
                slow_values=[250],
                split_ratio=Decimal("0.5"),
            ),
        )
    assert exc.value.status == 422
    # 样本内 30 根装不下慢线 250 → 在切分校验阶段就被拦下。
    assert exc.value.code == "BACKTEST_GRID_SAMPLE_INSUFFICIENT"


# --- 端点 --------------------------------------------------------------------


def _client(history) -> TestClient:
    app = create_app(Settings(api_token="test-token"))
    client = TestClient(app)
    client.__enter__()
    app.state.history_service = history
    return client


def test_grid_endpoint_returns_both_segments_and_requires_auth():
    client = _client(_FakeHistory(_trend_bars(100, 100)))
    try:
        payload = {
            "symbol": "CN:600519",
            "limit": 200,
            "fast_values": [3, 5],
            "slow_values": [10, 20],
            "split_ratio": "0.6",
            "top_n": 3,
        }
        assert client.post("/api/v1/analytics/backtest/grid", json=payload).status_code == 401

        headers = {"Authorization": "Bearer test-token"}
        ok = client.post("/api/v1/analytics/backtest/grid", json=payload, headers=headers)
        assert ok.status_code == 200
        body = ok.json()
        assert body["observation_only"] is True
        assert body["grid"]["evaluated"] == 4
        assert body["split"]["ratio_pct"] == "60.00"
        assert len(body["candidates"]) == 3
        assert body["best"]["params"]["strategy"] == "ma_cross"
        assert body["best"]["params"]["fast"] is not None
        assert body["lookahead_guard"] == backtest_service.LOOKAHEAD_GUARD
        assert isinstance(body["best"]["in_sample"]["total_return_pct"], str)
        assert body["benchmark"]["note"].startswith("买入持有基准")
        # 同一请求两次结果必须完全一致（无随机、无缓存污染）。
        again = client.post("/api/v1/analytics/backtest/grid", json=payload, headers=headers)
        assert again.json() == body
    finally:
        client.__exit__(None, None, None)


def test_grid_endpoint_enforces_budget_and_param_gates():
    client = _client(_FakeHistory(_trend_bars(100, 100)))
    headers = {"Authorization": "Bearer test-token"}
    try:
        # 21 × 6 = 126 > 120
        too_many = client.post(
            "/api/v1/analytics/backtest/grid",
            json={
                "symbol": "CN:600519",
                "limit": 200,
                "fast_values": list(range(2, 23)),
                "slow_values": [10, 20, 30, 40, 50, 60],
            },
            headers=headers,
        )
        assert too_many.status_code == 422

        bad_range = client.post(
            "/api/v1/analytics/backtest/grid",
            json={"symbol": "CN:600519", "limit": 200, "fast_values": [1]},
            headers=headers,
        )
        assert bad_range.status_code == 422

        bad_ratio = client.post(
            "/api/v1/analytics/backtest/grid",
            json={"symbol": "CN:600519", "limit": 200, "split_ratio": "0.95"},
            headers=headers,
        )
        assert bad_ratio.status_code == 422

        unknown_strategy = client.post(
            "/api/v1/analytics/backtest/grid",
            json={"symbol": "CN:600519", "strategy": "magic"},
            headers=headers,
        )
        assert unknown_strategy.status_code == 422
    finally:
        client.__exit__(None, None, None)


def test_grid_endpoint_supports_rsi_strategy():
    client = _client(_FakeHistory(_trend_bars(80, 80)))
    headers = {"Authorization": "Bearer test-token"}
    try:
        res = client.post(
            "/api/v1/analytics/backtest/grid",
            json={
                "symbol": "CN:600519",
                "strategy": "rsi_reversal",
                "limit": 160,
                "rsi_period_values": [5, 10],
                "oversold_values": ["25", "35"],
                "overbought_values": ["65", "75"],
                "split_ratio": "0.6",
                "top_n": 4,
            },
            headers=headers,
        )
        assert res.status_code == 200
        body = res.json()
        assert body["strategy"] == "rsi_reversal"
        assert body["grid"]["evaluated"] == 8
        best = body["best"]["params"]
        assert best["strategy"] == "rsi_reversal"
        assert best["rsi_period"] in {5, 10}
        # 均线参数在 RSI 策略下不适用，必须为 null 而不是 0。
        assert best["fast"] is None and best["slow"] is None
        assert "RSI 超卖反转" in " ".join(body["warnings"])
    finally:
        client.__exit__(None, None, None)
