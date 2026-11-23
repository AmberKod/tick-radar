"""合成组合预检：历史事实一致、时间不穿越、缺口不伪装、全程无持久化写入。"""

import asyncio
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from test_portfolio import TOKEN, URL, accepted, account, post, security
from test_portfolio import client as client  # noqa: F401

from cross_market.modules.market_data.application.history_schemas import HistoryBar, HistoryResponse
from cross_market.modules.portfolio.application import portfolio_close
from cross_market.modules.portfolio.application.portfolio_close_schemas import PortfolioCloseRequest

PATH = "/api/v1/portfolio/close-readiness"
NOW = datetime(2026, 11, 23, 8, 0, tzinfo=UTC)
CUTOFF = "2026-11-20T22:00:00Z"


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)

    monkeypatch.setattr(portfolio_close, "datetime", Clock)


def known(client, at="2026-01-01 00:00:00.000000"):
    with sqlite3.connect(client.app.state.engine.url.database) as c:
        c.execute("UPDATE t_account SET created_at=?", (at,))
        c.execute("UPDATE t_portfolio_transaction SET created_at=?", (at,))


def history(client):
    async def fetch(symbol, limit, adjustment, *, end):
        market = symbol.split(":")[0]
        return HistoryResponse(
            symbol=symbol,
            market=market,
            currency={"CN": "CNY", "HK": "HKD", "US": "USD"}[market],
            adjustment=adjustment,
            bars=[
                HistoryBar(
                    date=end, open="10", high="12", low="9", close="11.12345678", volume="1000"
                )
            ],
            requested_limit=limit,
            actual_count=1,
            latest_date=end,
            earliest_date=end,
            data_as_of=end,
            history_complete=True,
            coverage_reason="SYNTHETIC_ONLY",
            warnings=["SYNTHETIC_ONLY"],
            checked_at=NOW,
        )

    source = SimpleNamespace(get_history=AsyncMock(side_effect=fetch))
    client.app.state.history_service = source
    return source


def request(client, **changes):
    return client.post(PATH, headers=TOKEN, json={"cutoff": CUTOFF, **changes})


def ok(response):
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["observation_only"] is True and result["formal_snapshot_ready"] is False
    assert len(result["input_sha256"]) == 64
    evidence = {key: value for key, value in result.items() if key != "input_sha256"}
    assert (
        sha256(
            json.dumps(
                evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
            ).encode()
        ).hexdigest()
        == result["input_sha256"]
    )
    return result


def seed(client, currency="CNY", symbol="CN:600519", exchange="SSE", amount="1000"):
    owner = account(client, currency)["id"]
    accepted(post(client, owner, "DEPOSIT", amount=amount))
    sid = security(client, symbol, exchange)
    accepted(post(client, owner, "BUY", security_id=sid, quantity="10", price="10"))
    known(client)
    return owner, sid


def snapshot(client):
    with sqlite3.connect(client.app.state.engine.url.database) as c:
        return tuple(c.iterdump())


def test_empty_and_cash_only_never_request_market_price(client):
    source = history(client)
    result = ok(request(client))
    assert result["status"] == "EMPTY" and result["data_complete"]
    assert len(result["blockers"]) == 4
    owner = account(client)["id"]
    accepted(post(client, owner, "DEPOSIT", amount="9007199254740993.12345678"))
    known(client)
    before = snapshot(client)
    result = ok(request(client))
    assert result["status"] == "DATA_OBSERVED" and result["data_complete"]
    assert result["accounts"][0]["cash_balance"] == "9007199254740993.12345678"
    assert result["fx"]["status"] == "NOT_REQUIRED"
    assert snapshot(client) == before
    source.get_history.assert_not_awaited()
    assert "net_asset_value" not in result


def test_duplicate_securities_deactivated_accounts_and_closed_positions(client):
    source = history(client)
    a, sid = seed(client)
    b = account(client)["id"]
    accepted(post(client, b, "DEPOSIT", amount="1000"))
    accepted(post(client, b, "BUY", security_id=sid, quantity="20", price="10"))
    c = account(client)["id"]
    sid2 = security(client, "CN:000001", "SZSE")
    accepted(post(client, c, "DEPOSIT", amount="1000"))
    accepted(post(client, c, "BUY", security_id=sid2, quantity="1", price="10"))
    accepted(post(client, c, "SELL", security_id=sid2, quantity="1", price="10"))
    client.put(f"{URL}/{a}", headers=TOKEN, json={"name": "停用仍纳入", "is_active": False})
    known(client)
    before = snapshot(client)
    result = ok(request(client))
    assert result["data_complete"] and len(result["accounts"]) == 3
    assert result["total_securities"] == result["checked_securities"] == 1
    assert result["securities"][0]["preview"]["status"] == "CLOSE_OBSERVED"
    assert result["securities"][0]["preview"]["valuation_date"] == "2026-11-21"
    assert result["securities"][0]["preview"]["price_date"] == "2026-11-20"
    assert result["securities"][0]["preview"]["carried_forward"]
    source.get_history.assert_awaited_once()
    assert snapshot(client) == before


