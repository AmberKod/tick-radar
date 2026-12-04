"""波动率与风险贡献编排：当前估值 → 各标的日线 → 纯函数引擎 → 契约。

三条硬约束：

1. 只读：账本 + 缓存报价 + 历史日线，零写入；
2. 单标的取数失败**不拖垮整体**，降级为 `partial` 并写明原因与覆盖权重；
3. 证据不足（共同交易日不够、权重为零）返回 `unavailable`，不给编造的数字。

取数口径统一走 `risk_common.load_inputs`，与 VaR/压力测试保持同一套持仓与样本。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from cross_market.modules.analytics.application.risk_common import (
    Holding,
    load_inputs,
    weight_pct,
)
from cross_market.modules.analytics.application.risk_contribution_schemas import (
    RiskContributionHolding,
    RiskContributionPortfolio,
    RiskContributionResponse,
    RiskContributionWindow,
)
from cross_market.modules.analytics.application.schemas import Currency
from cross_market.modules.analytics.domain import risk_contribution as engine
from cross_market.modules.analytics.domain.formatting import fmt_pct, fmt_ratio

ALWAYS_WARNINGS = (
    "收益率为各自原币口径，汇率波动风险未计入；跨币种持仓的协方差会因此偏低。",
    "波动率与风险贡献是历史收盘价的统计估计，不构成风险预测、择时信号或仓位建议。",
)


def _empty(
    valuation,
    base_currency: str,
    window: int,
    reason: str,
    holdings: list[RiskContributionHolding] | None = None,
    warnings: list[str] | None = None,
) -> RiskContributionResponse:
    return RiskContributionResponse(
        base_currency=base_currency,
        checked_at=valuation.checked_at,
        status="unavailable",
        reason=reason,
        window=RiskContributionWindow(
            requested_bars=window,
            samples=0,
            min_required_samples=engine.MIN_SAMPLES,
        ),
        portfolio=RiskContributionPortfolio(
            holdings_total=len(holdings or []),
            holdings_included=0,
        ),
        holdings=holdings or [],
        warnings=warnings or [],
    )


async def get_risk_contribution(
    session: AsyncSession,
    quote_service,
    history_service,
    base_currency: Currency = "CNY",
    window: int = 120,
    adjustment: str = "qfq",
) -> RiskContributionResponse:
    inputs = await load_inputs(
        session,
        quote_service,
        history_service,
        base_currency=base_currency,
        window=window,
        adjustment=adjustment,
    )
    valuation = inputs.valuation
    holdings = inputs.holdings
    warnings = inputs.warnings
    total_value = inputs.total_value
    series = inputs.series
    weights = inputs.weights
    meta = inputs.meta
    excluded = inputs.excluded
    coverage_pct = inputs.coverage_pct

    if not holdings:
        return _empty(
            valuation,
            base_currency,
            window,
            "当前没有持仓，无法计算波动率与风险贡献",
            warnings=warnings,
        )

    if total_value <= 0:
        # 有仓但全部缺价或缺汇率：必须把持仓列出来，不能说成「空仓」。
        return _empty(
            valuation,
            base_currency,
            window,
            "持仓均无可用估值（缺有效报价或汇率），无法计算权重",
            holdings=[
                RiskContributionHolding(
                    symbol=item.symbol,
                    name=item.name,
                    currency=item.currency,
                    included=False,
                    excluded_reason=item.excluded_reason or "缺有效报价或汇率",
                )
                for item in holdings
            ],
            warnings=warnings,
        )

    covered_symbols = set(series)

    def row(item: Holding, *, included: bool, **kwargs) -> RiskContributionHolding:
        return RiskContributionHolding(
            symbol=item.symbol,
            name=item.name,
            currency=item.currency,
            weight_pct=weight_pct(item.base_value, total_value),
            included=included,
            **kwargs,
        )

    if not series:
        return _empty(
            valuation,
            base_currency,
            window,
            "所有持仓都没取到可用的历史日线，无法估计协方差",
            holdings=[
                row(item, included=False, excluded_reason=excluded.get(item.symbol))
                for item in holdings
            ],
            warnings=warnings,
        )

    try:
        result = engine.compute(series, weights)
    except ValueError as exc:
        return _empty(
            valuation,
            base_currency,
            window,
            str(exc),
            holdings=[
                row(item, included=False, excluded_reason=excluded.get(item.symbol, str(exc)))
                for item in holdings
            ],
            warnings=warnings,
        )

    if result.degenerate:
        warnings.append(
            "样本区间内价格几乎无波动，波动率与风险贡献退化为 0，请检查是否停牌或行情异常。"
        )
    if result.samples < window:
        warnings.append(
            f"共同交易日 {result.samples} 个，少于请求的 {window} 个，已按可用样本计算。"
        )
    if len(series) == 1:
        warnings.append("仅 1 只持仓纳入计算，风险贡献恒为 100%，无法体现分散化效果。")
    if len({item.currency for item in holdings if item.symbol in covered_symbols}) > 1:
        warnings.append("纳入计算的持仓涉及多个币种，跨币种相关性未做汇率调整，结果偏保守。")
    if excluded:
        warnings.append(
            f"{len(excluded)} 只持仓未纳入计算，覆盖权重 {coverage_pct}%，"
            "剩余权重未做风险归因，也未均摊到已覆盖标的。"
        )

    by_symbol = {item.symbol: item for item in holdings}
    included_rows = sorted(
        (
            row(
                by_symbol[holding.symbol],
                included=True,
                annualized_volatility_pct=fmt_pct(holding.annualized_sigma_pct),
                beta=None if holding.beta is None else fmt_ratio(holding.beta),
                risk_contribution_pct=(
                    None
                    if holding.contribution_pct is None
                    else fmt_pct(holding.contribution_pct)
                ),
                samples=result.samples,
                data_source=meta[holding.symbol][0],
                adjustment=meta[holding.symbol][1],
            )
            for holding in result.holdings
        ),
        key=lambda item: float(item.risk_contribution_pct or 0),
        reverse=True,
    )
    excluded_rows = [
        row(item, included=False, excluded_reason=reason)
        for item, reason in ((by_symbol[symbol], text) for symbol, text in excluded.items())
    ]

    return RiskContributionResponse(
        base_currency=base_currency,
        checked_at=valuation.checked_at,
        status="partial" if excluded else "ok",
        window=RiskContributionWindow(
            requested_bars=window,
            samples=result.samples,
            from_date=result.from_date,
            to_date=result.to_date,
            min_required_samples=engine.MIN_SAMPLES,
        ),
        portfolio=RiskContributionPortfolio(
            annualized_volatility_pct=fmt_pct(result.annualized_sigma_pct),
            weighted_average_volatility_pct=fmt_pct(result.weighted_average_sigma_pct),
            diversification_ratio=(
                None
                if result.diversification_ratio is None
                else fmt_ratio(result.diversification_ratio)
            ),
            coverage_weight_pct=coverage_pct,
            holdings_total=len(holdings),
            holdings_included=len(included_rows),
        ),
        holdings=[*included_rows, *excluded_rows],
        warnings=[*ALWAYS_WARNINGS, *warnings],
    )
