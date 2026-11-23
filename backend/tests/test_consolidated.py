from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from test_portfolio import TOKEN, accepted, account, client, post  # noqa: F401

from cross_market.modules.market_data.application.schemas import QuoteDTO, QuotesResponse
from cross_market.modules.portfolio.application import consolidated
from cross_market.modules.portfolio.application.consolidated import convert_money, value_portfolio
from cross_market.modules.portfolio.application.fx_schemas import FxBatchDTO, FxLatestResponse
from cross_market.modules.portfolio.application.schemas import PortfolioPosition, PortfolioSummary
from cross_market.shared.exceptions import AppError

NOW = datetime.now(UTC)
RATES = {"CNY": "3", "HKD": "7", "USD": "1"}


def reference(*, days=0, status="REFERENCE", rates=None):
    return FxLatestResponse(
        batch=FxBatchDTO(
            id=str(uuid4()),
            source="FRANKFURTER_ECB_REFERENCE",
            source_url="https://api.frankfurter.dev/v1/latest",
            pivot_currency="EUR",
            reference_date=(NOW - timedelta(days=days)).date(),
            eur_rates=rates or RATES,
            fetched_at=NOW - timedelta(seconds=10),
        ),
        checked_at=NOW,
        age_days=days,
        status=status,
        warnings=[],
    )


def no_reference():
    return FxLatestResponse(
        batch=None,
        checked_at=NOW,
        age_days=None,
        status="UNAVAILABLE",
        warnings=[],
    )


def native(currency="CNY", cash="100", *, active=True, positions=None):
    return PortfolioSummary.model_validate(
        {
            "account": {
                "id": str(uuid4()),
                "name": currency,
                "currency": currency,
                "is_active": active,
                "created_at": NOW,
                "updated_at": NOW,
            },
            "cash_balance": cash,
            "total_cost": "0",
            "realized_pnl": "0",
            "dividend_income": "0",
            "standalone_fees": "0",
            "external_net_flow": cash,
            "internal_net_flow": "0",
            "positions": positions or [],
            "entry_count": 1,
            "checked_at": NOW,
        }
    )


def position(symbol="CN:600519", currency="CNY"):
    return PortfolioPosition(
        security_id=symbol,
        symbol=symbol,
        name=symbol,
        currency=currency,
        quantity="1",
        total_cost="1",
        average_cost="1",
        realized_pnl="0",
        dividend_income="0",
    )


def quote(symbol="CN:600519", currency="CNY", **changes):
    return QuoteDTO(
        **{
            "symbol": symbol,
            "market": symbol.split(":")[0],
            "currency": currency,
            "provider_symbol": symbol,
            "price": "2",
            "quality_status": "UNKNOWN",
            "received_at": datetime.now(UTC) - timedelta(seconds=3),
            **changes,
        }
    )


def fixtures(monkeypatch, items, ref=None, quotes=None):
    monkeypatch.setattr(
        consolidated.accounts,
        "list_accounts",
        AsyncMock(
            return_value={"items": [item.account for item in items]},
        ),
    )
    by_id = {item.account.id: item for item in items}

    async def get_summary(session, account_id):
        return by_id[account_id]

    monkeypatch.setattr(consolidated.summary, "summary", get_summary)
    monkeypatch.setattr(consolidated.fx, "latest", AsyncMock(return_value=ref or no_reference()))
    return SimpleNamespace(
        snapshot=AsyncMock(
            return_value=QuotesResponse(
                quotes=quotes or [],
                checked_at=datetime.now(UTC),
            )
        )
    )


async def test_all_currencies_inactive_and_components_are_exact(monkeypatch):
    service = fixtures(
        monkeypatch,
        [native("CNY", "100"), native("HKD", "70", active=False), native("USD", "10")],
        reference(),
    )
    result = await value_portfolio(object(), service)
    assert result.complete and result.total_accounts == result.valued_accounts == 3
    assert result.cash_balance == result.net_asset_value == "160.00000000"
    assert not result.accounts[1].is_active
    assert result.accounts[1].base_cash_balance == "30.00000000"
    assert result.accounts[2].fx_rate_to_base == "3.000000000000"
    assert result.accounts[0].fx_status == "IDENTITY"
    service.snapshot.assert_not_awaited()


async def test_missing_fx_preserves_native_and_only_known_subtotal(monkeypatch):
    service = fixtures(monkeypatch, [native("CNY"), native("USD")])
    result = await value_portfolio(object(), service)
    assert not result.complete and result.net_asset_value is None
    assert result.known_net_asset_value == "100.00000000"
    assert result.accounts[1].cash_balance == "100"
    assert result.accounts[1].base_cash_balance is None


async def test_zero_foreign_account_does_not_need_fx(monkeypatch):
    service = fixtures(monkeypatch, [native("CNY"), native("USD", "0")])
    result = await value_portfolio(object(), service)
    assert result.complete and result.net_asset_value == "100.00000000"
    assert result.accounts[1].fx_status == "UNAVAILABLE"
    assert result.accounts[1].base_net_asset_value == "0.00000000"
    assert result.accounts[1].fx_rate_to_base is None


@pytest.mark.parametrize("days,complete", [(7, True), (8, False)])
async def test_fx_age_rechecked_for_conversion(monkeypatch, days, complete):
    service = fixtures(monkeypatch, [native("USD")], reference(days=days))
    result = await value_portfolio(object(), service)
    assert result.complete == complete
    assert (result.net_asset_value is not None) == complete
    if not complete:
        assert result.accounts[0].fx_status == "STALE"


