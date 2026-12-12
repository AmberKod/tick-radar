"""组合级回测编排：逐标的取数 → 币种一致性校验 → 纯函数引擎 → 组装契约。

三条硬约束写在这里，不交给引擎兜底：

1. **逐标的顺序取数**：历史服务用单把锁保护上游请求，并发会直接触发 HISTORY_BUSY；
   顺序取数虽然慢一点，但失败时能准确指出是哪个标的取不到。
2. **币种必须一致**：不同币种的价格直接相加没有经济含义，本批不做历史汇率换算，
   混币种组合直接 422，而不是给一个看起来像收益率的错误数字。
3. **取数失败整单失败**：不静默跳过某个标的——少算一个标的的「组合收益」比报错更有害。
"""

from __future__ import annotations

from decimal import Decimal

from cross_market.modules.analytics.application.backtest import (
    ADJUSTMENT_LABELS,
    LOOKAHEAD_GUARD,
    STRATEGY_LABELS,
    load_bars,
    rule_warnings,
)
from cross_market.modules.analytics.application.backtest_schemas import BacktestParamsEcho
from cross_market.modules.analytics.application.portfolio_backtest_schemas import (
    PortfolioAssetDTO,
    PortfolioBacktestRequest,
    PortfolioBacktestResponse,
    PortfolioBenchmark,
    PortfolioEquityPoint,
    PortfolioMetrics,
)
from cross_market.modules.analytics.domain import backtest as single
from cross_market.modules.analytics.domain import portfolio_backtest as engine
from cross_market.modules.analytics.domain.formatting import fmt_money, fmt_pct
from cross_market.shared.exceptions import AppError

WEIGHT_MODE_LABELS = {"signal": "信号驱动", "static": "固定权重"}
REBALANCE_LABELS = {
    "none": "仅建仓一次",
    "weekly": "每周",
    "monthly": "每月",
    "quarterly": "每季度",
}
BENCHMARK_LABEL = "等权买入持有（不再平衡、不计成本）"


