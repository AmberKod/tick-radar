"""只基于完整观察快照计算组合收益；不从不完整估值推造回报。"""

from __future__ import annotations

import math
from datetime import datetime
from decimal import Decimal, DecimalException, localcontext

from cross_market.modules.portfolio.application.consolidated_schemas import Currency
from cross_market.modules.portfolio.application.snapshot_schemas import ObservationSnapshot

D = Decimal


def _nav(snapshot: ObservationSnapshot) -> Decimal:
    value = snapshot.valuation.net_asset_value
    if value is None:
        raise ValueError("完整快照缺少净资产")
    result = D(value)
    if not result.is_finite() or result <= 0:
        raise ValueError("净资产必须为正数才能计算回报")
    return result


def _year_fraction(start: datetime, end: datetime) -> float:
    return (end - start).total_seconds() / 86400 / 365.0


def _xirr(flows: list[tuple[datetime, Decimal]]) -> tuple[float | None, str | None]:
    # Net simultaneous investor flows BEFORE checking signs; deposits are negative.
    grouped: dict[datetime, Decimal] = {}
    with localcontext() as context:
        context.prec = 80
        for moment, amount in flows:
            if not amount.is_finite():
                return None, "INVALID_CASH_FLOW"
            grouped[moment] = grouped.get(moment, D(0)) + amount
    ordered = sorted((moment, amount) for moment, amount in grouped.items() if amount)
    if len(ordered) < 2:
        return None, "INSUFFICIENT_CASH_FLOW_SIGNS"
    signs = [amount > 0 for _, amount in ordered]
    changes = sum(a != b for a, b in zip(signs, signs[1:], strict=False))
    if changes == 0:
        return None, "INSUFFICIENT_CASH_FLOW_SIGNS"
    if changes > 1:
        # Sampling a grid cannot prove uniqueness (tangent or nearby roots may be missed).
        return None, "NON_CONVENTIONAL_CASH_FLOWS"
    origin = ordered[0][0]
    terms = [
        (math.log(abs(float(amount))), _year_fraction(origin, moment), amount > 0)
        for moment, amount in ordered
    ]

    def objective(log_rate):
        exponents = [log_amount - log_rate * years for log_amount, years, _ in terms]
        scale = max(exponents)
        return math.fsum(
            (1 if positive else -1) * math.exp(exponent - scale)
            for exponent, (_, _, positive) in zip(exponents, terms, strict=True)
        )

    # Bounded annualized rate, ACT/365 including fractional days. Log scaling avoids
    # underflow/overflow even across long periods and very differently sized flows.
    left, right = -10.0, 13.8
    f_left, f_right = objective(left), objective(right)
    if f_left * f_right > 0:
        return None, "XIRR_ROOT_NOT_FOUND"
    if objective(0.0) == 0:
        return 0.0, None
    for _ in range(180):
        middle = (left + right) / 2
        f_middle = objective(middle)
        if f_middle == 0 or right - left < 1e-13:
            return math.expm1(middle), None
        if (f_left < 0) != (f_middle < 0):
            right = middle
        else:
            left, f_left = middle, f_middle
    return math.expm1((left + right) / 2), None


def _period_return(previous: ObservationSnapshot, current: ObservationSnapshot):
    comparison = current.comparison
    if comparison.status != "COMPARABLE":
        return None, comparison.status
    if comparison.previous_snapshot_id != previous.id:
        return None, "SNAPSHOT_GAP"
    if current.generated_at <= previous.generated_at:
        return None, "INVALID_TIME_ORDER"
    if not previous.valuation.complete or not current.valuation.complete:
        return None, "INCOMPLETE_VALUATION"
    if any(flow.base_amount is None or flow.fx_basis == "MISSING" for flow in comparison.flows):
        return None, "MISSING_FLOW_FX"
    if comparison.interval_pnl is None:
        return None, "INTERVAL_PNL_MISSING"
    if comparison.flows:
        # Endpoint valuations cannot correctly weight external flows by their intra-period timing.
        return None, "EXTERNAL_FLOW_REQUIRES_INTERMEDIATE_VALUATION"
    try:
        start_value, end_value = _nav(previous), _nav(current)
        with localcontext() as context:
            context.prec = 60
            value = end_value / start_value - D(1)
        if not value.is_finite() or value <= D(-1):
            return None, "RETURN_OUT_OF_RANGE"
        return value, None
    except (ValueError, DecimalException):
        return None, "INVALID_NAV"


