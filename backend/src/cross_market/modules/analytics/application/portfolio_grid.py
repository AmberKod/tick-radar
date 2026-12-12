"""组合层网格寻优编排：一次多标的取数 → 样本内搜索 → 样本外检验。

与单票网格（`backtest_grid.py`）的分工
------------------------------------
流程完全一致且顺序不可交换：**只用样本内段排序**，选出的 top_n 再拿到样本外段重跑。
单票网格的问题只有「参数在单只票上是否稳健」；组合层多出三件事：

1. **切点按共同可交易日算**：各市场休市不同，按单只票的 Bar 数切会让两段的日历不一致，
   于是切点取「各标的均可交易」的日期序列的第 `split_ratio` 个；
2. **样本外资金从切点重新起算**，指标仍按全段预热（引擎的 `start` 参数），
   与单票的 `trade_start_index` 同义；
3. **基准是等权买入持有**，与组合回测用同一个引擎、同一批 Bar、同一个起始日。

不参与寻优的东西写死在这里：**再平衡频率与权重模式是结构性选择**，
把它们塞进网格会让「样本内最优」退化成「样本内最优的再平衡频率」，样本外基本不延续。
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from cross_market.modules.analytics.application import portfolio_backtest
from cross_market.modules.analytics.application.backtest import (
    ADJUSTMENT_LABELS,
    LOOKAHEAD_GUARD,
    STRATEGY_LABELS,
    load_bars,
)
from cross_market.modules.analytics.application.backtest_grid_schemas import (
    GridParams,
    GridSplit,
)
from cross_market.modules.analytics.application.portfolio_backtest import (
    asset_dto,
    metrics_dto,
)
from cross_market.modules.analytics.application.portfolio_grid_schemas import (
    PortfolioGridBenchmark,
    PortfolioGridCandidate,
    PortfolioGridRequest,
    PortfolioGridResponse,
    PortfolioGridSummary,
)
from cross_market.modules.analytics.domain import backtest as single
from cross_market.modules.analytics.domain import backtest_grid as grid
from cross_market.modules.analytics.domain import portfolio_backtest as engine
from cross_market.modules.analytics.domain import portfolio_grid as pg
from cross_market.modules.analytics.domain.formatting import fmt_pct
from cross_market.shared.exceptions import AppError

BENCHMARK_NOTE = "等权买入持有：区间起点等权建仓、区间末收盘卖出，不再平衡、不计成本。"


def _warmup_bars(request: PortfolioGridRequest) -> int:
    """网格里最长的指标预热（按组合实际用到的策略取最大）。"""
    need = 0
    if single.STRATEGY_MA_CROSS in request.strategies:
        need = max(need, max(request.slow_values) + 2)
    if single.STRATEGY_RSI_REVERSAL in request.strategies:
        need = max(need, max(request.rsi_period_values) + 2)
    return need


def _params_dto(params: single.Params, strategies: list[str]) -> GridParams:
    """只回显**实际参与寻优**的轴：未用到的策略参数是常量，回显会让人误以为也搜过。"""
    ma_live = single.STRATEGY_MA_CROSS in strategies
    rsi_live = single.STRATEGY_RSI_REVERSAL in strategies
    return GridParams(
        strategy=params.strategy,
        fast=params.fast if ma_live else None,
        slow=params.slow if ma_live else None,
        rsi_period=params.rsi_period if rsi_live else None,
        oversold=fmt_pct(params.oversold) if rsi_live else None,
        overbought=fmt_pct(params.overbought) if rsi_live else None,
    )


async def run_portfolio_grid(
    history_service, request: PortfolioGridRequest
) -> PortfolioGridResponse:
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
            f"组合内标的币种不一致（{detail}），跨币种网格寻优需历史汇率序列，本批不做",
        )

    by_symbol = {data.symbol: data for _, data, _ in loaded}
    assets = tuple(
        engine.AssetSpec(
            symbol=data.symbol,
            weight=leg.weight,
            bars=tuple(bars),
            rules=single.rules_for_symbol(data.symbol),
            strategy=leg.strategy,
        )
        for leg, data, bars in loaded
    )
    index_of = [{bar.date: index for index, bar in enumerate(asset.bars)} for asset in assets]
    union = sorted({bar.date for asset in assets for bar in asset.bars})
    first_common = max(asset.bars[0].date for asset in assets)
    tradable = [
        day for day in union if day >= first_common and all(day in mapping for mapping in index_of)
    ]
    total = len(tradable)
    if total < 4:
        raise AppError(
            422,
            "PORTFOLIO_GRID_SAMPLE_INSUFFICIENT",
            f"各标的只有 {total} 个共同可交易日，切不出样本内/样本外两段",
        )

    split_index = int(Decimal(total) * request.split_ratio)
    warmup = _warmup_bars(request)
    if split_index < warmup:
        raise AppError(
            422,
            "PORTFOLIO_GRID_SAMPLE_INSUFFICIENT",
            f"样本内段只有 {split_index} 个共同可交易日，无法覆盖该网格最长的指标预热"
            f"（{warmup} 根）；请提高样本上限或降低切分比例",
        )
    if total - split_index < 2:
        raise AppError(
            422,
            "PORTFOLIO_GRID_SAMPLE_INSUFFICIENT",
            f"样本外段只有 {total - split_index} 个共同可交易日，不足以评估",
        )

    cut = tradable[split_index]
    in_assets = tuple(
        replace(asset, bars=asset.bars[: index_of[slot][cut]])
        for slot, asset in enumerate(assets)
    )
    for asset in in_assets:
        if len(asset.bars) < warmup:
            raise AppError(
                422,
                "PORTFOLIO_GRID_SAMPLE_INSUFFICIENT",
                f"{asset.symbol} 在切点前只有 {len(asset.bars)} 根日线，"
                f"不足以覆盖网格最长的指标预热（{warmup} 根）；请缩短指标窗口或提高样本上限",
            )

    base = single.Params(
        strategy=request.strategy,
        fee_rate=request.fee_rate,
        slippage_rate=request.slippage_rate,
        initial_cash=request.initial_cash,
    )
    accepted, rejected = pg.combinations(
        request.strategies,
        fast_values=request.fast_values,
        slow_values=request.slow_values,
        rsi_period_values=request.rsi_period_values,
        oversold_values=request.oversold_values,
        overbought_values=request.overbought_values,
        base=base,
    )

    evaluated: list[tuple[single.Params, engine.Result]] = []
    for params in accepted:
        try:
            evaluated.append(
                (
                    params,
                    engine.run(
                        in_assets,
                        params,
                        weight_mode=request.weight_mode,
                        rebalance=request.rebalance,
                    ),
                )
            )
        except ValueError as exc:
            # 某组参数在样本内段装不下（例如慢线比样本还长）→ 记为剔除，不中断整个网格。
            rejected.append(grid.Rejected(params, str(exc)))
    if not evaluated:
        reasons = "；".join(sorted({item.reason for item in rejected}))
        raise AppError(
            422,
            "PORTFOLIO_GRID_EMPTY",
            f"全部 {len(accepted) + len(rejected)} 组参数都无法在样本内完成回测：{reasons}",
        )

    evaluated.sort(key=lambda item: grid.sort_key(item[1], item[0], request.rank_by))
    top = evaluated[: request.top_n]

    benchmark_in = engine.benchmark_buy_and_hold(in_assets, base)
    benchmark_out = engine.benchmark_buy_and_hold(assets, base, start=cut)

    candidates: list[PortfolioGridCandidate] = []
    best_out: engine.Result | None = None
    for rank, (params, in_result) in enumerate(top, start=1):
        try:
            out_result = engine.run(
                assets,
                params,
                weight_mode=request.weight_mode,
                rebalance=request.rebalance,
                start=cut,
            )
        except ValueError as exc:  # 理论上不可达：样本外段比样本内更长
            raise AppError(
                422, "PORTFOLIO_GRID_OUT_SAMPLE_FAILED", f"样本外回测失败：{exc}"
            ) from exc
        if rank == 1:
            best_out = out_result
        candidates.append(
            PortfolioGridCandidate(
                rank=rank,
                params=_params_dto(params, request.strategies),
                in_sample=metrics_dto(in_result),
                out_sample=metrics_dto(out_result),
                return_decay_pct=fmt_pct(
                    in_result.total_return_pct - out_result.total_return_pct
                ),
                out_sample_excess_pct=fmt_pct(
                    out_result.total_return_pct - benchmark_out
                ),
            )
        )

    best = candidates[0]
    best_in = Decimal(best.in_sample.total_return_pct)
    best_out_return = Decimal(best.out_sample.total_return_pct)
    verdict, verdict_warning = grid.out_sample_verdict(
        best_in, best_out_return, benchmark_out
    )

    strategies = request.strategies
    if len(strategies) == 1:
        strategy_line = f"策略为「{STRATEGY_LABELS[strategies[0]]}」"
    else:
        strategy_line = "各标的策略不同（" + "、".join(
            f"{asset.symbol}={STRATEGY_LABELS[asset.strategy]}" for asset in assets
        ) + "）"

    warnings = [
        f"{strategy_line}，权重模式为「{portfolio_backtest.WEIGHT_MODE_LABELS[request.weight_mode]}」，"
        f"再平衡频率为「{portfolio_backtest.REBALANCE_LABELS[request.rebalance]}」。",
        f"复权口径为「{ADJUSTMENT_LABELS[request.adjustment]}」，不同口径的网格结果不可直接比较。",
        f"样本内共评估 {len(evaluated)} 组参数，排序只使用样本内指标；样本外段未参与选参，"
        "不存在用样本外结果反挑参数。",
        "样本外资金从切点重新起算，不继承样本内盈亏；切点前后各持一份独立仓位，"
        "不模拟跨段连续持仓。",
        "再平衡频率与权重模式**不参与寻优**：它们是结构性选择，不是拟合参数。",
        "切点按各标的**共同可交易日**取，跨市场休市不同不会让两段的日历错位。",
        "净值在全部标的交易日期的并集上逐日估值；某标的当日无 Bar 时沿用最后一次收盘价，"
        "不交易、不补值。",
        f"基准为「{BENCHMARK_NOTE}」，与组合使用同一批 Bar 与同一估值口径。",
        "历史日线来自公开行情接口，展示与缓存授权尚未核实，结果仅供本地研究。",
        "网格寻优不落库；需要留档请把选定参数另存为组合观察记录。",
        "网格寻优不构成投资建议，历史表现不代表未来收益。",
    ]
    if len(strategies) > 1:
        warnings.append(
            "异构组合的指标参数只有一套，网格同时展开均线与 RSI 两套轴；"
            "两边的选择互相影响，组合数上限也按两者相乘计算。"
        )
    out_days = total - split_index
    if out_days < 60:
        warnings.append(f"样本外段只有 {out_days} 个共同可交易日，统计意义有限，结论不宜单独使用。")
    if len(evaluated) < len(accepted):
        warnings.append(
            f"{len(accepted) - len(evaluated)} 组参数因样本内段过短被剔除，"
            "长周期参数在本样本下未获评估。"
        )
    if verdict_warning:
        warnings.append(verdict_warning)
    warnings = list(dict.fromkeys(warnings))

    assert best_out is not None  # top 至少一组，best 一定存在
    return PortfolioGridResponse(
        strategy=request.strategy,
        weight_mode=request.weight_mode,
        rebalance=request.rebalance,
        adjustment=request.adjustment,
        currency=loaded[0][1].currency,
        from_date=tradable[0],
        to_date=tradable[-1],
        trading_days=total,
        split=GridSplit(
            ratio_pct=fmt_pct(request.split_ratio * 100),
            in_sample_bars=split_index,
            out_sample_bars=total - split_index,
            in_sample_from=tradable[0],
            in_sample_to=tradable[split_index - 1],
            out_sample_from=cut,
            out_sample_to=tradable[-1],
        ),
        grid=PortfolioGridSummary(
            combinations=len(accepted) + len(rejected),
            rejected=len(rejected),
            rejected_reasons=sorted({item.reason for item in rejected}),
            evaluated=len(evaluated),
            rank_by=request.rank_by,
            top_n=request.top_n,
            strategies=strategies,
        ),
        benchmark=PortfolioGridBenchmark(
            in_sample_return_pct=fmt_pct(benchmark_in),
            out_sample_return_pct=fmt_pct(benchmark_out),
            note=BENCHMARK_NOTE,
        ),
        best=best,
        candidates=candidates,
        best_out_sample_assets=[
            asset_dto(asset, by_symbol[asset.symbol]) for asset in best_out.assets
        ],
        verdict=verdict,
        lookahead_guard=LOOKAHEAD_GUARD,
        warnings=warnings,
    )