async def run_portfolio_backtest(
    history_service, request: PortfolioBacktestRequest
) -> PortfolioBacktestResponse:
    loaded = []
    for leg in request.symbols:
        data, bars = await load_bars(history_service, leg.symbol, request.limit, request.adjustment)
        loaded.append((leg, data, bars))

    currencies = {data.currency for _, data, _ in loaded}
    if len(currencies) > 1:
        detail = "、".join(f"{data.symbol}={data.currency}" for _, data, _ in loaded)
        raise AppError(
            422,
            "PORTFOLIO_CURRENCY_MISMATCH",
            f"组合内标的币种不一致（{detail}），跨币种回测需历史汇率序列，本批不做",
        )

    params = single.Params(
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
    assets = tuple(
        engine.AssetSpec(
            symbol=data.symbol,
            weight=leg.weight,
            bars=tuple(bars),
            rules=single.rules_for_symbol(data.symbol),
            # 显式指定优先，None 表示跟随请求级默认策略（由引擎解析）。
            strategy=leg.strategy,
        )
        for leg, data, bars in loaded
    )
    try:
        result = engine.run(
            assets, params, weight_mode=request.weight_mode, rebalance=request.rebalance
        )
    except ValueError as exc:
        raise AppError(422, "PORTFOLIO_BACKTEST_INVALID", str(exc)) from exc

    benchmark = engine.benchmark_buy_and_hold(assets, params)
    by_symbol = {data.symbol: data for _, data, _ in loaded}

    # 逐标的策略：mixed 时不能说「策略为 X」，否则会把异构组合说成单策略组合。
    effective = {asset.symbol: asset.strategy for asset in result.assets}
    used = sorted(set(effective.values()))
    if len(used) == 1:
        strategy_line = f"策略为「{STRATEGY_LABELS[used[0]]}」"
        if used[0] != request.strategy:
            strategy_line += (
                f"（组合默认策略为「{STRATEGY_LABELS[request.strategy]}」，"
                "本组合所有标的都单独指定了策略）"
            )
    else:
        detail = "、".join(
            f"{symbol}={STRATEGY_LABELS[strategy]}" for symbol, strategy in effective.items()
        )
        strategy_line = (
            f"各标的策略不同（{detail}），组合默认策略为「"
            f"{STRATEGY_LABELS[request.strategy]}」，未显式指定的标的沿用默认"
        )

    warnings = [
        f"{strategy_line}，权重模式为「"
        f"{WEIGHT_MODE_LABELS[request.weight_mode]}」，再平衡频率为「"
        f"{REBALANCE_LABELS[request.rebalance]}」。",
        f"复权口径为「{ADJUSTMENT_LABELS[request.adjustment]}」，不同口径的结果不可直接比较。",
        "只做多、不加杠杆；目标权重合计不足 100% 的部分始终为现金，现金收益率为 0。",
        "再平衡只在所有标的当日均可交易的日期发生；某周期没有这样的日期就整段跳过，"
        "不做半仓再平衡。",
        "净值在全部标的交易日期的并集上逐日估值；某标的当日无 Bar 时沿用最后一次收盘价，"
        "不交易、不补值。",
        "跨币种组合未做汇率换算，本批要求所有标的币种一致。",
        f"基准为「{BENCHMARK_LABEL}」，与组合使用同一批 Bar 与同一估值口径。",
        "历史日线来自公开行情接口，展示与缓存授权尚未核实，结果仅供本地研究。",
        "回测不构成投资建议，历史表现不代表未来收益。",
    ]

    if len(used) > 1:
        warnings.append(
            "异构组合的指标参数只有一套（均线快慢线、RSI 周期与阈值），"
            "无法给不同标的设不同窗口；要比较不同参数请分别建组合。"
        )

    for asset in result.assets:
        warnings.extend(
            rule_warnings(
                asset.symbol,
                params,
                lot_unaffordable=asset.lot_unaffordable,
                blocked_entries=asset.blocked_entries,
                blocked_exits=asset.blocked_exits,
            )
        )
    if result.skipped_rebalances:
        warnings.append(
            f"有 {result.skipped_rebalances} 个再平衡周期因缺少「全部标的可交易日」被跳过，"
            "这些周期的权重漂移未修正。"
        )
    if result.trading_days < 30:
        warnings.append(
            f"有效回测区间仅 {result.trading_days} 个交易日（指标预热与共同可交易日的交集"
            "可能缩短了区间），统计意义有限。"
        )
    stale = [asset for asset in result.assets if asset.stale_days]
    if stale:
        worst = max(stale, key=lambda asset: asset.max_stale_streak)
        warnings.append(
            f"存在标的在组合交易日无 Bar、按最后可得收盘估值的情况（共 "
            f"{len(stale)} 个标的，最长连续 {worst.max_stale_streak} 个交易日，"
            f"出现在 {worst.symbol}）；这部分估值不是当日真实收盘价。"
        )

    # 多标的会把「A 股整手与涨跌停」这类完全相同口径说明重复 N 遍，去重后只留一条。
    warnings = list(dict.fromkeys(warnings))

    return PortfolioBacktestResponse(
        strategy=request.strategy,
        weight_mode=request.weight_mode,
        rebalance=request.rebalance,
        adjustment=request.adjustment,
        currency=loaded[0][1].currency,
        start_date=result.start_date,
        end_date=result.end_date,
        trading_days=result.trading_days,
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
        metrics=PortfolioMetrics(
            total_return_pct=fmt_pct(result.total_return_pct),
            annualized_return_pct=(
                None
                if result.annualized_return_pct is None
                else fmt_pct(result.annualized_return_pct * 100)
            ),
            max_drawdown_pct=fmt_pct(result.max_drawdown_pct),
            volatility_pct=(
                None if result.volatility_pct is None else fmt_pct(result.volatility_pct)
            ),
            sharpe=None if result.sharpe is None else fmt_pct(result.sharpe),
            turnover_pct=(
                None if result.turnover_pct is None else fmt_pct(result.turnover_pct)
            ),
            cash_weight_avg_pct=fmt_pct(result.cash_weight_avg_pct),
            final_equity=fmt_money(result.final_equity),
            rebalance_count=result.rebalance_count,
            skipped_rebalances=result.skipped_rebalances,
        ),
        benchmark=PortfolioBenchmark(
            label=BENCHMARK_LABEL,
            total_return_pct=fmt_pct(benchmark),
            excess_pct=fmt_pct(result.total_return_pct - benchmark),
        ),
        assets=[
            PortfolioAssetDTO(
                symbol=asset.symbol,
                strategy=asset.strategy,
                market=by_symbol[asset.symbol].market,
                currency=by_symbol[asset.symbol].currency,
                target_weight_pct=fmt_pct(asset.weight * Decimal(100)),
                bars=asset.bars,
                trade_count=asset.trade_count,
                contribution_pct=fmt_pct(asset.contribution_pct),
                final_value=fmt_money(asset.final_value),
                stale_days=asset.stale_days,
                max_stale_streak=asset.max_stale_streak,
                blocked_entries=asset.blocked_entries,
                blocked_exits=asset.blocked_exits,
                lot_unaffordable=asset.lot_unaffordable,
            )
            for asset in result.assets
        ],
        equity=[
            PortfolioEquityPoint(
                date=point_date, nav=fmt_money(nav), cash=fmt_money(cash)
            )
            for (point_date, nav), (_, cash) in zip(result.nav, result.cash, strict=True)
        ],
        lookahead_guard=LOOKAHEAD_GUARD,
        warnings=warnings,
    )
