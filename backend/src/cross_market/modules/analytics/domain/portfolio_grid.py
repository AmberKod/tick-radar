"""组合层网格寻优的纯函数部分：按「实际用到的策略」展开参数向量。

与单票网格（`backtest_grid.py`）的关系
------------------------------------
排序、样本外结论、买入持有基准都**复用同一套实现**，本模块只解决一个单票没有的问题：
组合里可能同时有均线标的与 RSI 标的，而指标参数只有**全局一套**。

于是网格怎么展开取决于组合实际用到哪些策略：

- 只用到均线：网格是 快线 × 慢线（RSI 轴保持默认值，不影响结果）；
- 只用到 RSI：网格是 周期 × 超卖 × 超买（均线轴同理）；
- 两种都用：两套轴**同时**展开（快线 × 慢线 × 周期 × 超卖 × 超买），
  因为同一组参数会同时作用在两类标的上，两边的选择互相影响，不能分开优化。

组合数上限沿用 `MAX_COMBINATIONS`：异构组合的两套轴相乘很容易爆掉，
宁可让用户减少取值，也不让一次请求把 CPU 跑满。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from decimal import Decimal
from itertools import product

from cross_market.modules.analytics.domain import backtest as engine
from cross_market.modules.analytics.domain.backtest_grid import Rejected


def live_strategies(leg_strategies: Iterable[str | None], default: str) -> list[str]:
    """组合里实际会跑到的策略集合（已解析「跟随默认」）。"""
    return sorted({leg or default for leg in leg_strategies})


def combinations(
    strategies: Sequence[str],
    *,
    fast_values: Iterable[int],
    slow_values: Iterable[int],
    rsi_period_values: Iterable[int],
    oversold_values: Iterable[Decimal],
    overbought_values: Iterable[Decimal],
    base: engine.Params,
) -> tuple[list[engine.Params], list[Rejected]]:
    """展开参数网格；非法组合（快线≥慢线、阈值倒挂）记为剔除而不是抛错。"""
    axes: list[list] = []
    names: list[str] = []
    if engine.STRATEGY_MA_CROSS in strategies:
        axes.extend([list(fast_values), list(slow_values)])
        names.extend(["fast", "slow"])
    if engine.STRATEGY_RSI_REVERSAL in strategies:
        axes.extend([list(rsi_period_values), list(oversold_values), list(overbought_values)])
        names.extend(["rsi_period", "oversold", "overbought"])

    accepted: list[engine.Params] = []
    rejected: list[Rejected] = []
    for values in product(*axes):
        chosen = dict(zip(names, values, strict=True))
        params = engine.Params(
            strategy=base.strategy,
            fast=chosen.get("fast", base.fast),
            slow=chosen.get("slow", base.slow),
            rsi_period=chosen.get("rsi_period", base.rsi_period),
            oversold=chosen.get("oversold", base.oversold),
            overbought=chosen.get("overbought", base.overbought),
            fee_rate=base.fee_rate,
            slippage_rate=base.slippage_rate,
            initial_cash=base.initial_cash,
        )
        if "fast" in chosen and chosen["fast"] >= chosen["slow"]:
            rejected.append(Rejected(params, "快线窗口必须小于慢线窗口"))
            continue
        if "rsi_period" in chosen and not (
            Decimal(0) < params.oversold < params.overbought < Decimal(100)
        ):
            rejected.append(Rejected(params, "RSI 阈值必须满足 0 < 超卖 < 超买 < 100"))
            continue
        accepted.append(params)
    return accepted, rejected
