"""组合风险与暴露编排：只读账本事实 + 缓存报价 + 冻结观察快照，零写入、零外部请求。

旗标判定全部是确定性阈值，不引入 LLM 或主观评分；缺证据时返回 `unavailable`。
行业集中度本期恒为 `unavailable`：系统未接入行业分类数据源，不做推断。
"""

from __future__ import annotations

from decimal import Decimal, localcontext

from sqlalchemy.ext.asyncio import AsyncSession

from cross_market.modules.analytics.application.calculations import (
    CONCENTRATION_THRESHOLD_PCT,
    compute_allocations,
    compute_drawdown,
    fmt_pct,
)
from cross_market.modules.analytics.application.risk_schemas import (
    PortfolioRiskResponse,
    RiskCoverage,
    RiskFlag,
)
from cross_market.modules.analytics.application.schemas import Currency, NavTrendPoint
from cross_market.modules.portfolio.application import consolidated, snapshots, summary
from cross_market.modules.portfolio.application.schemas import PortfolioSummary

# 与 overview 的 35% 集中度提醒同源，另设 25% 预警档用于提前提示。
CONCENTRATION_WATCH_PCT = Decimal("25.00")
DRAWDOWN_ALERT_PCT = Decimal("15.00")
DRAWDOWN_WATCH_PCT = Decimal("8.00")
# 观察口径的持仓亏损率阈值；本系统不设置止损价，不构成止损指令。
LOSS_ALERT_PCT = Decimal("-10.00")
LOSS_WATCH_PCT = Decimal("-5.00")
INVALID_QUOTE_STATUS = {"UNAVAILABLE", "INVALID"}


def compute_price_coverage(valuation) -> RiskCoverage:
    """统计持仓价格覆盖；同一持仓只计一次，缺价优先于过期。"""
    total = priced = missing = stale = 0
    for account in valuation.accounts:
        for position in account.positions:
            total += 1
            quote = position.quote
            if (
                position.price is None
                or quote is None
                or quote.quality_status in INVALID_QUOTE_STATUS
            ):
                missing += 1
                continue
            priced += 1
            if quote.quality_status == "STALE":
                stale += 1
    return RiskCoverage(
        total_positions=total,
        priced_positions=priced,
        missing_price=missing,
        stale_price=stale,
    )


def worst_unrealized_pct(valuation) -> tuple[Decimal | None, str | None]:
    """返回观察口径下亏损率最大的持仓（相对总成本），缺价或零成本持仓跳过。"""
    worst: Decimal | None = None
    worst_symbol: str | None = None
    for account in valuation.accounts:
        for position in account.positions:
            if position.unrealized_pnl is None or position.price is None:
                continue
            cost = Decimal(position.total_cost)
            if cost <= 0:
                continue
            with localcontext() as ctx:
                ctx.prec = 80
                pct = Decimal(position.unrealized_pnl) / cost * Decimal(100)
            if worst is None or pct < worst:
                worst, worst_symbol = pct, position.symbol
    return worst, worst_symbol


def _concentration_flag(top_holding_pct: str | None) -> RiskFlag:
    if top_holding_pct is None:
        return RiskFlag(
            key="position_concentration",
            label="个股集中度",
            status="unavailable",
            detail="没有可用的持仓市值估值，无法计算集中度",
        )
    pct = Decimal(top_holding_pct)
    metrics = {"top_holding_pct": top_holding_pct}
    if pct >= CONCENTRATION_THRESHOLD_PCT:
        return RiskFlag(
            key="position_concentration",
            label="个股集中度",
            status="alert",
            detail=(
                f"第一大持仓占比 {top_holding_pct}%，达到 {CONCENTRATION_THRESHOLD_PCT}% 集中度阈值"
            ),
            metrics=metrics,
        )
    if pct >= CONCENTRATION_WATCH_PCT:
        return RiskFlag(
            key="position_concentration",
            label="个股集中度",
            status="watch",
            detail=f"第一大持仓占比 {top_holding_pct}%，接近 {CONCENTRATION_THRESHOLD_PCT}% 阈值",
            metrics=metrics,
        )
    return RiskFlag(
        key="position_concentration",
        label="个股集中度",
        status="ok",
        detail=f"第一大持仓占比 {top_holding_pct}%，低于 {CONCENTRATION_WATCH_PCT}% 预警档",
        metrics=metrics,
    )


