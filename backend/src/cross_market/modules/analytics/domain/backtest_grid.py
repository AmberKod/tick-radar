"""参数网格寻优的纯函数部分：组合生成、排序、样本外对照。

为什么要单独把「样本外」做成一等公民：

- 在 250 根日线上跑几十组参数，**样本内**总有一组看起来很美，这是搜索本身带来的，
  不是策略有效；
- 只有把「用样本内挑出来的参数，拿到没参与挑选的那段数据上重跑」这个动作固化进流程，
  过拟合才会被看见；
- 因此本模块**不允许**用样本外结果反过来挑参数——排序只吃样本内指标，样本外只做检验。

口径边界（与单次回测一致，另外补两条）：

- 样本外资金从切点重新起算，不继承样本内已实现的盈亏；
- 两段各自独立回测，切点前后各持一份仓位，不模拟跨段的连续持仓。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol

from cross_market.modules.analytics.domain import backtest as engine
from cross_market.modules.analytics.domain.formatting import fmt_pct

RankBy = Literal["total_return", "sharpe", "calmar"]

MAX_COMBINATIONS = 120
MAX_AXIS_VALUES = 20


class Rankable(Protocol):
    """排序只需要这几个指标，单票 `Result` 与组合 `Result` 都满足。

    用结构协议而不是把两边的 Result 合并：两个引擎的结果字段含义不同
    （组合有现金占比、跳过再平衡等），只在排序这一个动作上取交集。
    """

    total_return_pct: Decimal
    annualized_return_pct: Decimal | None
    max_drawdown_pct: Decimal
    sharpe: Decimal | None


@dataclass(frozen=True, slots=True)
class Rejected:
    params: engine.Params
    reason: str


def ma_combinations(
    fast_values: Iterable[int], slow_values: Iterable[int], base: engine.Params
) -> tuple[list[engine.Params], list[Rejected]]:
    """快慢均线笛卡尔积；`fast >= slow` 直接剔除而不是交给引擎抛错。"""
    accepted: list[engine.Params] = []
    rejected: list[Rejected] = []
    for fast in fast_values:
        for slow in slow_values:
            params = engine.Params(
                strategy=engine.STRATEGY_MA_CROSS,
                fast=fast,
                slow=slow,
                fee_rate=base.fee_rate,
                slippage_rate=base.slippage_rate,
                initial_cash=base.initial_cash,
            )
            if fast >= slow:
                rejected.append(Rejected(params, "快线窗口必须小于慢线窗口"))
                continue
            accepted.append(params)
    return accepted, rejected


def rsi_combinations(
    period_values: Iterable[int],
    oversold_values: Iterable[Decimal],
    overbought_values: Iterable[Decimal],
    base: engine.Params,
) -> tuple[list[engine.Params], list[Rejected]]:
    """RSI 周期 × 超卖 × 超买；阈值不满足 `0 < 超卖 < 超买 < 100` 直接剔除。"""
    accepted: list[engine.Params] = []
    rejected: list[Rejected] = []
    for period in period_values:
        for oversold in oversold_values:
            for overbought in overbought_values:
                params = engine.Params(
                    strategy=engine.STRATEGY_RSI_REVERSAL,
                    rsi_period=period,
                    oversold=oversold,
                    overbought=overbought,
                    fee_rate=base.fee_rate,
                    slippage_rate=base.slippage_rate,
                    initial_cash=base.initial_cash,
                )
                if not (Decimal(0) < oversold < overbought < Decimal(100)):
                    rejected.append(Rejected(params, "RSI 阈值必须满足 0 < 超卖 < 超买 < 100"))
                    continue
                accepted.append(params)
    return accepted, rejected


def calmar(result: Rankable) -> Decimal | None:
    """年化收益 / 最大回撤（百分数）。回撤为 0 或年化不可得时返回 None，不编造数字。"""
    if result.annualized_return_pct is None or result.max_drawdown_pct <= 0:
        return None
    return result.annualized_return_pct / result.max_drawdown_pct


def rank_value(result: Rankable, rank_by: RankBy) -> Decimal | None:
    if rank_by == "total_return":
        return result.total_return_pct
    if rank_by == "sharpe":
        return result.sharpe
    return calmar(result)


def sort_key(result: Rankable, params: engine.Params, rank_by: RankBy):
    """降序排名；指标不可得（None）一律排到末尾，再按参数升序保证结果确定。

    None 不能当成 0：夏普算不出来（样本太少或零方差）不等于「夏普最差」，
    但排序总得有个位置，于是显式压到末尾，而不是悄悄参与比较。
    """
    value = rank_value(result, rank_by)
    params_key = (
        params.fast,
        params.slow,
        params.rsi_period,
        params.oversold,
        params.overbought,
    )
    if value is None:
        return (1, Decimal(0), params_key)
    return (0, -value, params_key)


def buy_and_hold_return_pct(
    bars: list[engine.Bar], start_index: int = 0, end_index: int | None = None
) -> Decimal:
    """买入持有基准：起点开盘价买入、终点收盘价卖出，不计成本（用来做超额收益对照）。"""
    entry = bars[start_index].open
    if entry <= 0:
        raise ValueError("买入持有基准的起点价格必须为正")
    last = len(bars) - 1 if end_index is None else end_index
    if last < start_index:
        raise ValueError("买入持有基准的区间为空")
    return (bars[last].close / entry - 1) * 100


def out_sample_verdict(
    in_sample_return: Decimal, out_sample_return: Decimal, benchmark_return: Decimal
) -> tuple[str, str | None]:
    """样本外检验结论：只描述事实，不给「可以实盘」这类结论。

    返回 `(verdict, warning)`，verdict 取值：
    - `negative`：样本外亏钱，样本内的排名没有延续；
    - `weaker`：样本外为正但跑输买入持有基准；
    - `positive`：样本外为正且跑赢基准。
    """
    if out_sample_return < 0:
        return (
            "negative",
            f"样本内选出的最优参数在样本外为 {fmt_pct(out_sample_return)}%（亏损），"
            "说明样本内排名没有延续，存在过拟合风险。",
        )
    if out_sample_return < benchmark_return:
        return (
            "weaker",
            f"样本外收益 {fmt_pct(out_sample_return)}% 低于同期买入持有 "
            f"{fmt_pct(benchmark_return)}%，择时未创造超额收益。",
        )
    if out_sample_return < in_sample_return:
        return (
            "positive",
            f"样本外收益 {fmt_pct(out_sample_return)}% 为正且跑赢买入持有基准，"
            f"但低于样本内 {fmt_pct(in_sample_return)}%，衰减属正常范围，仍需更长样本确认。",
        )
    return (
        "positive",
        f"样本外收益 {fmt_pct(out_sample_return)}% 高于样本内 "
        f"{fmt_pct(in_sample_return)}%，单次切分不足以证明稳健，建议换切点复验。",
    )
