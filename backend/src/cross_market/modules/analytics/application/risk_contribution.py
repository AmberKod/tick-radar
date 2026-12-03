"""波动率与风险贡献编排：当前估值 → 各标的日线 → 纯函数引擎 → 契约。

三条硬约束：

1. 只读：账本 + 缓存报价 + 历史日线，零写入；
2. 单标的取数失败**不拖垮整体**，降级为 `partial` 并写明原因与覆盖权重；
3. 证据不足（共同交易日不够、权重为零）返回 `unavailable`，不给编造的数字。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext

from sqlalchemy.ext.asyncio import AsyncSession

from cross_market.modules.analytics.application.risk_contribution_schemas import (
    RiskContributionHolding,
    RiskContributionPortfolio,
    RiskContributionResponse,
    RiskContributionWindow,
)
from cross_market.modules.analytics.application.schemas import Currency
from cross_market.modules.analytics.domain import risk_contribution as engine
from cross_market.modules.portfolio.application import consolidated

ADJUSTMENT_LABELS = {"raw": "不复权", "qfq": "前复权", "hfq": "后复权"}
DEFAULT_ADJUSTMENT = "qfq"

ALWAYS_WARNINGS = (
    "收益率为各自原币口径，汇率波动风险未计入；跨币种持仓的协方差会因此偏低。",
    "波动率与风险贡献是历史收盘价的统计估计，不构成风险预测、择时信号或仓位建议。",
)


@dataclass(slots=True)
class _Holding:
    symbol: str
    name: str
    currency: str
    base_value: Decimal | None
    excluded_reason: str | None = None


def _aggregate(valuation) -> list[_Holding]:
    """按标的聚合基准币种市值；同一标的跨账户合并，缺汇率单独标记。"""
    merged: dict[str, _Holding] = {}
    for account in valuation.accounts:
        rate_raw = account.fx_rate_to_base
        rate = None if rate_raw is None else Decimal(rate_raw)
        for position in account.positions:
            item = merged.get(position.symbol)
            if item is None:
                item = _Holding(
                    symbol=position.symbol,
                    name=position.name,
                    currency=position.currency,
                    base_value=Decimal(0),
                )
                merged[position.symbol] = item
            if position.market_value is None:
                item.excluded_reason = "缺有效报价，市值不可用"
                item.base_value = None
                continue
            if rate is None:
                item.excluded_reason = "账户缺少基准币种汇率，市值无法折算"
                item.base_value = None
                continue
            if item.base_value is None:
                # 已有账户不可折算，保持不可折算状态，不拿部分市值冒充全量。
                continue
            with localcontext() as ctx:
                ctx.prec = 50
                item.base_value += Decimal(position.market_value) * rate
    return list(merged.values())


def _weight_pct(value: Decimal | None, total: Decimal) -> str | None:
    if value is None or total <= 0:
        return None
    with localcontext() as ctx:
        ctx.prec = 50
        return engine.fmt_pct(value / total * Decimal(100))


def _short_error(exc: Exception) -> str:
    text = str(exc).strip() or exc.__class__.__name__
    return text if len(text) <= 60 else f"{text[:57]}…"


def _series_of(data, symbol: str) -> engine.PriceSeries:
    points: list[tuple[date, Decimal]] = []
    for bar in data.bars:
        points.append((bar.date, Decimal(bar.close)))
    if not points:
        raise ValueError("历史日线为空")
    return engine.PriceSeries(symbol=symbol, points=tuple(points))


async def _fetch(history_service, symbol: str, limit: int, adjustment: str):
    """取日线；请求复权失败时回退不复权，并返回实际口径。"""
    try:
        return await history_service.get_history(symbol, limit, adjustment), adjustment
    except Exception:  # noqa: BLE001 - 复权口径不可用时按不复权重试
        if adjustment == "raw":
            raise
    return await history_service.get_history(symbol, limit, "raw"), "raw"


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
    adjustment: str = DEFAULT_ADJUSTMENT,
) -> RiskContributionResponse:
    valuation = await consolidated.value_portfolio(
        session, quote_service, base_currency=base_currency
    )
    holdings = _aggregate(valuation)
    warnings = list(valuation.warnings)

    if not holdings:
        return _empty(
            valuation,
            base_currency,
            window,
            "当前没有持仓，无法计算波动率与风险贡献",
            warnings=warnings,
        )

    total_value = sum((item.base_value for item in holdings if item.base_value), Decimal(0))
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
    series: dict[str, engine.PriceSeries] = {}
    weights: dict[str, Decimal] = {}
    meta: dict[str, tuple[str | None, str | None]] = {}
    excluded: dict[str, str] = {}

    for item in holdings:
        if item.base_value is None or item.base_value <= 0:
            excluded[item.symbol] = item.excluded_reason or "市值不可用"
            continue
        try:
            data, used = await _fetch(history_service, item.symbol, window + 1, adjustment)
            parsed = _series_of(data, item.symbol)
        except Exception as exc:  # noqa: BLE001 - 单标的失败降级为 partial
            excluded[item.symbol] = f"历史日线不可用：{_short_error(exc)}"
            continue
        series[item.symbol] = parsed
        weights[item.symbol] = item.base_value
        meta[item.symbol] = (getattr(data, "source", None), used)
        if used != adjustment:
            warnings.append(
                f"{item.symbol} 的{ADJUSTMENT_LABELS.get(adjustment, adjustment)}日线不可用，"
                f"已回退{ADJUSTMENT_LABELS[used]}口径。"
            )

    covered_value = sum(weights.values(), Decimal(0))
    coverage_pct = _weight_pct(covered_value, total_value)
    covered_symbols = set(series)

    def row(item: _Holding, *, included: bool, **kwargs) -> RiskContributionHolding:
        return RiskContributionHolding(
            symbol=item.symbol,
            name=item.name,
            currency=item.currency,
            weight_pct=_weight_pct(item.base_value, total_value),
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
                annualized_volatility_pct=engine.fmt_pct(holding.annualized_sigma_pct),
                beta=None if holding.beta is None else engine.fmt_ratio(holding.beta),
                risk_contribution_pct=(
                    None
                    if holding.contribution_pct is None
                    else engine.fmt_pct(holding.contribution_pct)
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
            annualized_volatility_pct=engine.fmt_pct(result.annualized_sigma_pct),
            weighted_average_volatility_pct=engine.fmt_pct(result.weighted_average_sigma_pct),
            diversification_ratio=(
                None
                if result.diversification_ratio is None
                else engine.fmt_ratio(result.diversification_ratio)
            ),
            coverage_weight_pct=coverage_pct,
            holdings_total=len(holdings),
            holdings_included=len(included_rows),
        ),
        holdings=[*included_rows, *excluded_rows],
        warnings=[*ALWAYS_WARNINGS, *warnings],
    )