def _drawdown_flag(drawdown) -> RiskFlag:
    if (
        drawdown.max_drawdown_pct is None
        or getattr(drawdown, "recovery_status", None) == "DATA_GAP"
        or getattr(drawdown, "excluded_intervals", 0) > 0
    ):
        if (
            getattr(drawdown, "recovery_status", None) == "DATA_GAP"
            or getattr(drawdown, "excluded_intervals", 0) > 0
        ):
            observed = (
                f"可用连续区间观察到最大回撤 {drawdown.max_drawdown_pct}%，"
                if drawdown.max_drawdown_pct is not None
                else ""
            )
            detail = (
                f"{observed}但快照链存在覆盖缺口，不能把它判为完整组合风险；"
                f"完整快照 {drawdown.complete_snapshot_count} 个，"
                f"排除区间 {getattr(drawdown, 'excluded_intervals', 0)} 个"
            )
        else:
            detail = (
                f"完整冻结观察快照 {drawdown.complete_snapshot_count} 个，"
                "不足 2 个可比快照无法计算回撤"
            )
        return RiskFlag(
            key="drawdown",
            label="组合回撤",
            status="unavailable",
            detail=detail,
            metrics={"max_drawdown_pct": drawdown.max_drawdown_pct}
            if drawdown.max_drawdown_pct
            else {},
        )
    value = Decimal(drawdown.max_drawdown_pct)
    metrics = {"max_drawdown_pct": drawdown.max_drawdown_pct}
    if value >= DRAWDOWN_ALERT_PCT:
        return RiskFlag(
            key="drawdown",
            label="组合回撤",
            status="alert",
            detail=(
                f"冻结观察快照最大回撤 {drawdown.max_drawdown_pct}%，"
                f"达到 {DRAWDOWN_ALERT_PCT}% 阈值"
            ),
            metrics=metrics,
        )
    if value >= DRAWDOWN_WATCH_PCT:
        return RiskFlag(
            key="drawdown",
            label="组合回撤",
            status="watch",
            detail=(
                f"冻结观察快照最大回撤 {drawdown.max_drawdown_pct}%，"
                f"接近 {DRAWDOWN_ALERT_PCT}% 阈值"
            ),
            metrics=metrics,
        )
    return RiskFlag(
        key="drawdown",
        label="组合回撤",
        status="ok",
        detail=(
            f"冻结观察快照最大回撤 {drawdown.max_drawdown_pct}%，低于 {DRAWDOWN_WATCH_PCT}% 预警档"
        ),
        metrics=metrics,
    )


def _stop_loss_flag(worst_pct: Decimal | None, worst_symbol: str | None) -> RiskFlag:
    if worst_pct is None:
        return RiskFlag(
            key="stop_loss",
            label="持仓亏损",
            status="unavailable",
            detail="没有同时具备成本与有效报价的持仓，无法计算观察亏损率",
        )
    text = fmt_pct(worst_pct)
    metrics = {"worst_unrealized_pct": text}
    if worst_symbol:
        metrics["worst_symbol"] = worst_symbol
    suffix = "（观察口径，本系统不设置止损价，不构成止损指令）"
    if worst_pct <= LOSS_ALERT_PCT:
        return RiskFlag(
            key="stop_loss",
            label="持仓亏损",
            status="alert",
            detail=(
                f"最差持仓 {worst_symbol or ''} 观察亏损率 {text}%，"
                f"达到 {LOSS_ALERT_PCT}% 阈值{suffix}"
            ),
            metrics=metrics,
        )
    if worst_pct <= LOSS_WATCH_PCT:
        return RiskFlag(
            key="stop_loss",
            label="持仓亏损",
            status="watch",
            detail=(
                f"最差持仓 {worst_symbol or ''} 观察亏损率 {text}%，"
                f"接近 {LOSS_ALERT_PCT}% 阈值{suffix}"
            ),
            metrics=metrics,
        )
    return RiskFlag(
        key="stop_loss",
        label="持仓亏损",
        status="ok",
        detail=(
            f"最差持仓 {worst_symbol or ''} 观察亏损率 {text}%，"
            f"高于 {LOSS_WATCH_PCT}% 预警档{suffix}"
        ),
        metrics=metrics,
    )


