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

样本外切分（`trade_start_index`）：

- 指标预热必须吃切点**之前**的 Bar，否则样本外前几十根没有均线/RSI，等于白送一段空仓；
- 但资金必须从切点**重新起算**，不能带着样本内已经赚到的仓位进入样本外；
- 因此 `trade_start_index` 只影响「从哪一根开始允许成交与记录净值」，信号仍然按全段计算。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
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
    strategy: str = "ma_cross"
    fast: int = 5
    slow: int = 20
    # RSI 反转用；跑均线策略时忽略这三项。
    rsi_period: int = 14
    oversold: Decimal = Decimal("30")
    overbought: Decimal = Decimal("70")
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


def rsi(values: list[Decimal], period: int) -> list[Decimal | None]:
    """Wilder RSI；不足 period+1 根时返回 None。

    全程用 Decimal 手算，不复用浮点指标库：回测与实盘的数值口径必须一致。
    均价完全不动（涨跌都为 0）时返回 50（中性），否则会凭空制造超买超卖信号。
    """
    if period < 2:
        raise ValueError("RSI 周期至少 2 根")
    out: list[Decimal | None] = [None] * len(values)
    if len(values) <= period:
        return out
    hundred = Decimal(100)
    period_dec = Decimal(period)
    gains = Decimal(0)
    losses = Decimal(0)
    for index in range(1, period + 1):
        delta = values[index] - values[index - 1]
        if delta > 0:
            gains += delta
        else:
            losses -= delta
    avg_gain = gains / period_dec
    avg_loss = losses / period_dec
    out[period] = _rsi_value(avg_gain, avg_loss, hundred)
    for index in range(period + 1, len(values)):
        delta = values[index] - values[index - 1]
        gain = delta if delta > 0 else Decimal(0)
        loss = -delta if delta < 0 else Decimal(0)
        avg_gain = (avg_gain * (period_dec - 1) + gain) / period_dec
        avg_loss = (avg_loss * (period_dec - 1) + loss) / period_dec
        out[index] = _rsi_value(avg_gain, avg_loss, hundred)
    return out


def _rsi_value(avg_gain: Decimal, avg_loss: Decimal, hundred: Decimal) -> Decimal:
    if avg_loss == 0:
        return Decimal(50) if avg_gain == 0 else hundred
    strength = avg_gain / avg_loss
    return hundred - hundred / (Decimal(1) + strength)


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


STRATEGY_MA_CROSS = "ma_cross"
STRATEGY_RSI_REVERSAL = "rsi_reversal"
STRATEGIES = (STRATEGY_MA_CROSS, STRATEGY_RSI_REVERSAL)


def _validate_common(params: Params) -> None:
    if params.initial_cash <= 0:
        raise ValueError("初始资金必须为正数")
    if params.fee_rate < 0 or params.slippage_rate < 0:
        raise ValueError("费率与滑点不能为负")


def _validate_ma_cross(bars: list[Bar], params: Params) -> None:
    if params.fast < 1 or params.slow < 2:
        raise ValueError("均线窗口必须为正整数，且慢线至少 2 根")
    if params.fast >= params.slow:
        raise ValueError("快线窗口必须小于慢线窗口")
    if len(bars) < params.slow + 2:
        raise ValueError(f"样本不足：至少需要 {params.slow + 2} 根日线，当前 {len(bars)} 根")


def _validate_rsi(bars: list[Bar], params: Params) -> None:
    if params.rsi_period < 2:
        raise ValueError("RSI 周期至少 2 根")
    if not (Decimal(0) < params.oversold < params.overbought < Decimal(100)):
        raise ValueError("RSI 阈值必须满足 0 < 超卖 < 超买 < 100")
    if len(bars) < params.rsi_period + 2:
        raise ValueError(f"样本不足：至少需要 {params.rsi_period + 2} 根日线，当前 {len(bars)} 根")