@pytest.mark.parametrize("cutoff", ["2026-11-20T06:59:59Z", "2026-11-20T01:00:00Z"])
def test_no_close_from_after_historical_business_cutoff(client, cutoff):
    source = history(client)
    seed(client)
    result = ok(request(client, cutoff=cutoff))
    assert not result["data_complete"]
    assert result["securities"][0]["preview"]["status"] == "WAITING_CLOSE"
    source.get_history.assert_not_awaited()


def test_same_utc_cutoff_maps_to_different_local_market_dates(client):
    source = history(client)
    seed(client)
    seed(client, "USD", "US:AAPL", "NASDAQ")
    result = ok(request(client, cutoff="2026-11-21T00:00:00Z", view="RESTATED"))
    rows = {row["symbol"]: row["preview"] for row in result["securities"]}
    assert rows["CN:600519"]["valuation_date"] == "2026-11-21"
    assert rows["US:AAPL"]["valuation_date"] == "2026-11-20"
    assert rows["US:AAPL"]["price_date"] == "2026-11-20"
    assert len(source.get_history.await_args_list) == 2
    assert result["fx"]["status"] == "MISSING" and not result["data_complete"]


def test_recorded_account_knowledge_and_late_fact_visibility(client):
    history(client)
    owner, sid = seed(client)
    split_row = accepted(
        post(
            client,
            owner,
            "SPLIT",
            security_id=sid,
            split_new_shares="2",
            split_old_shares="1",
            note="SYNTHETIC source",
        )
    )
    # 只有新拆股事实保持当前录入时间，其余事实已知。
    future_owner = account(client)["id"]
    with sqlite3.connect(client.app.state.engine.url.database) as c:
        c.execute(
            "UPDATE t_account SET created_at='2026-11-21 00:00:00.000000' WHERE id=?",
            (future_owner,),
        )
        c.execute(
            "UPDATE t_portfolio_transaction SET created_at='2026-11-21 00:00:00.000000' WHERE id=?",
            (split_row["id"],),
        )
    recorded = ok(request(client))
    assert recorded["excluded_account_count"] == 1
    assert recorded["accounts"][0]["positions"][0]["quantity"] == "10.00000000"
    assert recorded["accounts"][0]["excluded_late_entry_count"] == 1
    restated = ok(request(client, view="RESTATED"))
    assert len(restated["accounts"]) == 2
    assert (
        next(row for row in restated["accounts"] if row["account"]["id"] == owner)["positions"][0][
            "quantity"
        ]
        == "20.00000000"
    )
    assert any(row["account"]["id"] == future_owner for row in restated["accounts"])


def test_invalid_historical_ledger_is_explicit_not_zero_and_others_continue(client):
    source = history(client)
    a, sid = seed(client)
    bad = accepted(post(client, a, "BUY", security_id=sid, quantity="2", price="10"))
    known(client)
    with sqlite3.connect(client.app.state.engine.url.database) as c:
        c.execute(
            "UPDATE t_portfolio_transaction SET kind='SELL',quantity='200' WHERE id=?", (bad["id"],)
        )
    b, _ = seed(client, "USD", "US:AAPL", "NASDAQ")
    before = snapshot(client)
    result = ok(request(client))
    invalid = next(row for row in result["accounts"] if row["account"]["id"] == a)
    assert invalid["status"] == "LEDGER_INVALID" and invalid["cash_balance"] is None
    assert invalid["positions"] == [] and not result["data_complete"]
    assert any(
        row["account"]["id"] == b and row["status"] == "REPLAYED" for row in result["accounts"]
    )
    assert any(blocker["account_id"] == a for blocker in result["blockers"])
    assert snapshot(client) == before
    assert source.get_history.await_count == 1


def add_fx(client, day, fetched, rates=None, ident=None):
    ident = ident or str(uuid4())
    with sqlite3.connect(client.app.state.engine.url.database) as c:
        c.execute(
            "INSERT INTO t_fx_rate_batch "
            "(id,content_hash,source,source_url,reference_date,pivot_currency,"
            "eur_rates,raw_body,raw_sha256,fetched_at) "
            "VALUES (?,?,'FRANKFURTER_ECB_REFERENCE','https://api.frankfurter.dev/v1',?,'EUR',?,'SYNTHETIC',?,?)",
            (
                ident,
                ident,
                day,
                json.dumps(rates or {"CNY": "7", "HKD": "8", "USD": "1"}),
                "a" * 64,
                fetched,
            ),
        )
    return ident