async def test_empty_portfolio_has_zero_and_never_reads_quotes(monkeypatch):
    service = fixtures(monkeypatch, [])
    result = await value_portfolio(object(), service)
    assert result.complete and result.net_asset_value == "0.00000000"
    service.snapshot.assert_not_awaited()


async def test_shared_quote_is_requested_once_for_multiple_accounts(monkeypatch):
    item = position()
    service = fixtures(
        monkeypatch, [native(positions=[item]), native(positions=[item])], quotes=[quote()]
    )
    result = await value_portfolio(object(), service)
    assert result.complete and result.market_value == "4.00000000"
    service.snapshot.assert_awaited_once_with([item.symbol])
    assert result.accounts[0].positions[0].quote == result.accounts[1].positions[0].quote


async def test_missing_price_nulls_total_but_keeps_cash(monkeypatch):
    service = fixtures(
        monkeypatch, [native(positions=[position(), position("CN:600000")])], quotes=[quote()]
    )
    result = await value_portfolio(object(), service)
    assert not result.complete and result.net_asset_value is result.market_value is None
    assert result.known_cash_balance == "100.00000000"
    assert result.known_market_value == "2.00000000"
    assert result.known_net_asset_value == "102.00000000"
    assert result.accounts[0].positions[1].market_value is None


async def test_global_fifty_symbols_not_fifty_per_account(monkeypatch):
    positions = [position(f"US:T{i}", "USD") for i in range(51)]
    service = fixtures(
        monkeypatch,
        [native("USD", positions=positions[:30]), native("USD", positions=positions[30:])],
        reference(),
        [quote(item.symbol, "USD") for item in positions],
    )
    result = await value_portfolio(object(), service)
    assert len(service.snapshot.call_args.args[0]) == 50
    assert sum(row.valued_positions for row in result.accounts) == 50
    assert result.net_asset_value is None and not result.complete
    assert result.accounts[-1].positions[-1].quote is None


async def test_quote_cache_failure_preserves_cash_and_hides_exception(monkeypatch):
    service = fixtures(monkeypatch, [native(positions=[position()])])
    service.snapshot.side_effect = TimeoutError("secret")
    result = await value_portfolio(object(), service)
    assert result.known_cash_balance == "100.00000000"
    assert not result.complete and "secret" not in str(result)
    assert any("缓存暂不可用" in warning for warning in result.warnings)


@pytest.mark.parametrize(
    "changes,complete",
    [
        ({"quality_status": "STALE"}, True),
        ({"quality_status": "INVALID"}, False),
        ({"quality_status": "UNAVAILABLE"}, False),
        ({"price": "NaN"}, False),
    ],
)
async def test_quote_quality_disclosed_and_invalid_never_zero(monkeypatch, changes, complete):
    service = fixtures(monkeypatch, [native(positions=[position()])], quotes=[quote(**changes)])
    result = await value_portfolio(object(), service)
    assert result.complete == complete
    assert (result.accounts[0].market_value is not None) == complete
    if changes.get("quality_status") == "STALE":
        assert any("陈旧" in warning for warning in result.accounts[0].warnings)


def test_money_uses_full_ratio_not_twelve_place_display():
    amount = "9999999999999999.12345678"
    result = convert_money(amount, "CNY", "USD", RATES)
    assert result == "3333333333333333.04115226"
    assert Decimal(result) != (Decimal(amount) * Decimal("0.333333333333")).quantize(
        Decimal("0.00000001"),
    )
    assert convert_money("0.00000001", "CNY", "USD", {"CNY": "2", "USD": "1"}) == "0.00000000"
    assert convert_money("0.00000003", "CNY", "USD", {"CNY": "2", "USD": "1"}) == "0.00000002"
    assert convert_money("-0.00000001", "CNY", "USD", {"CNY": "2", "USD": "1"}) == "0.00000000"


async def test_invalid_currency_rejected_without_db_access():
    with pytest.raises(AppError) as error:
        await value_portfolio(None, None, "EUR")
    assert error.value.code == "BASE_CURRENCY_INVALID"


def test_http_auth_read_only_currency_and_inactive_account(client):  # noqa: F811
    route = "/api/v1/portfolio/valuation"
    assert client.get(route).status_code == 401
    assert client.get(route + "?base_currency=EUR", headers=TOKEN).status_code == 422
    owner = account(client)
    accepted(post(client, owner["id"], "DEPOSIT", amount="100.12345678"))
    inactive = client.put(
        f"/api/v1/portfolio/accounts/{owner['id']}",
        headers=TOKEN,
        json={"name": owner["name"], "is_active": False},
    )
    assert inactive.status_code == 200
    original = client.get(
        f"/api/v1/portfolio/accounts/{owner['id']}/ledger",
        headers=TOKEN,
    ).json()
    result = client.get(route, headers=TOKEN)
    assert result.status_code == 200, result.text
    assert result.json()["net_asset_value"] == "100.12345678"
    assert result.json()["accounts"][0]["is_active"] is False
    assert (
        client.get(
            f"/api/v1/portfolio/accounts/{owner['id']}/ledger",
            headers=TOKEN,
        ).json()
        == original
    )
