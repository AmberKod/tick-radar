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
from cross_market.modules.analytics.domain.formatting import fmt_amount_2, fmt_money, fmt_pct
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
        total_return_pct=fmt_pct(result.total_return_pct),
        annualized_return_pct=(
            None
            if result.annualized_return_pct is None
            else fmt_pct(result.annualized_return_pct * 100)
        ),
        max_drawdown_pct=fmt_pct(result.max_drawdown_pct),
        sharpe=None if result.sharpe is None else fmt_pct(result.sharpe),
        win_rate_pct=(None if result.win_rate_pct is None else fmt_pct(result.win_rate_pct)),
        exposure_pct=fmt_pct(result.exposure_pct),
        trade_count=len(result.trades),
        final_equity=fmt_money(result.final_equity),
    )


def rule_warnings(
    symbol: str,
    params: engine.Params,
    *,
    lot_unaffordable: int = 0,
    blocked_entries: int = 0,
    blocked_exits: int = 0,
) -> list[str]:
    """把成交约束的结果翻译成用户能读懂的说明。

    整手与涨跌停会让「信号触发了但没成交」，如果只回一个 0 笔成交，用户会以为是策略没信号。
    这里按发生原因分开解释；三个计数都是引擎真实累计，不是估计。
    """
    rules = engine.rules_for_symbol(symbol)
    if rules.lot_size == 1 and rules.price_limit_pct is None:
        return [
            "港股每手股数由发行人设定、美股支持碎股，本模型统一按 1 股成交，未模拟每手与碎股限制。"
        ]
    limit_pct = fmt_pct(rules.price_limit_pct * 100)
    messages = [
        f"已按 A 股规则成交：买入按 {rules.lot_size} 股整手，"
        f"涨跌停按前收盘 ±{limit_pct}% 判定（开盘即在涨/跌停价视为买不进/卖不出）。"
    ]
    if lot_unaffordable:
        messages.append(
            f"初始资金 {fmt_amount_2(params.initial_cash)} 有 {lot_unaffordable} 次不足以买入一手"
            f"（{rules.lot_size} 股），这些买入信号未成交；如需覆盖高价股请提高初始资金。"
        )
    if blocked_entries:
        messages.append(
            f"有 {blocked_entries} 次买入信号因开盘即涨停未能成交，已按保守口径处理。"
        )
    if blocked_exits:
        messages.append(f"有 {blocked_exits} 次卖出信号因开盘即跌停未能成交，持仓被顺延。")
    messages.append(
        "ST 股涨跌停为 ±5%，本模型按所属板块比例判定，对 ST 股偏松；停牌与分红未模拟。"
    )
    return messages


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
        result = engine.run(bars, params, rules=engine.rules_for_symbol(request.symbol))
    except ValueError as exc:
        raise AppError(422, "BACKTEST_PARAMS_INVALID", str(exc)) from exc

    warnings = [
        f"策略为「{STRATEGY_LABELS[request.strategy]}」，不同策略的收益不可直接相加或平均。",
        f"复权口径为「{ADJUSTMENT_LABELS[request.adjustment]}」，不同口径的回测结果不可直接比较。",
        "只做多、全仓进出，不做空、不加杠杆、不融资。",
        *rule_warnings(
            request.symbol,
            params,
            lot_unaffordable=result.lot_unaffordable,
            blocked_entries=result.blocked_entries,
            blocked_exits=result.blocked_exits,
        ),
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
                fmt_pct(params.oversold) if request.strategy == "rsi_reversal" else None
            ),
            overbought=(
                fmt_pct(params.overbought) if request.strategy == "rsi_reversal" else None
            ),
            fee_rate=str(params.fee_rate),
            slippage_rate=str(params.slippage_rate),
            initial_cash=fmt_money(params.initial_cash),
        ),
        metrics=metrics_dto(result),
        open_position=result.open_position,
        trades=[
            BacktestTradeDTO(
                entry_date=trade.entry_date,
                exit_date=trade.exit_date,
                entry_price=fmt_money(trade.entry_price),
                exit_price=fmt_money(trade.exit_price),
                return_pct=fmt_pct(trade.return_pct),
                holding_bars=trade.holding_bars,
            )
            for trade in result.trades
        ],
        equity=[
            BacktestEquityPoint(date=point_date, equity=fmt_money(value))
            for point_date, value in result.equity
        ],
        lookahead_guard=LOOKAHEAD_GUARD,
        warnings=warnings,
    )
