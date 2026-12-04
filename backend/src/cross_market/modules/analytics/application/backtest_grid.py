"""参数网格寻优编排：一次取数、样本内搜索、样本外检验。

**流程刻意分成两段，且顺序不可交换**：

1. 只用样本内段（前 `split_ratio`）跑全部组合，按 `rank_by` 排序取前 `top_n`；
2. 再把这 `top_n` 组参数拿到样本外段重跑。

如果把两步混在一起、用全段收益排序，那「样本外」就只是名字，实质仍是样本内挑参数。
本模块的排序输入永远只有 `in_sample` 结果，测试里对此有断言。
"""

from __future__ import annotations

from decimal import Decimal

from cross_market.modules.analytics.application import backtest as backtest_service
from cross_market.modules.analytics.application.backtest_grid_schemas import (
    BacktestGridRequest,
    BacktestGridResponse,
    GridBenchmark,
    GridCandidate,
    GridParams,
    GridSplit,
    GridSummary,
)
from cross_market.modules.analytics.domain import backtest as engine
from cross_market.modules.analytics.domain import backtest_grid as grid
from cross_market.modules.analytics.domain.formatting import fmt_pct
from cross_market.shared.exceptions import AppError

LOOKAHEAD_GUARD = backtest_service.LOOKAHEAD_GUARD
STRATEGY_LABELS = backtest_service.STRATEGY_LABELS
ADJUSTMENT_LABELS = backtest_service.ADJUSTMENT_LABELS

BENCHMARK_NOTE = "买入持有基准：区间起点开盘买入、区间末收盘卖出，不计手续费与滑点。"


def _params_dto(params: engine.Params) -> GridParams:
    if params.strategy == engine.STRATEGY_MA_CROSS:
        return GridParams(strategy=params.strategy, fast=params.fast, slow=params.slow)
    return GridParams(
        strategy=params.strategy,
        rsi_period=params.rsi_period,
        oversold=fmt_pct(params.oversold),
        overbought=fmt_pct(params.overbought),
    )


def _warmup_bars(request: BacktestGridRequest) -> int:
    """该策略完成指标预热所需的 Bar 数（含首根可出信号的那一根）。"""
    if request.strategy == engine.STRATEGY_MA_CROSS:
        return max(request.slow_values) + 2
    return max(request.rsi_period_values) + 2


def _split_index(total: int, ratio: Decimal) -> int:
    return int(Decimal(total) * ratio)


