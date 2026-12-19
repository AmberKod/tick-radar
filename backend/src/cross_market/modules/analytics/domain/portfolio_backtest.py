"""组合级回测纯函数引擎：多标的、目标权重、定期再平衡。零 IO、零跨模块依赖。

与单票引擎（`domain/backtest.py`）的关系
--------------------------------------
信号层与成交约束**完全复用**单票引擎：`SIGNAL_BUILDERS[strategy]` 生成
`signals[i]`（第 i 根收盘后的目标持仓），`MarketRules` 决定整手与涨跌停。
本模块只多管一件事——**资金分配**：把组合净值按目标权重切给各标的，
并在再平衡日把偏离的权重拉回目标。

时序约定（与单票引擎保持一致，不得放宽）
--------------------------------------
1. 第 `t` 根收盘确定信号，第 `t+1` 根**开盘**成交，滑点与手续费照收；
2. 再平衡日当天的目标权重用**当日开盘价**折算股数，成交同样落在当日开盘；
3. 任何一笔成交只使用成交当时已经发生的信息，不存在未来函数。

日历对齐（跨市场组合的核心风险）
------------------------------
- 组合净值在**所有标的交易日期的并集**上逐日估值；
- 某一标的当日没有 Bar（该市场休市、停牌或数据缺口）时：**不交易**，
  估值沿用该标的**最后一次可得收盘价**，并计入 `stale_days`；
- **再平衡只在所有标的当日均可交易的日期发生**。本周期没有这样的日期就整段跳过，
  计入 `skipped_rebalances`——不做「只调一半标的」的半仓再平衡，避免悄悄改变目标权重。

口径边界（写死，避免被误读成实盘能力）
--------------------------------------
- 只做多、不加杠杆、不做空；
- 权重以**小数**表达（0.4 = 40%），合计不得超过 1，差额为现金；
- **不做跨币种换算**：所有标的必须同一币种，否则拒绝计算。把不同币种的价格
  直接相加会得到一个没有经济含义的数字，宁可不出结果；
- 不计分红与公司行为，价格口径由调用方选择的复权方式决定；
- 不模拟停牌（缺少停牌数据源），缺 Bar 按上文「不交易 + 陈旧估值」处理；
- 现金收益率为 0，不计货币基金或利息。

贡献恒等式（可审计）
--------------------
`contribution_i = (累计卖出净额_i + 期末市值_i - 累计买入成本_i) / 初始资金`
逐标的贡献之和**恒等于**组合总收益率——因为现金变动恰好等于各标的现金流之和。
这条恒等式在测试里被断言，任何「贡献算错」都会立刻暴露。

逐标的策略（异构组合）
----------------------
`AssetSpec.strategy` 为 `None` 时跟随组合默认策略 `params.strategy`，否则用该标的
自己的信号构建器：A 跑均线、B 跑 RSI 是允许的。三条边界写死：

- **参数仍是全局一套**：`fast/slow` 与 `rsi_period/oversold/overbought` 只有一组，
  异构组合不能给 A 设 5/20、给 B 设 10/60。要比较不同参数请分别建组合。
- **样本长度按各自策略校验**：均线标的要 `slow + 2` 根，RSI 标的要 `rsi_period + 2` 根，
  不能拿均线的门槛去要求 RSI 标的（反之亦然）。
- **预热取交集**：信号驱动模式下必须等**每个**标的按其自身策略预热完成才建仓，
  否则先预热好的标的会独自吃满首期资金，悄悄偏离目标权重。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date
from decimal import ROUND_FLOOR, Decimal, localcontext

from cross_market.modules.analytics.domain.backtest import (
    NO_RULES,
    SHARE_Q,
    SIGNAL_BUILDERS,
    STRATEGY_MA_CROSS,
    Bar,
    MarketRules,
    _annualized,
    _limit_prices,
    _max_drawdown,
)
from cross_market.modules.analytics.domain.backtest import (
    Params as SignalParams,
)

TRADING_DAYS_PER_YEAR = 252

WEIGHT_MODE_SIGNAL = "signal"
WEIGHT_MODE_STATIC = "static"
WEIGHT_MODES = (WEIGHT_MODE_SIGNAL, WEIGHT_MODE_STATIC)

REBALANCE_NONE = "none"
REBALANCE_WEEKLY = "weekly"
REBALANCE_MONTHLY = "monthly"
REBALANCE_QUARTERLY = "quarterly"
REBALANCES = (REBALANCE_NONE, REBALANCE_WEEKLY, REBALANCE_MONTHLY, REBALANCE_QUARTERLY)


@dataclass(frozen=True, slots=True)
class AssetSpec:
    """一个组合成分：标的、目标权重、该标的的完整日线序列与成交约束。"""

    symbol: str
    weight: Decimal
    bars: tuple[Bar, ...]
    rules: MarketRules = NO_RULES
    # 该标的使用的策略；None 表示跟随组合默认策略（`params.strategy`）。
    strategy: str | None = None


@dataclass(frozen=True, slots=True)
class AssetResult:
    symbol: str
    # 该标的**实际生效**的策略（已解析默认值），不是 `None`。
    strategy: str
    weight: Decimal
    bars: int
    trade_count: int
    contribution_pct: Decimal
    final_value: Decimal
    stale_days: int
    max_stale_streak: int
    blocked_entries: int
    blocked_exits: int
    lot_unaffordable: int


@dataclass(frozen=True, slots=True)
class Result:
    nav: list[tuple[date, Decimal]] = field(default_factory=list)
    cash: list[tuple[date, Decimal]] = field(default_factory=list)
    start_date: date | None = None
    end_date: date | None = None
    trading_days: int = 0
    total_return_pct: Decimal = Decimal(0)
    annualized_return_pct: Decimal | None = None
    max_drawdown_pct: Decimal = Decimal(0)
    volatility_pct: Decimal | None = None
    sharpe: Decimal | None = None
    turnover_pct: Decimal | None = None
    cash_weight_avg_pct: Decimal = Decimal(0)
    final_equity: Decimal = Decimal(0)
    rebalance_count: int = 0
    skipped_rebalances: int = 0
    assets: list[AssetResult] = field(default_factory=list)


def _floor_lot(quantity: Decimal, lot: int) -> Decimal:
    """按整手向下取整；不足一手返回 0。港股/美股 `lot_size=1` 时只做小数位截断。"""
    if quantity <= 0:
        return Decimal(0)
    if lot <= 1:
        return quantity.quantize(SHARE_Q, ROUND_FLOOR)
    return (quantity // lot) * lot


def _period_key(day: date, rebalance: str) -> tuple[int, int]:
    if rebalance == REBALANCE_WEEKLY:
        iso = day.isocalendar()
        return (iso.year, iso.week)
    if rebalance == REBALANCE_MONTHLY:
        return (day.year, day.month)
    return (day.year, (day.month - 1) // 3 + 1)


def _rebalance_dates(tradable: list[date], initial: date, rebalance: str) -> list[date]:
    """首日建仓 + 每个周期内第一个「全部标的可交易」的日期。"""
    if rebalance == REBALANCE_NONE:
        return [initial]
    dates = [initial]
    current = _period_key(initial, rebalance)
    for day in tradable:
        if day <= initial:
            continue
        key = _period_key(day, rebalance)
        if key != current:
            dates.append(day)
            current = key
    return dates


def _strategy_of(asset: AssetSpec, params: SignalParams) -> str:
    """该标的实际生效的策略：显式指定优先，否则跟随组合默认。"""
    return asset.strategy or params.strategy


def _warmup_bars(strategy: str, params: SignalParams) -> int:
    """该策略需要多少根日线才能产出第一个非空信号（与单票引擎口径一致）。"""
    if strategy == STRATEGY_MA_CROSS:
        return params.slow + 2
    return params.rsi_period + 2


def _check_params(strategy: str, params: SignalParams) -> None:
    """只校验**实际用到**的策略参数。

    异构组合里没用到的策略，其参数是死配置，不该拿它挡住整个请求。
    """
    if strategy not in SIGNAL_BUILDERS:
        raise ValueError(f"不支持的回测策略：{strategy}")
    if strategy == STRATEGY_MA_CROSS:
        if params.fast < 1 or params.slow < 2:
            raise ValueError("均线窗口必须为正整数，且慢线至少 2 根")
        if params.fast >= params.slow:
            raise ValueError("快线窗口必须小于慢线窗口")
        return
    if params.rsi_period < 2:
        raise ValueError("RSI 周期至少 2 根")
    if not (Decimal(0) < params.oversold < params.overbought < Decimal(100)):
        raise ValueError("RSI 阈值必须满足 0 < 超卖 < 超买 < 100")


def _validate(assets: tuple[AssetSpec, ...], params: SignalParams) -> None:
    if not assets:
        raise ValueError("组合回测至少需要一个标的")
    if params.strategy not in SIGNAL_BUILDERS:
        raise ValueError(f"不支持的回测策略：{params.strategy}")
    if params.initial_cash <= 0:
        raise ValueError("初始资金必须为正数")
    if params.fee_rate < 0 or params.slippage_rate < 0:
        raise ValueError("费率与滑点不能为负")

    for strategy in sorted({_strategy_of(asset, params) for asset in assets}):
        _check_params(strategy, params)

    seen: set[str] = set()
    total = Decimal(0)
    for asset in assets:
        if not asset.bars:
            raise ValueError(f"{asset.symbol} 没有可用的历史日线")
        if asset.symbol in seen:
            raise ValueError(f"标的 {asset.symbol} 在组合中重复出现")
        seen.add(asset.symbol)
        if not (Decimal(0) < asset.weight <= Decimal(1)):
            raise ValueError(f"{asset.symbol} 的目标权重必须大于 0 且不超过 1")
        if asset.rules.lot_size < 1:
            raise ValueError(f"{asset.symbol} 的整手股数必须为正整数")
        dates = [bar.date for bar in asset.bars]
        if any(dates[index] >= dates[index + 1] for index in range(len(dates) - 1)):
            raise ValueError(f"{asset.symbol} 的日线日期必须严格升序且不重复")
        total += asset.weight

    if total > Decimal(1):
        raise ValueError(f"目标权重合计 {total} 超过 100%，差额必须留作现金")

    for asset in assets:
        need = _warmup_bars(_strategy_of(asset, params), params)
        if len(asset.bars) < need:
            raise ValueError(
                f"{asset.symbol} 样本不足：至少需要 {need} 根日线，当前 {len(asset.bars)} 根"
            )


def _stats(equity: list[Decimal]) -> tuple[Decimal | None, Decimal | None]:
    """年化波动率与夏普（无风险利率取 0，按 252 交易日折算）。

    样本不足或方差为 0 时返回 None——不用 0 冒充「没有波动」。
    """
    if len(equity) < 3:
        return None, None
    returns = [
        equity[index] / equity[index - 1] - 1
        for index in range(1, len(equity))
        if equity[index - 1] > 0
    ]
    if len(returns) < 2:
        return None, None
    mean = sum(returns) / len(returns)
    variance = sum((value - mean) ** 2 for value in returns) / (len(returns) - 1)
    if variance <= 0:
        return None, None
    deviation = variance.sqrt()
    annual = Decimal(TRADING_DAYS_PER_YEAR).sqrt()
    return deviation * annual * 100, mean / deviation * annual


def run(
    assets: tuple[AssetSpec, ...],
    params: SignalParams,
    *,
    weight_mode: str = WEIGHT_MODE_SIGNAL,
    rebalance: str = REBALANCE_MONTHLY,
    start: date | None = None,
) -> Result:
    """跑组合回测。

    `weight_mode="signal"`：信号为真的标的按其目标权重持有，信号为假的标的权重归零
    （资金回到现金）；`weight_mode="static"`：始终按目标权重持有，不看信号。
    `rebalance="none"` 只建仓一次，之后权重随价格漂移。
    每个标的可以带自己的 `strategy`（异构组合），未指定则跟随 `params.strategy`。

    `start` 用于样本外验证：**指标仍按全段预热**（信号不会因为切点而重新变冷），
    但资金从 `start` 之后第一个「各标的均可交易」的日期重新起算，不继承切点前的盈亏。
    与单票引擎的 `trade_start_index` 是同一套语义。
    """
    if weight_mode not in WEIGHT_MODES:
        raise ValueError(f"不支持的权重模式：{weight_mode}")
    if rebalance not in REBALANCES:
        raise ValueError(f"不支持的再平衡频率：{rebalance}")
    _validate(assets, params)

    with localcontext() as ctx:
        ctx.prec = 28
        count = len(assets)
        strategies = [_strategy_of(asset, params) for asset in assets]
        signals = [
            SIGNAL_BUILDERS[strategies[slot]](list(asset.bars), params)
            for slot, asset in enumerate(assets)
        ]
        index_of = [{bar.date: index for index, bar in enumerate(asset.bars)} for asset in assets]
        union = sorted({bar.date for asset in assets for bar in asset.bars})
        first_common = max(asset.bars[0].date for asset in assets)
        tradable = [
            day
            for day in union
            if day >= first_common and all(day in mapping for mapping in index_of)
        ]
        if not tradable:
            raise ValueError("各标的之间没有共同可交易日，无法构建组合回测")

        if start is not None:
            window = [day for day in tradable if day >= start]
            if len(window) < 2:
                raise ValueError("样本外区间的共同可交易日不足 2 个，无法评估")
            # 只交易不预热：指标用全段数据算，所以不需要再等预热交集。
            tradable = window
            initial = tradable[0]
        else:
            initial = tradable[0]
        if weight_mode == WEIGHT_MODE_SIGNAL and start is None:
            # 信号驱动的组合必须等**所有**标的指标预热完成才建仓：否则首期全员无信号，
            # 组合会以全现金空转一段，看起来像「策略不交易」，实际是预热没算进去。
            # 注意 `position - 1` 必须显式判非负，否则会取到序列末尾的信号（未来函数）。
            warm = [
                day
                for day in tradable
                if all(
                    index_of[slot][day] > 0
                    and signals[slot][index_of[slot][day] - 1] is not None
                    for slot in range(count)
                )
            ]
            if not warm:
                raise ValueError(
                    "指标预热后没有各标的均可建仓的共同交易日，请加长样本或缩短指标窗口"
                )
            initial = warm[0]
        rebalance_dates = _rebalance_dates(tradable, initial, rebalance)
        rebalance_set = set(rebalance_dates)

        present_periods = {
            _period_key(day, rebalance) for day in union if day >= initial
        } - {_period_key(initial, rebalance)}
        covered_periods = {_period_key(day, rebalance) for day in rebalance_dates}
        skipped = len(present_periods - covered_periods) if rebalance != REBALANCE_NONE else 0

        cash = params.initial_cash
        shares = [Decimal(0)] * count
        invested = [Decimal(0)] * count
        proceeds = [Decimal(0)] * count
        trade_count = [0] * count
        blocked_entries = [0] * count
        blocked_exits = [0] * count
        lot_unaffordable = [0] * count
        stale_days = [0] * count
        stale_streak = [0] * count
        max_streak = [0] * count
        last_close: list[Decimal | None] = [None] * count

        nav_points: list[tuple[date, Decimal]] = []
        cash_points: list[tuple[date, Decimal]] = []
        nav_values: list[Decimal] = []
        cash_ratios: list[Decimal] = []
        traded_notional = Decimal(0)
        rebalance_count = 0

        for day in union:
            if day < initial:
                continue

            if day in rebalance_set:
                # 开盘再平衡按当日开盘价估值并下单，严禁提前读取当日收盘价（防未来函数）。
                marked = cash + sum(
                    (
                        shares[slot] * assets[slot].bars[index_of[slot][day]].open
                        for slot in range(count)
                    ),
                    Decimal(0),
                )
                targets: list[Decimal] = []
                for slot, asset in enumerate(assets):
                    position = index_of[slot][day]
                    # 与单票引擎同一时序：目标状态取上一根收盘的信号。
                    signal = signals[slot][position - 1] if position > 0 else None
                    active = weight_mode == WEIGHT_MODE_STATIC or signal is True
                    target_value = marked * asset.weight if active else Decimal(0)
                    open_price = asset.bars[position].open
                    targets.append(_floor_lot(target_value / open_price, asset.rules.lot_size))

                # 先卖后买：卖出回笼的现金当天可用于买入，符合真实下单顺序。
                for slot, asset in enumerate(assets):
                    if shares[slot] <= targets[slot]:
                        continue
                    position = index_of[slot][day]
                    bar = asset.bars[position]
                    limit_up, limit_down = _limit_prices(
                        asset.bars[position - 1].close if position > 0 else Decimal(0),
                        asset.rules.price_limit_pct,
                    )
                    if limit_down is not None and bar.open <= limit_down:
                        blocked_exits[slot] += 1
                        continue
                    quantity = _floor_lot(shares[slot] - targets[slot], asset.rules.lot_size)
                    # A 股零股必须一次性卖出，否则会留下永远卖不掉的碎股。
                    if asset.rules.lot_size > 1 and shares[slot] - quantity < asset.rules.lot_size:
                        quantity = shares[slot]
                    if quantity <= 0:
                        continue
                    fill = bar.open * (Decimal(1) - params.slippage_rate)
                    gross = fill * quantity
                    net = gross - gross * params.fee_rate
                    cash += net
                    proceeds[slot] += net
                    shares[slot] -= quantity
                    trade_count[slot] += 1
                    traded_notional += gross

                for slot, asset in enumerate(assets):
                    if targets[slot] <= shares[slot]:
                        continue
                    position = index_of[slot][day]
                    bar = asset.bars[position]
                    limit_up, limit_down = _limit_prices(
                        asset.bars[position - 1].close if position > 0 else Decimal(0),
                        asset.rules.price_limit_pct,
                    )
                    if limit_up is not None and bar.open >= limit_up:
                        blocked_entries[slot] += 1
                        continue
                    quantity = _floor_lot(targets[slot] - shares[slot], asset.rules.lot_size)
                    if quantity <= 0:
                        lot_unaffordable[slot] += 1
                        continue
                    fill = bar.open * (Decimal(1) + params.slippage_rate)
                    unit = fill * (Decimal(1) + params.fee_rate)
                    affordable = (
                        _floor_lot(cash / unit, asset.rules.lot_size) if cash > 0 else Decimal(0)
                    )
                    if quantity > affordable:
                        quantity = affordable
                    if quantity <= 0:
                        lot_unaffordable[slot] += 1
                        continue
                    gross = fill * quantity
                    cost = gross + gross * params.fee_rate
                    cash -= cost
                    invested[slot] += cost
                    shares[slot] += quantity
                    trade_count[slot] += 1
                    traded_notional += gross

                rebalance_count += 1

            # 收盘后再更新当日收盘价与陈旧计数，用于当日收盘净值（NAV）核算。
            for slot, asset in enumerate(assets):
                position = index_of[slot].get(day)
                if position is not None:
                    last_close[slot] = asset.bars[position].close
                    stale_streak[slot] = 0
                elif last_close[slot] is not None:
                    stale_days[slot] += 1
                    stale_streak[slot] += 1
                    max_streak[slot] = max(max_streak[slot], stale_streak[slot])

            marked = cash + sum(
                (shares[slot] * last_close[slot] for slot in range(count)),
                Decimal(0),
            )
            nav_points.append((day, marked))
            cash_points.append((day, cash))
            nav_values.append(marked)
            if marked > 0:
                cash_ratios.append(cash / marked)

        final_equity = nav_values[-1]
        total_return = final_equity / params.initial_cash - 1
        volatility, sharpe = _stats(nav_values)
        mean_nav = sum(nav_values) / len(nav_values)

        asset_results = [
            AssetResult(
                symbol=asset.symbol,
                strategy=strategies[slot],
                weight=asset.weight,
                bars=len(asset.bars),
                trade_count=trade_count[slot],
                contribution_pct=(
                    proceeds[slot]
                    + shares[slot] * (last_close[slot] or Decimal(0))
                    - invested[slot]
                )
                / params.initial_cash
                * 100,
                final_value=shares[slot] * (last_close[slot] or Decimal(0)),
                stale_days=stale_days[slot],
                max_stale_streak=max_streak[slot],
                blocked_entries=blocked_entries[slot],
                blocked_exits=blocked_exits[slot],
                lot_unaffordable=lot_unaffordable[slot],
            )
            for slot, asset in enumerate(assets)
        ]

        return Result(
            nav=nav_points,
            cash=cash_points,
            start_date=initial,
            end_date=nav_points[-1][0],
            trading_days=len(nav_points),
            total_return_pct=total_return * 100,
            annualized_return_pct=_annualized(total_return, len(nav_values)),
            max_drawdown_pct=_max_drawdown(nav_values),
            volatility_pct=volatility,
            sharpe=sharpe,
            turnover_pct=(
                traded_notional / mean_nav * 100 if mean_nav > 0 else None
            ),
            cash_weight_avg_pct=(
                sum(cash_ratios) / len(cash_ratios) * 100 if cash_ratios else Decimal(0)
            ),
            final_equity=final_equity,
            rebalance_count=rebalance_count,
            skipped_rebalances=skipped,
            assets=asset_results,
        )


def benchmark_buy_and_hold(
    assets: tuple[AssetSpec, ...], params: SignalParams, start: date | None = None
) -> Decimal:
    """等权买入持有基准：首日等权建仓、此后不再平衡、不计任何成本。

    复用同一个引擎而不是另写一条估值路径，保证基准与组合在**同一批 Bar、
    同一个起始日、同一套估值口径**下比较，否则超额收益没有意义。
    `start` 与组合回测同义：样本外段的基准也从切点重新起算。
    """
    count = Decimal(len(assets))
    # 用 replace 只改权重，保留各标的自己的策略：基准虽然不看信号，但配置要与组合一致，
    # 否则「同一批 Bar、同一套口径」这句话就不成立了。
    equal = tuple(replace(asset, weight=Decimal(1) / count) for asset in assets)
    free = replace(params, fee_rate=Decimal(0), slippage_rate=Decimal(0))
    result = run(
        equal,
        free,
        weight_mode=WEIGHT_MODE_STATIC,
        rebalance=REBALANCE_NONE,
        start=start,
    )
    return result.total_return_pct
