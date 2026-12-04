"""VaR / CVaR 与情景压力测试编排：复用 `risk_common` 的持仓与样本口径。

与波动率端点共享同一套输入，因此「哪些持仓算进来了」在两个页面上永远一致。
"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from cross_market.modules.analytics.application.risk_common import load_inputs
from cross_market.modules.analytics.application.risk_stress_schemas import (
    StressScenarioImpact,
    StressTestResponse,
    StressWindow,
    VarEstimate,
)
from cross_market.modules.analytics.application.schemas import Currency
from cross_market.modules.analytics.domain import risk_stress as engine
from cross_market.modules.analytics.domain.formatting import fmt_amount_2, fmt_pct

ALWAYS_WARNINGS = (
    "历史模拟法：用当前权重回溯样本期日收益，假设样本期内权重不变，未做再平衡，"
    "也未计交易成本与冲击成本。",
    "VaR 只描述样本内分位数，不保证未来单日损失不超过该值；尾部之外的极端情形不在覆盖范围内。",
    "压力情景是线性算术冲击，不含相关性变化、流动性折价、波动率跳升与汇率波动，只用于量级感知。",
    "收益率为各自原币口径，汇率风险未计入。",
)


def _empty(
    inputs,
    base_currency: str,
    window: int,
    confidence_pct: Decimal,
    reason: str,
    warnings: list[str] | None = None,
) -> StressTestResponse:
    return StressTestResponse(
        base_currency=base_currency,
        checked_at=inputs.valuation.checked_at,
        status="unavailable",
        reason=reason,
        window=StressWindow(
            requested_bars=window,
            samples=0,
            min_required_samples=engine.MIN_SAMPLES,
        ),
        confidence_pct=fmt_pct(confidence_pct),
        coverage_weight_pct=inputs.coverage_pct,
        warnings=warnings or [],
    )


async def get_stress_test(
    session: AsyncSession,
    quote_service,
    history_service,
    base_currency: Currency = "CNY",
    window: int = 250,
    adjustment: str = "qfq",
    confidence_pct: Decimal = Decimal("95"),
) -> StressTestResponse:
    inputs = await load_inputs(
        session,
        quote_service,
        history_service,
        base_currency=base_currency,
        window=window,
        adjustment=adjustment,
    )
    warnings = inputs.warnings

    if not inputs.holdings:
        return _empty(
            inputs, base_currency, window, confidence_pct, "当前没有持仓，无法做风险估计", warnings
        )
    if inputs.total_value <= 0:
        return _empty(
            inputs,
            base_currency,
            window,
            confidence_pct,
            "持仓均无可用估值（缺有效报价或汇率），无法换算损失金额",
            warnings,
        )
    if not inputs.series:
        return _empty(
            inputs,
            base_currency,
            window,
            confidence_pct,
            "所有持仓都没取到可用的历史日线，无法估计分位数",
            warnings,
        )

    try:
        result = engine.compute(
            inputs.series,
            inputs.weights,
            confidence_pct=confidence_pct,
        )
    except ValueError as exc:
        return _empty(inputs, base_currency, window, confidence_pct, str(exc), warnings)

    market_value = inputs.covered_value
    if result.samples < window:
        warnings.append(
            f"共同交易日 {result.samples} 个，少于请求的 {window} 个，已按可用样本计算。"
        )
    if result.var_return_pct >= 0:
        warnings.append("样本内该置信度分位数仍为正收益，VaR 不构成损失估计。")
    if inputs.excluded:
        warnings.append(
            f"{len(inputs.excluded)} 只持仓未纳入计算，覆盖权重 {inputs.coverage_pct}%，"
            "未覆盖部分的损失风险未计入本次估计。"
        )

    var_loss = -result.var_return_pct / Decimal(100) * market_value
    cvar_loss = -result.cvar_return_pct / Decimal(100) * market_value

    return StressTestResponse(
        base_currency=base_currency,
        checked_at=inputs.valuation.checked_at,
        status="partial" if inputs.excluded else "ok",
        window=StressWindow(
            requested_bars=window,
            samples=result.samples,
            from_date=result.from_date,
            to_date=result.to_date,
            min_required_samples=engine.MIN_SAMPLES,
        ),
        confidence_pct=fmt_pct(result.confidence_pct),
        market_value=fmt_amount_2(market_value),
        coverage_weight_pct=inputs.coverage_pct,
        var=VarEstimate(
            confidence_pct=fmt_pct(result.confidence_pct),
            var_return_pct=fmt_pct(result.var_return_pct),
            var_loss_amount=fmt_amount_2(var_loss),
            cvar_return_pct=fmt_pct(result.cvar_return_pct),
            cvar_loss_amount=fmt_amount_2(cvar_loss),
            tail_days=result.tail_days,
            worst_return_pct=fmt_pct(result.worst_return_pct),
            worst_date=result.worst_date,
        ),
        scenarios=[
            StressScenarioImpact(
                key=item.key,
                label=item.label,
                description=item.description,
                shock_pct=fmt_pct(item.shock_pct),
                impact_amount=fmt_amount_2(item.amount),
                impact_pct_of_market_value=fmt_pct(item.pct_of_market_value),
            )
            for item in result.scenarios
        ],
        warnings=[*ALWAYS_WARNINGS, *warnings],
    )
