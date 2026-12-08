"""资产分析应用服务：编排 portfolio 公开用例输出多维分析与风险指标。"""

from __future__ import annotations

from decimal import Decimal, localcontext

from sqlalchemy.ext.asyncio import AsyncSession

from cross_market.modules.analytics.application.calculations import (
    compute_allocations,
    compute_drawdown,
    fmt_pct,
)
from cross_market.modules.analytics.application.schemas import (
    AnalyticsOverviewResponse,
    Currency,
    NavTrendPoint,
)
from cross_market.modules.portfolio.application import consolidated, snapshots, summary
from cross_market.modules.portfolio.application.schemas import PortfolioSummary


async def get_overview(
    session: AsyncSession,
    quote_service,
    base_currency: Currency = "CNY",
    snapshot_limit: int = 60,
) -> AnalyticsOverviewResponse:
    """只读聚合接口：零写入、零外部网络请求，全部基于账本事实 + 缓存快照 + 冻结观察快照。"""
    valuation = await consolidated.value_portfolio(
        session, quote_service, base_currency=base_currency
    )
    native_summaries: dict[str, PortfolioSummary] = {}
    for acc in valuation.accounts:
        raw = await summary.summary(session, acc.account_id)
        native_summaries[acc.account_id] = PortfolioSummary.model_validate(raw)

    page = await snapshots.list_snapshots(
        session, base_currency=base_currency, page=1, page_size=max(1, min(snapshot_limit, 100))
    )
    # 列表按倒序返回，分析趋势按时间升序排列。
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

    (
        by_currency,
        by_market,
        by_account,
        top_positions,
        hhi_index,
        top_holding_pct,
        returns,
    ) = compute_allocations(valuation, native_summaries)
    drawdown = compute_drawdown(trend)

    with localcontext() as ctx:
        ctx.prec = 80
        denom = Decimal(valuation.net_asset_value or valuation.known_net_asset_value)
        mv = Decimal(valuation.market_value or valuation.known_market_value)
        cash = Decimal(valuation.cash_balance or valuation.known_cash_balance)
        position_ratio = fmt_pct(mv / denom * Decimal(100)) if denom > 0 else None
        cash_ratio = fmt_pct(cash / denom * Decimal(100)) if denom > 0 else None

    total_positions = sum(acc.total_positions for acc in valuation.accounts)
    warnings = list(valuation.warnings)
    if page.total > len(page.items):
        warnings.append(
            f"回撤与净值曲线仅扫描最近 {len(page.items)} 条观察快照；更早历史未纳入本次统计。"
        )
    if not any("观察" in item for item in warnings):
        warnings.append("分析统计基于当前异步观察估值与已冻结观察快照，非正式日终业绩归因")

    return AnalyticsOverviewResponse(
        base_currency=valuation.base_currency,
        checked_at=valuation.checked_at,
        complete=valuation.complete,
        net_asset_value=valuation.net_asset_value,
        known_net_asset_value=valuation.known_net_asset_value,
        cash_balance=valuation.cash_balance,
        known_cash_balance=valuation.known_cash_balance,
        market_value=valuation.market_value,
        known_market_value=valuation.known_market_value,
        position_ratio_pct=position_ratio,
        cash_ratio_pct=cash_ratio,
        total_accounts=valuation.total_accounts,
        valued_accounts=valuation.valued_accounts,
        total_positions=total_positions,
        hhi_index=hhi_index,
        top_holding_pct=top_holding_pct,
        returns=returns,
        by_currency=by_currency,
        by_market=by_market,
        by_account=by_account,
        top_positions=top_positions,
        nav_trend=trend,
        drawdown=drawdown,
        warnings=warnings,
    )
