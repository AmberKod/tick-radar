"""回测纯函数引擎：只吃已收盘的日线，零 IO、零跨模块依赖。

时序约定（这是回测最容易出错的地方，必须写死）：

1. 第 `t` 根 Bar **收盘后**才能确定信号——快慢均线取的是 `t` 收盘时刻的值；
2. 交易在第 `t+1` 根 Bar 的**开盘价**成交，并计入滑点与手续费；
3. 因此任何一笔成交只使用「成交当时已经发生」的信息，不可能出现未来函数。

口径边界（同样写死，避免被误读成实盘能力）：

- 只做多、全仓进全仓出，不做空、不加杠杆、不融资；
- 按**整数股**成交，不模拟 A 股 100 股整手、涨跌停与停牌；
- 手续费按成交额比例双边收取；滑点买价上浮、卖价下浮；
- **不计分红与公司行为**，价格口径完全由调用方选择的复权方式决定；
- 结束时仍持仓的部分按最后一根收盘价估值，并标记 `open_position`。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext

TRADING_DAYS_PER_YEAR = 252
PCT_Q = Decimal("0.01")
MONEY_Q = Decimal("0.00000001")
SHARE_Q = Decimal("0.000001")


def fmt_pct(value: Decimal) -> str:
    return format(value.quantize(PCT_Q, rounding=ROUND_HALF_UP), "f")


def fmt_money(value: Decimal) -> str:
    return format(value.quantize(MONEY_Q, rounding=ROUND_HALF_UP), "f")


@dataclass(frozen=True, slots=True)
class Bar:
    date: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal


@dataclass(frozen=True, slots=True)
class Params:
    fast: int = 5
    slow: int = 20
    fee_rate: Decimal = Decimal("0.0003")
    slippage_rate: Decimal = Decimal("0.0005")
    initial_cash: Decimal = Decimal("100000")


@dataclass(frozen=True, slots=True)
class Trade:
    entry_date: date
    exit_date: date
    entry_price: Decimal
    exit_price: Decimal
    return_pct: Decimal
    holding_bars: int


@dataclass(frozen=True, slots=True)
class Result:
    bars: int
    final_equity: Decimal
    total_return_pct: Decimal
    annualized_return_pct: Decimal | None
    max_drawdown_pct: Decimal
    sharpe: Decimal | None
    win_rate_pct: Decimal | None
    exposure_pct: Decimal
    open_position: bool
    trades: list[Trade] = field(default_factory=list)
    equity: list[tuple[date, Decimal]] = field(default_factory=list)


def sma(values: list[Decimal], window: int) -> list[Decimal | None]:
    """简单移动平均；不足 window 根时返回 None（不预热、不补值）。"""
    if window < 1:
        raise ValueError("均线窗口必须为正整数")
    out: list[Decimal | None] = []
    running = Decimal(0)
    for index, value in enumerate(values):
        running += value
        if index >= window:
            running -= values[index - window]
        out.append(running / window if index >= window - 1 else None)
    return out


def _annualized(total_return: Decimal, bars: int) -> Decimal | None:
    """按 252 交易日折算年化；净值归零或样本不足时返回 None，不编造数字。"""
    if bars < 2:
        return None
    growth = Decimal(1) + total_return
    if growth <= 0:
        return None
    exponent = Decimal(TRADING_DAYS_PER_YEAR) / Decimal(bars)
    return (growth.ln() * exponent).exp() - 1


def _sharpe(equity: list[Decimal]) -> Decimal | None:
    if len(equity) < 3:
        return None
    returns = [equity[i] / equity[i - 1] - 1 for i in range(1, len(equity)) if equity[i - 1] > 0]
    if len(returns) < 2:
        return None
    mean = sum(returns) / len(returns)
    variance = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
    if variance <= 0:
        return None
    return mean / variance.sqrt() * Decimal(TRADING_DAYS_PER_YEAR).sqrt()


def _max_drawdown(equity: list[Decimal]) -> Decimal:
    peak = None
    worst = Decimal(0)
    for value in equity:
        if peak is None or value > peak:
            peak = value
        if peak and peak > 0:
            drawdown = (peak - value) / peak
            if drawdown > worst:
                worst = drawdown
    return worst * 100


def run_ma_cross(bars: list[Bar], params: Params) -> Result:
    """快慢均线交叉策略：快线在慢线上方持有，跌破则清仓。"""
    if params.fast < 1 or params.slow < 2:
        raise ValueError("均线窗口必须为正整数，且慢线至少 2 根")
    if params.fast >= params.slow:
        raise ValueError("快线窗口必须小于慢线窗口")
    if params.initial_cash <= 0:
        raise ValueError("初始资金必须为正数")
    if params.fee_rate < 0 or params.slippage_rate < 0:
        raise ValueError("费率与滑点不能为负")
    if len(bars) < params.slow + 2:
        raise ValueError(f"样本不足：至少需要 {params.slow + 2} 根日线，当前 {len(bars)} 根")

    with localcontext() as ctx:
        ctx.prec = 28
        closes = [bar.close for bar in bars]
        fast_line = sma(closes, params.fast)
        slow_line = sma(closes, params.slow)

        cash = params.initial_cash
        shares = Decimal(0)
        entry_price: Decimal | None = None
        entry_date: date | None = None
        entry_index = 0
        trades: list[Trade] = []
        equity_points: list[tuple[date, Decimal]] = []
        equity_values: list[Decimal] = []
        days_in_market = 0

        for index, bar in enumerate(bars):
            # 信号只取上一根收盘时刻的均线值，本根开盘执行——这就是防未来函数的全部。
            signal: bool | None = None
            if index > 0:
                prev_fast, prev_slow = fast_line[index - 1], slow_line[index - 1]
                if prev_fast is not None and prev_slow is not None:
                    signal = prev_fast > prev_slow

            if signal is True and shares == 0:
                fill = bar.open * (Decimal(1) + params.slippage_rate)
                if fill > 0:
                    affordable = int(cash / (fill * (Decimal(1) + params.fee_rate)))
                    if affordable > 0:
                        notional = fill * affordable
                        cash -= notional + notional * params.fee_rate
                        shares = Decimal(affordable)
                        entry_price = fill
                        entry_date = bar.date
                        entry_index = index
            elif signal is False and shares > 0 and entry_price is not None and entry_date:
                fill = bar.open * (Decimal(1) - params.slippage_rate)
                proceeds = fill * shares
                cash += proceeds - proceeds * params.fee_rate
                net_entry = entry_price * (Decimal(1) + params.fee_rate)
                net_exit = fill * (Decimal(1) - params.fee_rate)
                trades.append(
                    Trade(
                        entry_date=entry_date,
                        exit_date=bar.date,
                        entry_price=entry_price,
                        exit_price=fill,
                        return_pct=(net_exit / net_entry - 1) * 100,
                        holding_bars=index - entry_index,
                    )
                )
                shares = Decimal(0)
                entry_price = None
                entry_date = None

            marked = cash + shares * bar.close
            equity_points.append((bar.date, marked))
            equity_values.append(marked)
            if shares > 0:
                days_in_market += 1

        final_equity = equity_values[-1]
        total_return = final_equity / params.initial_cash - 1
        wins = sum(1 for trade in trades if trade.return_pct > 0)
        result = Result(
            bars=len(bars),
            final_equity=final_equity,
            total_return_pct=total_return * 100,
            annualized_return_pct=_annualized(total_return, len(bars)),
            max_drawdown_pct=_max_drawdown(equity_values),
            sharpe=_sharpe(equity_values),
            win_rate_pct=(Decimal(wins) / len(trades) * 100) if trades else None,
            exposure_pct=Decimal(days_in_market) / len(bars) * 100,
            open_position=shares > 0,
            trades=trades,
            equity=equity_points,
        )
    return result