def _price_quality_flag(coverage: RiskCoverage) -> RiskFlag:
    metrics = {
        "total_positions": str(coverage.total_positions),
        "missing_price": str(coverage.missing_price),
        "stale_price": str(coverage.stale_price),
    }
    if coverage.total_positions == 0:
        return RiskFlag(
            key="price_quality",
            label="价格质量",
            status="ok",
            detail="当前没有持仓，无价格质量问题",
            metrics=metrics,
        )
    if coverage.missing_price:
        return RiskFlag(
            key="price_quality",
            label="价格质量",
            status="alert",
            detail=f"{coverage.missing_price} 只持仓缺价或报价无效，估值不完整",
            metrics=metrics,
        )
    if coverage.stale_price:
        return RiskFlag(
            key="price_quality",
            label="价格质量",
            status="watch",
            detail=f"{coverage.stale_price} 只持仓价格过期，估值可能滞后",
            metrics=metrics,
        )
    return RiskFlag(
        key="price_quality",
        label="价格质量",
        status="ok",
        detail=f"{coverage.priced_positions} 只持仓价格可用",
        metrics=metrics,
    )


def build_risk_flags(
    top_holding_pct: str | None,
    drawdown,
    coverage: RiskCoverage,
    worst_pct: Decimal | None,
    worst_symbol: str | None,
) -> list[RiskFlag]:
    return [
        _concentration_flag(top_holding_pct),
        RiskFlag(
            key="sector_concentration",
            label="行业集中度",
            status="unavailable",
            detail="系统未接入行业分类数据源，不做行业集中度推断",
        ),
        _drawdown_flag(drawdown),
        _stop_loss_flag(worst_pct, worst_symbol),
        _price_quality_flag(coverage),
    ]


async def get_risk(
    session: AsyncSession,
    quote_service,
    base_currency: Currency = "CNY",
    snapshot_limit: int = 60,
) -> PortfolioRiskResponse:
    """组合风险与暴露只读聚合。"""
    valuation = await consolidated.value_portfolio(
        session, quote_service, base_currency=base_currency
    )
    native_summaries: dict[str, PortfolioSummary] = {}
    for account in valuation.accounts:
        raw = await summary.summary(session, account.account_id)
        native_summaries[account.account_id] = PortfolioSummary.model_validate(raw)

    by_currency, by_market, _by_account, _top, _hhi, top_holding_pct, _returns = (
        compute_allocations(valuation, native_summaries)
    )

    page = await snapshots.list_snapshots(
        session,
        base_currency=base_currency,
        page=1,
        page_size=max(2, min(snapshot_limit, 100)),
    )
    trend = [
        NavTrendPoint(
            snapshot_id=item.id,
            generated_at=item.generated_at,
            complete=item.complete,
            net_asset_value=item.net_asset_value,
            known_net_asset_value=item.known_net_asset_value,
            interval_pnl=item.interval_pnl,
            external_net_flow=item.external_net_flow,
            previous_snapshot_id=item.previous_snapshot_id,
            external_flow_count=item.external_flow_count,
            comparison_status=item.comparison_status,
        )
        for item in reversed(page.items)
    ]
    drawdown = compute_drawdown(trend)

    coverage = compute_price_coverage(valuation)
    worst_pct, worst_symbol = worst_unrealized_pct(valuation)
    flags = build_risk_flags(top_holding_pct, drawdown, coverage, worst_pct, worst_symbol)

    warnings = list(valuation.warnings)
    if page.total > len(page.items):
        warnings.append(
            f"回撤旗标仅扫描最近 {len(page.items)} 条观察快照；更早历史未纳入本次统计。"
        )
    if coverage.missing_price:
        warnings.append(f"{coverage.missing_price} 只持仓缺价，市值与暴露按已知部分计算")
    return PortfolioRiskResponse(
        base_currency=valuation.base_currency,
        checked_at=valuation.checked_at,
        complete=valuation.complete,
        flags=flags,
        by_market=by_market,
        by_currency=by_currency,
        coverage=coverage,
        warnings=warnings,
    )
