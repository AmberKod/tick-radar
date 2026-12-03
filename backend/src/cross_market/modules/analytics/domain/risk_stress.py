"""VaR / CVaR 与线性情景冲击的纯函数引擎：零 IO、零跨模块依赖、全程 `Decimal`。

口径写死，避免被当成风险预测：

1. **历史模拟法**：用当前权重去回溯样本期内的日收益，`r_p,t = Σ w_i · r_i,t`，
   假设样本期内权重不变（未做再平衡），也不计交易成本与冲击成本；
2. VaR 取经验分位数：把组合日收益升序排列，`k = floor((1-c)·n)`，
   第 `k` 个收益即该置信度下的分位数；`CVaR` 取 `[0, k]` 区间均值（尾部平均损失）；
3. 分位数与尾部均值都是**带符号**的收益（负数代表损失），
   金额由调用方用当期市值换算，引擎不碰货币；
4. 压力情景是**线性算术冲击**：给定每个标的的百分比变动，直接乘当期市值，
   不含相关性变化、流动性折价、波动率跳升与汇率波动；
5. 样本不足、权重为零、价格非正一律 `ValueError`，绝不返回编造的数字。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal, localcontext
from typing import Literal

from cross_market.modules.analytics.domain.risk_contribution import (
    MIN_SAMPLES,
    PriceSeries,
    align_closes,
    mean,
    simple_returns,
)

PCT_Q = Decimal("0.01")
MONEY_Q = Decimal("0.01")


def fmt_pct(value: Decimal) -> str:
    return format(value.quantize(PCT_Q, rounding=ROUND_HALF_UP), "f")


def fmt_money(value: Decimal) -> str:
    return format(value.quantize(MONEY_Q, rounding=ROUND_HALF_UP), "f")


@dataclass(frozen=True, slots=True)
class Scenario:
    """一个情景。`target` 决定冲击范围：全部持仓，或仅权重最大的那只。

    `shock_pct` 为负数代表下跌；这里只做算术，不做概率与相关性建模。
    """

    key: str
    label: str
    description: str
    shock_pct: Decimal
    target: Literal["all", "top_holding"] = "all"


@dataclass(frozen=True, slots=True)
class ScenarioImpact:
    key: str
    label: str
    description: str
    shock_pct: Decimal
    amount: Decimal
    pct_of_market_value: Decimal


@dataclass(frozen=True, slots=True)
class Result:
    samples: int
    from_date: date
    to_date: date
    confidence_pct: Decimal
    var_return_pct: Decimal
    cvar_return_pct: Decimal
    tail_days: int
    worst_return_pct: Decimal
    worst_date: date
    market_value: Decimal
    scenarios: tuple[ScenarioImpact, ...]


DEFAULT_SCENARIOS = (
    Scenario(
        key="market_down_5",
        label="市场普跌 5%",
        description="全部持仓同时下跌 5%，用于量级感知，不含相关性变化",
        shock_pct=Decimal("-5"),
    ),
    Scenario(
        key="market_down_10",
        label="市场普跌 10%",
        description="全部持仓同时下跌 10%，对应一次中等幅度调整",
        shock_pct=Decimal("-10"),
    ),
    Scenario(
        key="top_holding_down_20",
        label="第一大持仓单独下跌 20%",
        description="仅权重最大的持仓下跌 20%，其余不动，用于观察个股集中风险",
        shock_pct=Decimal("-20"),
        target="top_holding",
    ),
)


def compute(
    series: dict[str, PriceSeries],
    weights: dict[str, Decimal],
    *,
    confidence_pct: Decimal = Decimal("95"),
    min_samples: int = MIN_SAMPLES,
    scenarios: tuple[Scenario, ...] = DEFAULT_SCENARIOS,
) -> Result:
    """计算组合日 VaR/CVaR 与线性情景冲击。"""
    if not series:
        raise ValueError("没有可用的价格序列")
    if not (Decimal(50) <= confidence_pct < Decimal(100)):
        raise ValueError("置信度必须落在 [50, 100) 区间")

    symbols = [symbol for symbol in series if symbol in weights]
    if len(symbols) < len(series):
        missing = sorted(set(series) - set(symbols))
        raise ValueError(f"以下标的缺少权重：{', '.join(missing)}")
    if any(weights[symbol] < 0 for symbol in symbols):
        raise ValueError("持仓权重不能为负，本口径不处理空头")
    total_weight = sum((weights[symbol] for symbol in symbols), Decimal(0))
    if total_weight <= 0:
        raise ValueError("持仓权重合计为零，无法归一化")

    with localcontext() as ctx:
        ctx.prec = 50

        dates, aligned = align_closes({symbol: series[symbol] for symbol in symbols})
        if len(dates) < min_samples + 1:
            raise ValueError(
                f"共同交易日仅 {len(dates)} 个，不足 {min_samples + 1} 个，无法估计分位数"
            )

        weight = {symbol: weights[symbol] / total_weight for symbol in symbols}
        returns = {symbol: simple_returns(aligned[symbol]) for symbol in symbols}
        portfolio = [
            sum((weight[symbol] * returns[symbol][index] for symbol in symbols), Decimal(0))
            for index in range(len(dates) - 1)
        ]
        samples = len(portfolio)
        ranked = sorted(range(samples), key=lambda index: portfolio[index])

        tail = int(
            ((Decimal(100) - confidence_pct) / Decimal(100) * samples).to_integral_value(
                rounding=ROUND_FLOOR
            )
        )
        cut_index = max(0, min(tail, samples - 1))
        var_return = portfolio[ranked[cut_index]]
        cvar_return = mean([portfolio[ranked[index]] for index in range(cut_index + 1)])
        tail_days = cut_index + 1
        worst_index = ranked[0]

        # `weights` 里存的是基准币种市值，归一化前的合计就是「已覆盖持仓市值」。
        market_value = total_weight
        top_symbol = max(symbols, key=lambda symbol: weights[symbol])
        impacts: list[ScenarioImpact] = []
        for scenario in scenarios:
            amount = Decimal(0)
            for symbol in symbols:
                if scenario.target == "top_holding" and symbol != top_symbol:
                    continue
                amount += weights[symbol] * scenario.shock_pct / Decimal(100)
            impacts.append(
                ScenarioImpact(
                    key=scenario.key,
                    label=scenario.label,
                    description=scenario.description,
                    shock_pct=scenario.shock_pct,
                    amount=amount,
                    pct_of_market_value=amount / market_value * Decimal(100),
                )
            )

        return Result(
            samples=samples,
            from_date=dates[0],
            to_date=dates[-1],
            confidence_pct=confidence_pct,
            var_return_pct=var_return * Decimal(100),
            cvar_return_pct=cvar_return * Decimal(100),
            tail_days=tail_days,
            worst_return_pct=portfolio[worst_index] * Decimal(100),
            worst_date=dates[worst_index + 1],
            market_value=market_value,
            scenarios=tuple(impacts),
        )