async def run_grid(history_service, request: BacktestGridRequest) -> BacktestGridResponse:
    data, bars = await backtest_service.load_bars(
        history_service, request.symbol, request.limit, request.adjustment
    )
    total = len(bars)
    split_index = _split_index(total, request.split_ratio)
    warmup = _warmup_bars(request)
    if split_index < warmup:
        raise AppError(
            422,
            "BACKTEST_GRID_SAMPLE_INSUFFICIENT",
            f"样本内段只有 {split_index} 根，无法覆盖该网格最长的指标预热（{warmup} 根）；"
            "请提高样本上限或降低切分比例",
        )
    if total - split_index < 2:
        raise AppError(
            422,
            "BACKTEST_GRID_SAMPLE_INSUFFICIENT",
            f"样本外段只有 {total - split_index} 根，不足以评估",
        )

    base = engine.Params(
        fee_rate=request.fee_rate,
        slippage_rate=request.slippage_rate,
        initial_cash=request.initial_cash,
    )
    if request.strategy == engine.STRATEGY_MA_CROSS:
        accepted, rejected = grid.ma_combinations(request.fast_values, request.slow_values, base)
    else:
        accepted, rejected = grid.rsi_combinations(
            request.rsi_period_values,
            request.oversold_values,
            request.overbought_values,
            base,
        )

    in_bars = bars[:split_index]
    rules = engine.rules_for_symbol(request.symbol)
    evaluated: list[tuple[engine.Params, engine.Result]] = []
    for params in accepted:
        try:
            evaluated.append((params, engine.run(in_bars, params, rules=rules)))
        except ValueError as exc:
            # 样本内段装不下某组参数（例如慢线比样本还长）→ 记为剔除，不中断整个网格。
            rejected.append(grid.Rejected(params, str(exc)))
    if not evaluated:
        reasons = "；".join(sorted({item.reason for item in rejected}))
        raise AppError(
            422,
            "BACKTEST_GRID_EMPTY",
            f"全部 {len(accepted) + len(rejected)} 组参数都无法在样本内完成回测：{reasons}",
        )

    evaluated.sort(key=lambda item: grid.sort_key(item[1], item[0], request.rank_by))
    top = evaluated[: request.top_n]

    benchmark_in = grid.buy_and_hold_return_pct(bars, 0, split_index - 1)
    benchmark_out = grid.buy_and_hold_return_pct(bars, split_index)

    candidates: list[GridCandidate] = []
    for rank, (params, in_result) in enumerate(top, start=1):
        try:
            out_result = engine.run(
                bars, params, trade_start_index=split_index, rules=rules
            )
        except ValueError as exc:  # 理论上不可达：样本外段比样本内更长
            raise AppError(
                422, "BACKTEST_GRID_OUT_SAMPLE_FAILED", f"样本外回测失败：{exc}"
            ) from exc
        candidates.append(
            GridCandidate(
                rank=rank,
                params=_params_dto(params),
                in_sample=backtest_service.metrics_dto(in_result),
                out_sample=backtest_service.metrics_dto(out_result),
                return_decay_pct=fmt_pct(
                    in_result.total_return_pct - out_result.total_return_pct
                ),
                out_sample_excess_pct=fmt_pct(out_result.total_return_pct - benchmark_out),
            )
        )

    best = candidates[0]
    best_in = Decimal(best.in_sample.total_return_pct)
    best_out = Decimal(best.out_sample.total_return_pct)
    verdict, verdict_warning = grid.out_sample_verdict(best_in, best_out, benchmark_out)

    warnings = [
        f"策略为「{STRATEGY_LABELS[request.strategy]}」，不同策略的收益不可直接相加或平均。",
        f"复权口径为「{ADJUSTMENT_LABELS[request.adjustment]}」，不同口径的网格结果不可直接比较。",
        f"样本内共评估 {len(evaluated)} 组参数，排序只使用样本内指标；样本外段未参与选参，"
        "不存在用样本外结果反挑参数。",
        "样本外资金从切点重新起算，不继承样本内盈亏；切点前后各持一份独立仓位，"
        "不模拟跨段连续持仓。",
        "只做多、全仓进出，不做空、不加杠杆；网格内所有参数用同一套成交约束。",
        *backtest_service.rule_warnings(
            request.symbol,
            base,
            lot_unaffordable=sum(item[1].lot_unaffordable for item in evaluated),
            blocked_entries=sum(item[1].blocked_entries for item in evaluated),
            blocked_exits=sum(item[1].blocked_exits for item in evaluated),
        ),
        "历史日线来自公开行情接口，展示与缓存授权尚未核实，结果仅供本地研究。",
        "网格寻优不落库；需要留档请把选定参数另存为策略观察记录。",
        "网格寻优不构成投资建议，历史表现不代表未来收益。",
    ]
    out_bars = total - split_index
    if out_bars < 60:
        warnings.append(f"样本外段只有 {out_bars} 根日线，统计意义有限，结论不宜单独使用。")
    if len(evaluated) < len(accepted):
        warnings.append(
            f"{len(accepted) - len(evaluated)} 组参数因样本内段过短被剔除，"
            "长周期参数在本样本下未获评估。"
        )
    if verdict_warning:
        warnings.append(verdict_warning)

    return BacktestGridResponse(
        strategy=request.strategy,
        symbol=data.symbol,
        market=data.market,
        currency=data.currency,
        adjustment=data.adjustment,
        data_source=data.source,
        bars_used=total,
        from_date=bars[0].date,
        to_date=bars[-1].date,
        split=GridSplit(
            ratio_pct=fmt_pct(request.split_ratio * 100),
            in_sample_bars=split_index,
            out_sample_bars=out_bars,
            in_sample_from=bars[0].date,
            in_sample_to=bars[split_index - 1].date,
            out_sample_from=bars[split_index].date,
            out_sample_to=bars[-1].date,
        ),
        grid=GridSummary(
            combinations=len(accepted) + len(rejected),
            rejected=len(rejected),
            rejected_reasons=sorted({item.reason for item in rejected}),
            evaluated=len(evaluated),
            rank_by=request.rank_by,
            top_n=request.top_n,
        ),
        benchmark=GridBenchmark(
            in_sample_return_pct=fmt_pct(benchmark_in),
            out_sample_return_pct=fmt_pct(benchmark_out),
            note=BENCHMARK_NOTE,
        ),
        best=best,
        candidates=candidates,
        verdict=verdict,
        lookahead_guard=LOOKAHEAD_GUARD,
        warnings=warnings,
    )