def analyze_returns(snapshots: list[ObservationSnapshot], base_currency: Currency):
    ordered = sorted(snapshots, key=lambda item: (item.generated_at, item.id))
    if not ordered:
        return {
            "base_currency": base_currency,
            "snapshot_count": 0,
            "twr_status": "NO_SNAPSHOTS",
            "twr_cumulative": None,
            "mwr_status": "NO_SNAPSHOTS",
            "mwr_annualized": None,
            "periods": [],
            "warnings": ["尚无观察快照；不计算或推测组合收益。"],
        }

    periods = []
    linked: list[tuple[ObservationSnapshot, ObservationSnapshot]] = []
    valid_twr_factors: list[Decimal] = []
    twr_broken = False
    for previous, current in zip(ordered, ordered[1:], strict=False):
        period_return, reason = _period_return(previous, current)
        periods.append(
            {
                "from_snapshot_id": previous.id,
                "to_snapshot_id": current.id,
                "from_time": previous.generated_at,
                "to_time": current.generated_at,
                "interval_pnl": current.comparison.interval_pnl
                if current.comparison.status == "COMPARABLE"
                else None,
                "external_net_flow": current.comparison.external_net_flow
                if current.comparison.status == "COMPARABLE"
                else None,
                "return_rate": None if period_return is None else str(period_return),
                "status": "TWR_COMPUTABLE" if period_return is not None else reason,
            }
        )
        if period_return is None:
            twr_broken = True
        else:
            valid_twr_factors.append(D(1) + period_return)
        if (
            current.comparison.status == "COMPARABLE"
            and current.comparison.previous_snapshot_id == previous.id
            and current.generated_at > previous.generated_at
            and previous.valuation.complete
            and current.valuation.complete
            and current.comparison.interval_pnl is not None
            and all(
                flow.base_amount is not None and flow.fx_basis != "MISSING"
                for flow in current.comparison.flows
            )
        ):
            linked.append((previous, current))

    twr_cumulative = None
    twr_status = "INSUFFICIENT_SNAPSHOTS"
    if valid_twr_factors:
        with localcontext() as context:
            context.prec = 60
            product = D(1)
            for factor in valid_twr_factors:
                product *= factor
        if not twr_broken and len(valid_twr_factors) == len(ordered) - 1:
            twr_cumulative = str(product - D(1))
            twr_status = "AVAILABLE"
        else:
            twr_status = "PARTIAL_COVERAGE"
    elif len(ordered) > 1:
        twr_status = "NO_EXACT_TWR_PERIODS"

    mwr_value = None
    mwr_status = "NO_CONTIGUOUS_COMPARABLE_PERIOD"
    mwr_from = mwr_to = None
    # Use only a continuous, complete segment. Invalid gaps are not bridged.
    segment: list[tuple[ObservationSnapshot, ObservationSnapshot]] = []
    best_segment: list[tuple[ObservationSnapshot, ObservationSnapshot]] = []
    for pair in linked:
        if segment and pair[0].id != segment[-1][1].id:
            if len(segment) > len(best_segment):
                best_segment = segment
            segment = []
        segment.append(pair)
    if len(segment) > len(best_segment):
        best_segment = segment
    if best_segment:
        first, last = best_segment[0][0], best_segment[-1][1]
        try:
            cash_flows: list[tuple[datetime, Decimal]] = [(first.generated_at, -_nav(first))]
            for _, current in best_segment:
                for flow in current.comparison.flows:
                    # From the investor perspective, a portfolio contribution is negative cash flow.
                    cash_flows.append((flow.occurred_at, -D(flow.base_amount)))
            cash_flows.append((last.generated_at, _nav(last)))
            mwr_value, root_error = _xirr(cash_flows)
            mwr_from, mwr_to = first.generated_at, last.generated_at
            mwr_status = (
                "AVAILABLE" if mwr_value is not None else (root_error or "XIRR_UNAVAILABLE")
            )
        except (ValueError, DecimalException, OverflowError):
            mwr_status = "INVALID_NAV_OR_CASH_FLOW"
    elif len(ordered) == 1:
        mwr_status = "INSUFFICIENT_SNAPSHOTS"

    warnings = [
        "收益仅基于完整手工观察快照；不完整估值、账本修订、缺少资金流汇率及非连续快照不会被跨越。",
        "端点快照无法按资金流发生时点精确切段：TWR只在无外部入出金的可比区间计算；有外部现金流的区间标为不可精确计算。",
        "MWR为最长连续可比快照链的年化XIRR，现金流使用区间内冻结的基准币折算金额；观察频率不均匀，不能解读为日频/官方业绩。",
    ]
    return {
        "base_currency": base_currency,
        "snapshot_count": len(ordered),
        "twr_status": twr_status,
        "twr_cumulative": twr_cumulative,
        "mwr_status": mwr_status,
        "mwr_annualized": None if mwr_value is None else format(D(str(mwr_value)), "f"),
        "mwr_from": mwr_from,
        "mwr_to": mwr_to,
        "periods": periods,
        "warnings": warnings,
    }


async def portfolio_returns(session, base_currency: Currency):
    from cross_market.modules.portfolio.application.snapshots import list_snapshot_payloads

    items = await list_snapshot_payloads(session, base_currency, limit=61)
    truncated = len(items) > 60
    result = analyze_returns(items[:60], base_currency)
    if truncated:
        result["warnings"].append("仅扫描最近60个快照；更早的历史区间不在本次收益覆盖中。")
    return result