def test_fx_is_readonly_archived_historical_date_and_known_window(client):
    history(client)
    owner = account(client, "USD")["id"]
    accepted(post(client, owner, "DEPOSIT", amount="10"))
    known(client)
    older = add_fx(client, "2026-11-19", "2026-11-20 00:00:00.000000")
    add_fx(client, "2026-11-20", "2026-11-21 00:00:00.000000")
    add_fx(client, "2026-11-21", "2026-11-20 01:00:00.000000")
    before = snapshot(client)
    result = ok(request(client))
    assert result["fx"]["status"] == "ARCHIVED_REFERENCE"
    assert result["fx"]["batch"]["id"] == older
    assert result["data_complete"] and snapshot(client) == before
    restated = ok(request(client, view="RESTATED"))
    assert restated["fx"]["batch"]["reference_date"] == "2026-11-20"


@pytest.mark.parametrize(
    "days,rates,expected",
    [
        (7, None, "ARCHIVED_REFERENCE"),
        (8, None, "MISSING"),
        (1, {"USD": "1", "CNY": "NaN", "HKD": "8"}, "MISSING"),
        (1, {"USD": "1", "CNY": "7"}, "MISSING"),
    ],
)
def test_fx_lookback_and_invalid_batches(client, days, rates, expected):
    history(client)
    owner = account(client, "USD")["id"]
    accepted(post(client, owner, "DEPOSIT", amount="10"))
    known(client)
    cutoff = datetime.fromisoformat(CUTOFF.replace("Z", "+00:00"))
    add_fx(
        client,
        (cutoff.date() - timedelta(days=days)).isoformat(),
        "2026-11-20 00:00:00.000000",
        rates=rates,
    )
    result = ok(request(client))
    assert result["fx"]["status"] == expected


def test_zero_exposure_foreign_account_does_not_require_fx(client):
    history(client)
    account(client, "USD")
    known(client)
    assert ok(request(client))["fx"]["status"] == "NOT_REQUIRED"


def test_limits_never_silently_truncate_coverage(client, monkeypatch):
    source = history(client)
    a, sid = seed(client)
    sid2 = security(client, "CN:000001", "SZSE")
    accepted(post(client, a, "BUY", security_id=sid2, quantity="1", price="10"))
    known(client)
    monkeypatch.setattr(portfolio_close, "SECURITY_LIMIT", 1)
    result = ok(request(client))
    assert result["total_securities"] == 2 and result["checked_securities"] == 1
    assert not result["data_complete"]
    assert any(row["status"] == "LIMIT_EXCEEDED" for row in result["securities"])
    assert source.get_history.await_count == 1
    monkeypatch.setattr(portfolio_close, "ENTRY_LIMIT", 2)
    assert request(client).json()["code"] == "PORTFOLIO_CLOSE_LEDGER_LIMIT"
    monkeypatch.setattr(portfolio_close, "ACCOUNT_LIMIT", 0)
    assert request(client).json()["code"] == "PORTFOLIO_CLOSE_ACCOUNT_LIMIT"


