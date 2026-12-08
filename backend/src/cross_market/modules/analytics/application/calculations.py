"""纯 Decimal 资产分析计算函数：零 I/O，可独立单元测试。"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, DecimalException, localcontext

from cross_market.modules.analytics.application.schemas import (
    AllocationBucket,
    DrawdownPoint,
    DrawdownSummary,
    NavTrendPoint,
    PositionConcentrationItem,
    ReturnBreakdown,
)
from cross_market.modules.analytics.domain.formatting import MONEY_Q, fmt_money, fmt_pct

CONCENTRATION_THRESHOLD_PCT = Decimal("35.00")

MARKET_LABELS = {
    "CN": "A股 (CN)",
    "HK": "港股 (HK)",
    "US": "美股 (US)",
    "CASH": "现金余额",
}
CURRENCY_LABELS = {
    "CNY": "人民币 (CNY)",
    "HKD": "港元 (HKD)",
    "USD": "美元 (USD)",
}


def market_of(symbol: str) -> str:
    prefix = symbol.split(":", 1)[0].upper()
    return prefix if prefix in {"CN", "HK", "US"} else "OTHER"


def convert_with_rate(amount: Decimal, rate: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 80
        return (amount * rate).quantize(MONEY_Q, rounding=ROUND_HALF_UP)


def compute_allocations(
    valuation,
    native_summaries: dict,
) -> tuple[
    list[AllocationBucket],
    list[AllocationBucket],
    list[AllocationBucket],
    list[PositionConcentrationItem],
    str | None,
    str | None,
    ReturnBreakdown,
]:
    """基于统一估值与原币账本摘要计算多维占比、单票集中度、HHI 与观察回报拆解。"""
    with localcontext() as ctx:
        ctx.prec = 80
        denom = Decimal(valuation.net_asset_value or valuation.known_net_asset_value)
        has_denom = denom > 0

        currency_totals: dict[str, Decimal] = {}
        market_totals: dict[str, Decimal] = {}
        account_totals: list[tuple[str, str, Decimal]] = []
        position_map: dict[str, dict] = {}

        known_unrealized = Decimal(0)
        known_realized = Decimal(0)
        known_dividend = Decimal(0)
        known_fees = Decimal(0)
        returns_complete = valuation.complete
        return_warnings: list[str] = []

        for acc in valuation.accounts:
            rate_str = acc.fx_rate_to_base
            rate = Decimal(rate_str) if rate_str is not None else None
            acc_base_nav_str = acc.base_net_asset_value
            if acc_base_nav_str is None and acc.base_cash_balance is not None:
                acc_base_nav = Decimal(acc.base_cash_balance) + Decimal(
                    acc.base_known_market_value or "0"
                )
            elif acc_base_nav_str is not None:
                acc_base_nav = Decimal(acc_base_nav_str)
            else:
                acc_base_nav = None

            if acc_base_nav is not None and acc_base_nav > 0:
                currency_totals[acc.currency] = (
                    currency_totals.get(acc.currency, Decimal(0)) + acc_base_nav
                )
                account_totals.append(
                    (acc.account_id, f"{acc.name} ({acc.currency})", acc_base_nav)
                )

            if acc.base_cash_balance is not None:
                cash_val = Decimal(acc.base_cash_balance)
                if cash_val > 0:
                    market_totals["CASH"] = market_totals.get("CASH", Decimal(0)) + cash_val

            native = native_summaries.get(acc.account_id)
            if rate is not None and native is not None:
                known_realized += convert_with_rate(Decimal(native.realized_pnl), rate)
                known_dividend += convert_with_rate(Decimal(native.dividend_income), rate)
                known_fees += convert_with_rate(Decimal(native.standalone_fees), rate)
            elif native is not None and (
                Decimal(native.realized_pnl) != 0
                or Decimal(native.dividend_income) != 0
                or Decimal(native.standalone_fees) != 0
            ):
                returns_complete = False
                return_warnings.append(
                    f"账户 {acc.name} 缺少有效日参考汇率，原币已实现盈亏/分红未折算"
                )

            for pos in acc.positions:
                if Decimal(pos.quantity) <= 0:
                    continue
                if pos.market_value is None or rate is None:
                    returns_complete = False
                    continue
                native_mv = Decimal(pos.market_value)
                base_mv = convert_with_rate(native_mv, rate)
                mkt = market_of(pos.symbol)
                if base_mv > 0:
                    market_totals[mkt] = market_totals.get(mkt, Decimal(0)) + base_mv

                native_unr = Decimal(pos.unrealized_pnl) if pos.unrealized_pnl is not None else None
                base_unr = convert_with_rate(native_unr, rate) if native_unr is not None else None
                if base_unr is not None:
                    known_unrealized += base_unr
                else:
                    returns_complete = False

                bucket = position_map.get(pos.symbol)
                if bucket is None:
                    position_map[pos.symbol] = {
                        "symbol": pos.symbol,
                        "name": pos.name,
                        "market": mkt,
                        "currency": pos.currency,
                        "native_mv": native_mv,
                        "base_mv": base_mv,
                        "native_unr": native_unr,
                        "base_unr": base_unr,
                    }
                else:
                    bucket["native_mv"] += native_mv
                    bucket["base_mv"] += base_mv
                    if bucket["native_unr"] is not None and native_unr is not None:
                        bucket["native_unr"] += native_unr
                    else:
                        bucket["native_unr"] = None
                    if bucket["base_unr"] is not None and base_unr is not None:
                        bucket["base_unr"] += base_unr
                    else:
                        bucket["base_unr"] = None

        def make_buckets(
            items: list[tuple[str, str, Decimal]],
        ) -> list[AllocationBucket]:
            ordered = sorted(items, key=lambda row: row[2], reverse=True)
            out = []
            for key, label, amount in ordered:
                weight = (amount / denom * Decimal(100)) if has_denom else Decimal(0)
                out.append(
                    AllocationBucket(
                        key=key,
                        label=label,
                        amount=fmt_money(amount),
                        weight_pct=fmt_pct(weight),
                    )
                )
            return out

        by_currency = make_buckets(
            [(cur, CURRENCY_LABELS.get(cur, cur), amt) for cur, amt in currency_totals.items()]
        )
        by_market = make_buckets(
            [(mkt, MARKET_LABELS.get(mkt, mkt), amt) for mkt, amt in market_totals.items()]
        )
        by_account = make_buckets(account_totals)

        sorted_positions = sorted(position_map.values(), key=lambda p: p["base_mv"], reverse=True)
        top_positions: list[PositionConcentrationItem] = []
        hhi = Decimal(0)
        for item in sorted_positions:
            weight = (item["base_mv"] / denom * Decimal(100)) if has_denom else Decimal(0)
            hhi += weight * weight
            top_positions.append(
                PositionConcentrationItem(
                    symbol=item["symbol"],
                    name=item["name"],
                    market=item["market"],
                    currency=item["currency"],
                    native_market_value=fmt_money(item["native_mv"]),
                    base_market_value=fmt_money(item["base_mv"]),
                    weight_pct=fmt_pct(weight),
                    native_unrealized_pnl=(
                        fmt_money(item["native_unr"]) if item["native_unr"] is not None else None
                    ),
                    base_unrealized_pnl=(
                        fmt_money(item["base_unr"]) if item["base_unr"] is not None else None
                    ),
                    concentration_warning=weight >= CONCENTRATION_THRESHOLD_PCT,
                )
            )

        hhi_str = fmt_pct(hhi) if top_positions and has_denom else None
        top_pct_str = top_positions[0].weight_pct if top_positions and has_denom else None

        if not valuation.accounts:
            returns_complete = True
        total_obs = (
            fmt_money(known_unrealized + known_realized + known_dividend - known_fees)
            if returns_complete
            else None
        )
        if not returns_complete and not return_warnings:
            return_warnings.append("部分持仓缺少观察报价或有效日参考汇率，总观察回报暂不合并展示")

        returns = ReturnBreakdown(
            complete=returns_complete,
            unrealized_pnl=fmt_money(known_unrealized) if returns_complete else None,
            realized_pnl=fmt_money(known_realized) if returns_complete else None,
            dividend_income=fmt_money(known_dividend) if returns_complete else None,
            standalone_fees=fmt_money(known_fees) if returns_complete else None,
            total_observation_return=total_obs,
            known_unrealized_pnl=fmt_money(known_unrealized),
            known_realized_pnl=fmt_money(known_realized),
            known_dividend_income=fmt_money(known_dividend),
            known_standalone_fees=fmt_money(known_fees),
            warnings=return_warnings,
        )
        return (
            by_currency,
            by_market,
            by_account,
            top_positions,
            hhi_str,
            top_pct_str,
            returns,
        )


def compute_drawdown(points: list[NavTrendPoint]) -> DrawdownSummary:
    """基于相邻完整、无外部流快照构造分段 TWR 指数，计算回撤和恢复状态。"""
    with localcontext() as ctx:
        ctx.prec = 80
        comparable_pnls = [Decimal(pt.interval_pnl) for pt in points if pt.interval_pnl is not None]
        cum_pnl = fmt_money(sum(comparable_pnls, Decimal(0))) if comparable_pnls else None
        complete_pts = [pt for pt in points if pt.complete and pt.net_asset_value is not None]
        segments: list[list[DrawdownPoint]] = []
        segment: list[DrawdownPoint] = []
        excluded_intervals = 0

        for index, point in enumerate(points):
            try:
                nav = Decimal(point.net_asset_value) if point.net_asset_value is not None else None
                valid_point = point.complete and nav is not None and nav.is_finite() and nav > 0
            except (DecimalException, TypeError, ValueError):
                nav = None
                valid_point = False

            linked = index == 0
            if index > 0 and valid_point:
                prior = points[index - 1]
                try:
                    prior_nav = (
                        Decimal(prior.net_asset_value)
                        if prior.net_asset_value is not None
                        else None
                    )
                    no_external_flow = (
                        point.external_flow_count == 0
                        and point.external_net_flow is not None
                        and Decimal(point.external_net_flow).is_finite()
                        and Decimal(point.external_net_flow) == 0
                        and prior_nav is not None
                        and prior_nav.is_finite()
                        and prior_nav > 0
                    )
                except (DecimalException, TypeError, ValueError):
                    no_external_flow = False
                linked = (
                    point.comparison_status == "COMPARABLE"
                    and point.previous_snapshot_id == prior.snapshot_id
                    and point.generated_at > prior.generated_at
                    and point.interval_pnl is not None
                    and no_external_flow
                    and prior.complete
                    and prior.net_asset_value is not None
                )

            if not valid_point:
                if index > 0:
                    excluded_intervals += 1
                if segment:
                    segments.append(segment)
                    segment = []
                continue

            if index == 0 or not linked:
                if segment:
                    segments.append(segment)
                segment = [
                    DrawdownPoint(
                        snapshot_id=point.snapshot_id,
                        generated_at=point.generated_at,
                        segment_id=point.snapshot_id,
                        net_asset_value=fmt_money(nav),
                        normalized_nav="1.00000000",
                        high_water_mark="1.00000000",
                        drawdown_pct="0.00",
                    )
                ]
                if index > 0:
                    excluded_intervals += 1
                continue

            # With no external flows, the chained return telescopes to NAV / segment origin.
            # Use raw NAV for peaks/recovery to avoid rounding a recovered peak below itself.
            origin_nav = Decimal(segment[0].net_asset_value)
            normalized = nav / origin_nav
            peak_nav_so_far = max(Decimal(item.net_asset_value) for item in segment)
            peak_nav_so_far = max(peak_nav_so_far, nav)
            high_water = peak_nav_so_far / origin_nav
            drawdown_pct = (peak_nav_so_far - nav) / peak_nav_so_far * Decimal(100)
            segment.append(
                DrawdownPoint(
                    snapshot_id=point.snapshot_id,
                    generated_at=point.generated_at,
                    segment_id=segment[0].segment_id,
                    net_asset_value=fmt_money(nav),
                    normalized_nav=format(normalized, "f"),
                    high_water_mark=format(high_water, "f"),
                    drawdown_pct=format(
                        drawdown_pct.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP), "f"
                    ),
                )
            )
        if segment:
            segments.append(segment)

        analyzable_segments = [group for group in segments if len(group) >= 2]
        drawdown_points = [point for group in analyzable_segments for point in group]
        all_navs = [
            Decimal(point.net_asset_value)
            for point in complete_pts
            if point.net_asset_value is not None
        ]
        if not drawdown_points:
            return DrawdownSummary(
                snapshot_count=len(points),
                complete_snapshot_count=len(complete_pts),
                min_nav=fmt_money(min(all_navs)) if all_navs else None,
                max_nav=fmt_money(max(all_navs)) if all_navs else None,
                cumulative_interval_pnl=cum_pnl,
                comparable_intervals=len(comparable_pnls),
                recovery_status="DATA_GAP" if excluded_intervals else "INSUFFICIENT",
                excluded_intervals=excluded_intervals,
            )

        max_point = max(drawdown_points, key=lambda item: Decimal(item.drawdown_pct))
        max_dd = Decimal(max_point.drawdown_pct)
        max_group = next(
            group for group in analyzable_segments if group[0].segment_id == max_point.segment_id
        )
        high_water = max(
            Decimal(point.net_asset_value)
            for point in max_group
            if point.generated_at <= max_point.generated_at
        )
        peaks = [
            point
            for point in max_group
            if point.generated_at <= max_point.generated_at
            and Decimal(point.net_asset_value) == high_water
        ]
        peak_point = peaks[-1] if peaks else max_group[0]
        recovery_point = next(
            (
                point
                for point in max_group
                if point.generated_at > max_point.generated_at
                and Decimal(point.net_asset_value) >= high_water
            ),
            None,
        )
        latest_point_is_connected = bool(
            points and analyzable_segments[-1][-1].snapshot_id == points[-1].snapshot_id
        )
        current_drawdown = (
            Decimal(analyzable_segments[-1][-1].drawdown_pct) if latest_point_is_connected else None
        )
        if max_dd == 0:
            recovery_status = "DATA_GAP" if excluded_intervals else "NO_DRAWDOWN"
        elif recovery_point is not None:
            recovery_status = "RECOVERED"
        elif max_group is analyzable_segments[-1] and latest_point_is_connected:
            recovery_status = "UNDERWATER"
        else:
            recovery_status = "DATA_GAP"
        recovery_days = (
            (recovery_point.generated_at - peak_point.generated_at).days if recovery_point else None
        )
        return DrawdownSummary(
            snapshot_count=len(points),
            complete_snapshot_count=len(complete_pts),
            max_drawdown_pct=fmt_pct(max_dd),
            peak_nav=fmt_money(Decimal(peak_point.net_asset_value)),
            trough_nav=fmt_money(Decimal(max_point.net_asset_value)),
            peak_at=peak_point.generated_at,
            trough_at=max_point.generated_at,
            min_nav=fmt_money(min(all_navs)) if all_navs else None,
            max_nav=fmt_money(max(all_navs)) if all_navs else None,
            cumulative_interval_pnl=cum_pnl,
            comparable_intervals=len(comparable_pnls),
            current_drawdown_pct=fmt_pct(current_drawdown)
            if current_drawdown is not None
            else None,
            recovery_status=recovery_status,
            recovery_days=recovery_days,
            included_snapshots=len(drawdown_points),
            excluded_intervals=excluded_intervals,
            recovery_at=recovery_point.generated_at if recovery_point else None,
            points=drawdown_points,
        )
