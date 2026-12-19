"""回测纯函数引擎：只吃已收盘的日线，零 IO、零跨模块依赖。

时序约定（这是回测最容易出错的地方，必须写死）：

1. 第 `t` 根 Bar **收盘后**才能确定信号——快慢均线取的是 `t` 收盘时刻的值；
2. 交易在第 `t+1` 根 Bar 的**开盘价**成交，并计入滑点与手续费；
3. 因此任何一笔成交只使用「成交当时已经发生」的信息，不可能出现未来函数。

口径边界（同样写死，避免被误读成实盘能力）：

- 只做多、全仓进全仓出，不做空、不加杠杆、不融资；
- A 股按 **100 股整手**买入（不足一手买不进）、并按**前收盘 ±涨跌停**判定能否成交；
- 涨跌停用**开盘价**判定：开盘即在涨停价 → 视为买不进，开盘即在跌停价 → 视为卖不出。
  这是保守近似——真实盘口可能炸板后仍能成交，本模型宁可低估收益也不高估；
- 港股每手股数由发行人设定、美股无涨跌停，两者都按 1 股、无涨跌停处理，不猜；
- 手续费按成交额比例双边收取；滑点买价上浮、卖价下浮；
- **不计分红与公司行为**，价格口径完全由调用方选择的复权方式决定；
- **不模拟停牌**（缺少停牌数据源），停牌期间的 Bar 会被当成正常可交易日；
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
SHARE_Q = Decimal("0.000001")
PRICE_Q = Decimal("0.01")
# A 股买入必须整手；沪深京三市统一 100 股一手。
CN_LOT_SIZE = 100


@dataclass(frozen=True, slots=True)
class Bar:
    date: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal


@dataclass(frozen=True, slots=True)
class MarketRules:
    """成交约束。默认值表示「不加任何 A 股特有约束」，即港股/美股/加密的行为。"""

    lot_size: int = 1
    price_limit_pct: Decimal | None = None


NO_RULES = MarketRules()


def rules_for_symbol(symbol: str) -> MarketRules:
    """按代码前缀给出成交约束；只覆盖有公开硬规则的 A 股，其余市场不猜。

    涨跌停比例：沪深主板 ±10%，创业板(300/301)与科创板(688/689) ±20%，北交所 ±30%。
    **ST 股 ±5% 需要证券名称信息，本函数拿不到**，因此按所在板块比例处理——这会让
    ST 股的涨跌停判定偏松（允许在真实涨停价之上成交），属已知边界。
    港股每手股数由发行人设定，本系统未接入该字段，按 1 股处理。
    """
    parts = symbol.split(":")
    if len(parts) != 2 or parts[0] != "CN":
        return NO_RULES
    ticker = parts[1]
    if ticker.startswith(("300", "301", "688", "689")):
        return MarketRules(lot_size=CN_LOT_SIZE, price_limit_pct=Decimal("0.20"))
    if ticker.startswith(("4", "8", "920")):
        return MarketRules(lot_size=CN_LOT_SIZE, price_limit_pct=Decimal("0.30"))
    return MarketRules(lot_size=CN_LOT_SIZE, price_limit_pct=Decimal("0.10"))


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
    # 成交约束的可观测证据：调用方据此告诉用户「为什么没成交」，而不是只给一个 0 笔。
    lot_size: int = 1
    blocked_entries: int = 0
    blocked_exits: int = 0
    lot_unaffordable: int = 0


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


def _limit_prices(
    prev_close: Decimal, pct: Decimal | None
) -> tuple[Decimal | None, Decimal | None]:
    """涨跌停价按前收盘价四舍五入到分；无涨跌停规则时返回 (None, None)。"""
    if pct is None or prev_close <= 0:
        return None, None
    up = (prev_close * (Decimal(1) + pct)).quantize(PRICE_Q, ROUND_HALF_UP)
    down = (prev_close * (Decimal(1) - pct)).quantize(PRICE_Q, ROUND_HALF_UP)
    return up, down


def _execute(
    bars: list[Bar],
    params: Params,
    signals: list[bool | None],
    trade_start_index: int = 0,
    rules: MarketRules = NO_RULES,
) -> Result:
    """统一的成交执行：按上一根收盘的信号在本根开盘成交，计入滑点与手续费。

    `trade_start_index > 0` 时，切点之前只当作指标预热：不成交、不记净值，
    资金在切点当天按 `initial_cash` 重新起算（样本外回测不继承样本内盈亏）。

    `rules` 决定成交约束（A 股整手与涨跌停）；默认不加约束，因此纯引擎单测的
    既有行为不变，只有应用层显式传入 `rules_for_symbol(...)` 才启用。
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
        blocked_entries = 0
        blocked_exits = 0
        lot_unaffordable = 0

        for index, bar in enumerate(bars):
            if index < trade_start_index:
                continue
            # 信号只取上一根收盘时刻的值，本根开盘执行——这就是防未来函数的全部。
            # 切点首日的信号来自切点前一根收盘，属于当时已知的历史信息，不构成未来函数。
            signal = signals[index - 1] if index > 0 else None
            limit_up, limit_down = _limit_prices(
                bars[index - 1].close if index > 0 else Decimal(0), rules.price_limit_pct
            )

            if signal is True and shares == 0:
                if limit_up is not None and bar.open >= limit_up:
                    # 开盘即封涨停：这一天买不进，保留空仓等下一根信号再试。
                    blocked_entries += 1
                else:
                    fill = bar.open * (Decimal(1) + params.slippage_rate)
                    if fill > 0:
                        affordable = int(cash / (fill * (Decimal(1) + params.fee_rate)))
                        if rules.lot_size > 1:
                            affordable = (affordable // rules.lot_size) * rules.lot_size
                        if affordable > 0:
                            notional = fill * affordable
                            cash -= notional + notional * params.fee_rate
                            shares = Decimal(affordable)
                            entry_price = fill
                            entry_date = bar.date
                            entry_index = index
                        else:
                            # 资金买不起一手：这不是「信号没触发」，必须能单独解释。
                            lot_unaffordable += 1
            elif signal is False and shares > 0 and entry_price is not None and entry_date:
                if limit_down is not None and bar.open <= limit_down:
                    # 开盘即封跌停：这一天卖不出，继续持有。
                    blocked_exits += 1
                else:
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
        # 样本外切分（trade_start_index > 0）时，年化与仓位暴露必须按实际交易段根数计算。
        active_bars = len(equity_values)
        return Result(
            bars=active_bars,
            final_equity=final_equity,
            total_return_pct=total_return * 100,
            annualized_return_pct=_annualized(total_return, active_bars),
            max_drawdown_pct=_max_drawdown(equity_values),
            sharpe=_sharpe(equity_values),
            win_rate_pct=(Decimal(wins) / len(trades) * 100) if trades else None,
            exposure_pct=Decimal(days_in_market) / active_bars * 100,
            open_position=shares > 0,
            trades=trades,
            equity=equity_points,
            lot_size=rules.lot_size,
            blocked_entries=blocked_entries,
            blocked_exits=blocked_exits,
            lot_unaffordable=lot_unaffordable,
        )


def run(
    bars: list[Bar],
    params: Params,
    trade_start_index: int = 0,
    rules: MarketRules = NO_RULES,
) -> Result:
    """按 `params.strategy` 跑回测；未知策略直接拒绝，不做静默兜底。

    `trade_start_index` 用于样本外验证：指标按全段预热，资金从切点重新起算。
    `rules` 是成交约束，应用层应按标的传入 `rules_for_symbol(symbol)`。
    """
    if params.strategy not in SIGNAL_BUILDERS:
        raise ValueError(f"不支持的回测策略：{params.strategy}")
    if not bars:
        raise ValueError("样本不足：没有可用的历史日线")
    if trade_start_index < 0:
        raise ValueError("样本外起点不能为负")
    if trade_start_index >= len(bars):
        raise ValueError("样本外起点超出样本范围")
    if rules.lot_size < 1:
        raise ValueError("整手股数必须为正整数")
    _validate_common(params)
    if params.strategy == STRATEGY_MA_CROSS:
        _validate_ma_cross(bars, params)
    else:
        _validate_rsi(bars, params)
    if len(bars) - trade_start_index < 2:
        raise ValueError("样本外可交易日不足 2 根，无法评估")
    return _execute(
        bars,
        params,
        SIGNAL_BUILDERS[params.strategy](bars, params),
        trade_start_index,
        rules,
    )


def run_ma_cross(
    bars: list[Bar],
    params: Params,
    trade_start_index: int = 0,
    rules: MarketRules = NO_RULES,
) -> Result:
    """快慢均线交叉策略：快线在慢线上方持有，跌破则清仓。"""
    return run(bars, replace(params, strategy=STRATEGY_MA_CROSS), trade_start_index, rules)
