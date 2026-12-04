"""回测编排：取历史日线 → 跑纯函数引擎 → 组装契约。

本服务只做三件事，不做策略解释、不给买卖建议：
1. 通过 `history_service` 取**已收盘**的历史日线（当日 Bar 不会被历史接口返回）；
2. 把字符串价格转成 Decimal 后交给纯函数引擎，参数非法时转成 422；
3. 补齐口径警告，让调用方无法把回测结果误读成实盘能力。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from cross_market.modules.analytics.application.backtest_schemas import (
    BacktestEquityPoint,
    BacktestMetrics,
    BacktestParamsEcho,
    BacktestRequest,
    BacktestResponse,
    BacktestTradeDTO,
)
from cross_market.modules.analytics.domain import backtest as engine
from cross_market.shared.exceptions import AppError

LOOKAHEAD_GUARD = "信号取自第 t 根收盘，成交在第 t+1 根开盘，且已计入滑点与手续费"

ADJUSTMENT_LABELS = {"raw": "不复权", "qfq": "前复权", "hfq": "后复权"}
STRATEGY_LABELS = {"ma_cross": "快慢均线交叉", "rsi_reversal": "RSI 超卖反转"}


def _bars_of(data) -> list[engine.Bar]:
    bars: list[engine.Bar] = []
    for item in data.bars:
        try:
            bar = engine.Bar(
                date=item.date,
                open=Decimal(item.open),
                high=Decimal(item.high),
                low=Decimal(item.low),
                close=Decimal(item.close),
            )
        except (ArithmeticError, ValueError) as exc:
            raise AppError(422, "BACKTEST_BAR_INVALID", "历史日线存在无法解析的价格") from exc
        if bar.open <= 0 or bar.close <= 0:
            raise AppError(422, "BACKTEST_BAR_INVALID", "历史日线存在非正价格，无法回测")
        bars.append(bar)
    return bars


async def load_bars(
    history_service, symbol: str, limit: int, adjustment: str
) -> tuple[Any, list[engine.Bar]]:
    """取历史日线并转成引擎 Bar；网格寻优与单次回测共用同一条取数路径。"""
    try:
        data = await history_service.get_history(symbol, limit, adjustment)
    except AppError:
        raise
    except ValueError as exc:
        # 取数层对「无法识别的标的」只抛 ValueError，直接冒泡会变成 500，
        # 用户看到「服务器内部错误」而不是「这个代码查不到」。
        raise AppError(422, "BACKTEST_SYMBOL_INVALID", str(exc)) from exc
    return data, _bars_of(data)


def metrics_dto(result: engine.Result) -> BacktestMetrics:
    """把引擎结果转成契约；`None` 原样透出，不用 0 冒充「算不出来」。"""
    return BacktestMetrics(
        total_return_pct=engine.fmt_pct(result.total_return_pct),
        annualized_return_pct=(
            None
            if result.annualized_return_pct is None
            else engine.fmt_pct(result.annualized_return_pct * 100)
        ),
        max_drawdown_pct=engine.fmt_pct(result.max_drawdown_pct),
        sharpe=None if result.sharpe is None else engine.fmt_pct(result.sharpe),
        win_rate_pct=(None if result.win_rate_pct is None else engine.fmt_pct(result.win_rate_pct)),
        exposure_pct=engine.fmt_pct(result.exposure_pct),
        trade_count=len(result.trades),
        final_equity=engine.fmt_money(result.final_equity),
    )


async def run_backtest(history_service, request: BacktestRequest) -> BacktestResponse:
    data, bars = await load_bars(
        history_service, request.symbol, request.limit, request.adjustment
    )
    params = engine.Params(
        strategy=request.strategy,
        fast=request.fast,
        slow=request.slow,
        rsi_period=request.rsi_period,
        oversold=request.oversold,
        overbought=request.overbought,
        fee_rate=request.fee_rate,
        slippage_rate=request.slippage_rate,
        initial_cash=request.initial_cash,
    )
    try:
        result = engine.run(bars, params)
    except ValueError as exc:
        raise AppError(422, "BACKTEST_PARAMS_INVALID", str(exc)) from exc

    warnings = [
        f"策略为「{STRATEGY_LABELS[request.strategy]}」，不同策略的收益不可直接相加或平均。",
        f"复权口径为「{ADJUSTMENT_LABELS[request.adjustment]}」，不同口径的回测结果不可直接比较。",
        "只做多、整数股全仓成交，未模拟整手、涨跌停、停牌与分红，实际成交可能显著偏离。",
        "历史日线来自公开行情接口，展示与缓存授权尚未核实，结果仅供本地研究。",
        "回测不构成投资建议，历史表现不代表未来收益。",
    ]
    if request.strategy == "ma_cross":
        min_bars = request.slow + 2
    else:
        min_bars = request.rsi_period + 2
    if result.open_position:
        warnings.append("回测结束时仍有持仓，按最后一根收盘价估值，未强制平仓。")
    if result.bars < min_bars + 20:
        warnings.append("样本长度接近该策略的最小样本下限，统计意义有限。")

    return BacktestResponse(
        strategy=request.strategy,
        symbol=data.symbol,
        market=data.market,
        currency=data.currency,
        adjustment=data.adjustment,
        data_source=data.source,
        bars_used=result.bars,
        from_date=bars[0].date,
        to_date=bars[-1].date,
        params=BacktestParamsEcho(
            strategy=request.strategy,
            fast=params.fast,
            slow=params.slow,
            rsi_period=params.rsi_period if request.strategy == "rsi_reversal" else None,
            oversold=(
                engine.fmt_pct(params.oversold) if request.strategy == "rsi_reversal" else None
            ),
            overbought=(
                engine.fmt_pct(params.overbought) if request.strategy == "rsi_reversal" else None
            ),
            fee_rate=str(params.fee_rate),
            slippage_rate=str(params.slippage_rate),
            initial_cash=engine.fmt_money(params.initial_cash),
        ),
        metrics=metrics_dto(result),
        open_position=result.open_position,
        trades=[
            BacktestTradeDTO(
                entry_date=trade.entry_date,
                exit_date=trade.exit_date,
                entry_price=engine.fmt_money(trade.entry_price),
                exit_price=engine.fmt_money(trade.exit_price),
                return_pct=engine.fmt_pct(trade.return_pct),
                holding_bars=trade.holding_bars,
            )
            for trade in result.trades
        ],
        equity=[
            BacktestEquityPoint(date=point_date, equity=engine.fmt_money(value))
            for point_date, value in result.equity
        ],
        lookahead_guard=LOOKAHEAD_GUARD,
        warnings=warnings,
    )