def _ma_cross_signals(bars: list[Bar], params: Params) -> list[bool | None]:
    """`signals[i]` = 第 i 根收盘后的目标持仓状态；执行层用 `signals[i-1]` 在第 i 根开盘成交。"""
    closes = [bar.close for bar in bars]
    fast_line = sma(closes, params.fast)
    slow_line = sma(closes, params.slow)
    signals: list[bool | None] = [None] * len(bars)
    for index in range(len(bars)):
        fast_value, slow_value = fast_line[index], slow_line[index]
        if fast_value is not None and slow_value is not None:
            signals[index] = fast_value > slow_value
    return signals


def _rsi_signals(bars: list[Bar], params: Params) -> list[bool | None]:
    """RSI 跌破超卖后持有、升破超买后空仓；中间区间维持原状态。

    状态机而不是「逐根判断」，否则 RSI 在 30–70 之间反复穿越会让持仓状态来回抖动。
    预热期（RSI 无值）一律 None，表示「还没有观点」，不产生任何成交。
    """
    closes = [bar.close for bar in bars]
    line = rsi(closes, params.rsi_period)
    signals: list[bool | None] = [None] * len(bars)
    holding = False
    started = False
    for index, value in enumerate(line):
        if value is None:
            continue
        if not started:
            # 第一根有 RSI 的 Bar 只建立状态，不当成信号日，避免凭空开仓。
            started = True
            signals[index] = None
            continue
        if value <= params.oversold:
            holding = True
        elif value >= params.overbought:
            holding = False
        signals[index] = holding
    return signals


SIGNAL_BUILDERS = {
    STRATEGY_MA_CROSS: _ma_cross_signals,
    STRATEGY_RSI_REVERSAL: _rsi_signals,
}


def _execute(
    bars: list[Bar], params: Params, signals: list[bool | None], trade_start_index: int = 0
) -> Result:
    """统一的成交执行：按上一根收盘的信号在本根开盘成交，计入滑点与手续费。

    `trade_start_index > 0` 时，切点之前只当作指标预热：不成交、不记净值，
    资金在切点当天按 `initial_cash` 重新起算（样本外回测不继承样本内盈亏）。
    """
    with localcontext() as ctx:
        ctx.prec = 28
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
            if index < trade_start_index:
                continue
            # 信号只取上一根收盘时刻的值，本根开盘执行——这就是防未来函数的全部。
            # 切点首日的信号来自切点前一根收盘，属于当时已知的历史信息，不构成未来函数。
            signal = signals[index - 1] if index > 0 else None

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
        return Result(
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


def run(bars: list[Bar], params: Params, trade_start_index: int = 0) -> Result:
    """按 `params.strategy` 跑回测；未知策略直接拒绝，不做静默兜底。

    `trade_start_index` 用于样本外验证：指标按全段预热，资金从切点重新起算。
    """
    if params.strategy not in SIGNAL_BUILDERS:
        raise ValueError(f"不支持的回测策略：{params.strategy}")
    if not bars:
        raise ValueError("样本不足：没有可用的历史日线")
    if trade_start_index < 0:
        raise ValueError("样本外起点不能为负")
    if trade_start_index >= len(bars):
        raise ValueError("样本外起点超出样本范围")
    _validate_common(params)
    if params.strategy == STRATEGY_MA_CROSS:
        _validate_ma_cross(bars, params)
    else:
        _validate_rsi(bars, params)
    if len(bars) - trade_start_index < 2:
        raise ValueError("样本外可交易日不足 2 根，无法评估")
    return _execute(
        bars, params, SIGNAL_BUILDERS[params.strategy](bars, params), trade_start_index
    )


def run_ma_cross(bars: list[Bar], params: Params, trade_start_index: int = 0) -> Result:
    """快慢均线交叉策略：快线在慢线上方持有，跌破则清仓。"""
    return run(bars, replace(params, strategy=STRATEGY_MA_CROSS), trade_start_index)