def test_source_deadline_cancels_pending_and_preserves_uncovered_rows(client, monkeypatch):
    seed(client)
    cancelled = []

    async def blocked(*args, **kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(True)

    client.app.state.history_service = SimpleNamespace(get_history=blocked)
    monkeypatch.setattr(portfolio_close, "SOURCE_BUDGET_SECONDS", 0.01)
    before = snapshot(client)
    result = ok(request(client))
    assert result["securities"][0]["status"] == "TIME_BUDGET_EXCEEDED"
    assert cancelled == [True] and snapshot(client) == before
    assert not result["data_complete"]


@pytest.mark.parametrize(
    "changes",
    [
        {"cutoff": "2999-01-01T00:00:00Z"},
        {"cutoff": "2026-01-01T00:00:00"},
        {"cutoff": "0001-01-01T00:00:00+14:00"},
        {"known_at": "2026-01-01T00:00:00Z"},
        {"view": "RESTATED", "known_at": CUTOFF},
        {"base_currency": "EUR"},
        {"unknown": 1},
    ],
)
def test_input_time_auth_and_strict_shape(client, changes):
    assert request(client, **changes).status_code == 422
    assert client.post(PATH, json={"cutoff": CUTOFF}).status_code == 401


def test_metadata_currency_conflict_is_blocked(client):
    source = history(client)
    _, sid = seed(client)
    with sqlite3.connect(client.app.state.engine.url.database) as c:
        c.execute("UPDATE t_security SET currency='USD' WHERE id=?", (sid,))
    result = ok(request(client))
    assert result["securities"][0]["status"] == "IDENTITY_INVALID"
    assert not result["data_complete"]
    source.get_history.assert_not_awaited()


@pytest.mark.parametrize("cutoff", ["2026-11-20T07:00:00Z", "2026-11-22T15:59:59Z"])
def test_closed_session_and_weekend_can_observe_exact_prior_bar(client, cutoff):
    history(client)
    seed(client)
    result = ok(request(client, cutoff=cutoff))
    assert result["securities"][0]["preview"]["status"] == "CLOSE_OBSERVED"
    assert result["data_complete"]


def test_market_currency_conflict_even_if_account_matches_is_blocked(client):
    source = history(client)
    owner, sid = seed(client)
    with sqlite3.connect(client.app.state.engine.url.database) as c:
        c.execute("UPDATE t_security SET currency='USD' WHERE id=?", (sid,))
        c.execute("UPDATE t_account SET currency='USD' WHERE id=?", (owner,))
    result = ok(request(client))
    assert result["securities"][0]["status"] == "IDENTITY_INVALID"
    assert not result["data_complete"]
    source.get_history.assert_not_awaited()


def test_recorded_audit_stays_stable_after_later_purchase_reversal(client):
    history(client)
    owner, _ = seed(client)
    before = ok(request(client))
    purchase = next(
        row
        for row in client.get(f"{URL}/{owner}/ledger", headers=TOKEN).json()["items"]
        if row["kind"] == "BUY"
    )
    reversal = accepted(
        client.post(
            f"{URL}/{owner}/entries/{purchase['id']}/reverse",
            headers=TOKEN,
            json={"request_id": str(uuid4()), "reason": "SYNTHETIC later correction"},
        )
    )
    with sqlite3.connect(client.app.state.engine.url.database) as c:
        c.execute(
            "UPDATE t_portfolio_transaction SET created_at=?,occurred_at=? WHERE id=?",
            ("2026-11-21 00:00:00.000000", "2026-11-21 00:00:00.000000", reversal["id"]),
        )
    baseline = snapshot(client)
    recorded = ok(request(client))
    assert recorded["accounts"][0]["audit_sha256"] == before["accounts"][0]["audit_sha256"]
    assert recorded["accounts"][0]["positions"] == before["accounts"][0]["positions"]
    assert recorded["accounts"][0]["reversed_entry_count"] == 0
    restated = ok(request(client, view="RESTATED"))
    assert restated["accounts"][0]["positions"] == []
    assert restated["accounts"][0]["cash_balance"] == "1000.00000000"
    assert restated["accounts"][0]["reversed_entry_count"] == 1
    assert restated["accounts"][0]["audit_sha256"] != before["accounts"][0]["audit_sha256"]
    assert snapshot(client) == baseline


def test_broken_reversal_link_blocks_account_and_does_not_guess_positions(client):
    source = history(client)
    owner, _ = seed(client)
    with sqlite3.connect(client.app.state.engine.url.database) as c:
        c.execute(
            "UPDATE t_portfolio_transaction SET status='REVERSED',reversed_by_id=? "
            "WHERE account_id=? AND kind='BUY'",
            (str(uuid4()), owner),
        )
    baseline = snapshot(client)
    value = ok(request(client))
    assert value["accounts"][0]["status"] == "LEDGER_INVALID"
    assert value["accounts"][0]["cash_balance"] is None
    assert not value["data_complete"]
    assert any(item["code"] == "HISTORICAL_LEDGER_INVALID" for item in value["blockers"])
    source.get_history.assert_not_awaited()
    assert snapshot(client) == baseline


def test_source_timeout_retains_completed_security_and_cancels_only_pending(client, monkeypatch):
    source = history(client)
    first_fetch = source.get_history.side_effect
    owner, _ = seed(client)
    sid = security(client, "CN:000001", "SZSE")
    accepted(post(client, owner, "BUY", security_id=sid, quantity="1", price="10"))
    known(client)
    cancelled = []

    async def one_then_blocked(symbol, *args, **kwargs):
        if symbol == "CN:000001":
            return await first_fetch(symbol, *args, **kwargs)
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(symbol)

    source.get_history.side_effect = one_then_blocked
    monkeypatch.setattr(portfolio_close, "SOURCE_BUDGET_SECONDS", 0.1)
    baseline = snapshot(client)
    value = ok(request(client))
    rows = {item["symbol"]: item for item in value["securities"]}
    assert rows["CN:000001"]["status"] == "CHECKED"
    assert rows["CN:000001"]["preview"]["status"] == "CLOSE_OBSERVED"
    assert rows["CN:600519"]["status"] == "TIME_BUDGET_EXCEEDED"
    assert value["checked_securities"] == 1 and not value["data_complete"]
    assert cancelled == ["CN:600519"] and snapshot(client) == baseline


def test_request_model_uses_existing_asof_shape():
    assert PortfolioCloseRequest(cutoff=NOW).view == "RECORDED"
