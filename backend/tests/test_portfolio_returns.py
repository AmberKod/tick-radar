from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from test_portfolio import TOKEN
from test_portfolio import client as client  # noqa: F401

from cross_market.modules.portfolio.application.returns import _xirr, analyze_returns


def snapshot(
    identifier, at, nav, *, status="FIRST_SNAPSHOT", previous=None, flow=(), pnl=None, complete=True
):
    generated = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=at)
    comparison = SimpleNamespace(
        status=status,
        previous_snapshot_id=previous,
        flows=list(flow),
        interval_pnl=None if pnl is None else str(pnl),
        external_net_flow=(
            "0"
            if not flow or any(item.base_amount is None for item in flow)
            else str(sum(Decimal(item.base_amount) for item in flow))
        ),
    )
    valuation = SimpleNamespace(
        complete=complete, net_asset_value=None if nav is None else str(nav)
    )
    return SimpleNamespace(
        id=identifier, generated_at=generated, comparison=comparison, valuation=valuation
    )


def test_exact_twr_available_only_for_consecutive_no_external_flow_periods():
    result = analyze_returns(
        [
            snapshot("s1", 0, 100),
            snapshot("s2", 30, 110, status="COMPARABLE", previous="s1", pnl=10),
            snapshot("s3", 60, 99, status="COMPARABLE", previous="s2", pnl=-11),
        ],
        "CNY",
    )
    assert result["twr_status"] == "AVAILABLE"
    assert Decimal(result["twr_cumulative"]) == Decimal("-0.01")
    assert result["periods"][0]["return_rate"] == "0.1"
    assert result["mwr_status"] == "AVAILABLE"
    assert Decimal(result["mwr_annualized"]) < 0


def test_external_cash_flow_without_intermediate_valuation_does_not_claim_exact_twr():
    flow = SimpleNamespace(
        base_amount="50", occurred_at=datetime(2026, 1, 16, tzinfo=UTC), fx_basis="IDENTITY"
    )
    result = analyze_returns(
        [
            snapshot("s1", 0, 100),
            snapshot("s2", 30, 160, status="COMPARABLE", previous="s1", flow=[flow], pnl=10),
        ],
        "CNY",
    )
    assert result["twr_status"] == "NO_EXACT_TWR_PERIODS"
    assert result["twr_cumulative"] is None
    assert result["periods"][0]["status"] == "EXTERNAL_FLOW_REQUIRES_INTERMEDIATE_VALUATION"
    assert result["mwr_status"] == "AVAILABLE"


def test_ledger_revision_or_snapshot_gap_never_bridges_returns():
    result = analyze_returns(
        [
            snapshot("s1", 0, 100),
            snapshot("s2", 30, 110, status="LEDGER_REVISED", previous="s1", pnl=10),
            snapshot("s3", 60, 120, status="COMPARABLE", previous="s2", pnl=10),
        ],
        "CNY",
    )
    assert result["periods"][0]["status"] == "LEDGER_REVISED"
    assert result["twr_status"] == "PARTIAL_COVERAGE"
    assert result["twr_cumulative"] is None
    assert result["mwr_status"] == "AVAILABLE"
    assert result["mwr_from"] == datetime(2026, 1, 31, tzinfo=UTC)


def test_incomplete_snapshot_and_missing_flow_fx_are_not_used():
    flow = SimpleNamespace(
        base_amount=None, occurred_at=datetime(2026, 1, 10, tzinfo=UTC), fx_basis="MISSING"
    )
    result = analyze_returns(
        [
            snapshot("s1", 0, 100),
            snapshot("s2", 30, 120, status="COMPARABLE", previous="s1", flow=[flow], pnl=None),
        ],
        "CNY",
    )
    assert result["periods"][0]["status"] == "MISSING_FLOW_FX"
    assert result["mwr_status"] == "NO_CONTIGUOUS_COMPARABLE_PERIOD"
    assert result["twr_cumulative"] is None


def test_zero_gain_xirr_is_exact_zero_not_arbitrary_root():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    value, error = _xirr([(start, Decimal(-100)), (start + timedelta(days=365), Decimal(100))])
    assert error is None
    assert value == 0


def test_multiple_sign_changes_return_ambiguous_instead_of_choosing_a_root():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    value, error = _xirr(
        [
            (start, Decimal(-100)),
            (start + timedelta(days=365), Decimal(230)),
            (start + timedelta(days=730), Decimal(-132)),
        ]
    )
    assert value is None
    assert error == "NON_CONVENTIONAL_CASH_FLOWS"


def test_long_period_and_unequal_flow_magnitudes_do_not_overflow():
    start = datetime(1900, 1, 1, tzinfo=UTC)
    value, error = _xirr(
        [
            (start, Decimal("-10000000000000000000000000")),
            (start + timedelta(days=365 * 120), Decimal("20000000000000000000000000")),
        ]
    )
    assert error is None
    assert abs(value - (2 ** (1 / 120) - 1)) < 1e-10


def test_xirr_same_timestamp_netting_and_unbracketed_root():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    value, error = _xirr([(start, Decimal(-100)), (start, Decimal(100))])
    assert value is None
    assert error == "INSUFFICIENT_CASH_FLOW_SIGNS"
    value, error = _xirr(
        [
            (start, Decimal(-1)),
            (start + timedelta(seconds=1), Decimal(2)),
        ]
    )
    assert value is None
    assert error == "XIRR_ROOT_NOT_FOUND"


def test_zero_or_negative_nav_does_not_crash_analysis_or_claim_mwr():
    result = analyze_returns(
        [
            snapshot("s1", 0, 0),
            snapshot("s2", 30, 10, status="COMPARABLE", previous="s1", pnl=10),
        ],
        "CNY",
    )
    assert result["twr_status"] == "NO_EXACT_TWR_PERIODS"
    assert result["periods"][0]["status"] == "INVALID_NAV"
    assert result["mwr_status"] == "INVALID_NAV_OR_CASH_FLOW"
    assert result["mwr_annualized"] is None


def test_no_snapshots_returns_explicit_unavailable_status():
    result = analyze_returns([], "USD")
    assert result["twr_status"] == "NO_SNAPSHOTS"
    assert result["mwr_status"] == "NO_SNAPSHOTS"


def test_returns_endpoint_is_authenticated_and_reports_no_snapshots(client):
    url = "/api/v1/portfolio/snapshots/returns/analysis?base_currency=USD"
    unauthorized = client.get(url)
    assert unauthorized.status_code == 401
    response = client.get(url, headers=TOKEN)
    assert response.status_code == 200, response.text
    assert response.json()["base_currency"] == "USD"
    assert response.json()["twr_status"] == "NO_SNAPSHOTS"
    assert response.json()["mwr_annualized"] is None
