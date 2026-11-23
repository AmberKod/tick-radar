import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from test_portfolio import TOKEN, URL, accepted, account, post, security
from test_portfolio import client as client  # noqa: F401
from test_transfers import TRANSFERS
from test_transfers import body as transfer_body

from cross_market.modules.portfolio.application import consolidated
from cross_market.modules.portfolio.infrastructure.frankfurter import SOURCE, SOURCE_URL
from cross_market.modules.portfolio.infrastructure.snapshot_models import ObservationSnapshotRow

SNAPSHOTS = "/api/v1/portfolio/snapshots"
START = datetime(2026, 1, 8, 12, tzinfo=UTC)
TABLE = ObservationSnapshotRow.__tablename__


@pytest.fixture
def clock(monkeypatch):
    state = SimpleNamespace(at=START)

    class ObservationClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return state.at.astimezone(tz)

    monkeypatch.setattr(consolidated, "datetime", ObservationClock)
    monkeypatch.setattr(consolidated.fx, "datetime", ObservationClock)
    return state


def create(client, **values):
    return client.post(SNAPSHOTS, headers=TOKEN, json={"request_id": str(uuid4()), **values})


def detail(client, snapshot_id):
    return client.get(f"{SNAPSHOTS}/{snapshot_id}", headers=TOKEN)


def archive_fx(client, reference_date, fetched_at, **rates):
    batch_id = str(uuid4())
    raw_body = json.dumps(rates)
    with sqlite3.connect(client.app.state.engine.url.database) as connection:
        connection.execute(
            "INSERT INTO t_fx_rate_batch (id, content_hash, source, source_url, reference_date, "
            "pivot_currency, eur_rates, raw_body, raw_sha256, fetched_at) "
            "VALUES (?, ?, ?, ?, ?, 'EUR', ?, ?, ?, ?)",
            (
                batch_id,
                sha256(batch_id.encode()).hexdigest(),
                SOURCE,
                SOURCE_URL,
                reference_date,
                raw_body,
                raw_body,
                sha256(raw_body.encode()).hexdigest(),
                fetched_at.replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds"),
            ),
        )
    return batch_id


def test_observation_separates_signed_external_flow_from_fees_and_internal_transfer(client, clock):
    source, target = account(client)["id"], account(client)["id"]
    accepted(post(client, source, "DEPOSIT", amount="100"))
    first = accepted(create(client, note="首次观察"))
    assert first["kind"] == "MANUAL_OBSERVATION"
    assert first["generated_at"] == first["valuation"]["checked_at"]
    assert first["valuation"]["net_asset_value"] == "100.00000000"
    assert first["comparison"]["status"] == "FIRST_SNAPSHOT"
    assert first["comparison"]["external_net_flow"] is None
    assert first["comparison"]["interval_pnl"] is None

    after_first = START + timedelta(microseconds=1)
    clock.at = START + timedelta(days=1)
    deposit = accepted(
        post(client, source, "DEPOSIT", amount="25", occurred_at=after_first.isoformat())
    )
    withdrawal = accepted(
        post(client, source, "WITHDRAWAL", amount="5", occurred_at=clock.at.isoformat())
    )
    accepted(post(client, source, "FEE", amount="3", occurred_at=clock.at.isoformat()))
    accepted(
        client.post(
            TRANSFERS,
            headers=TOKEN,
            json=transfer_body(
                source,
                target,
                source_amount="20",
                target_amount="20",
                source_fee="2",
                occurred_at=after_first.isoformat(),
            ),
        )
    )
    second = accepted(create(client))
    assert second["valuation"]["net_asset_value"] == "115.00000000"
    comparison = second["comparison"]
    assert comparison["previous_snapshot_id"] == first["id"]
    assert comparison["status"] == "COMPARABLE"
    assert comparison["external_net_flow"] == "20.00000000"
    assert comparison["interval_pnl"] == "-5.00000000"
    assert [
        (flow["entry_id"], flow["fx_basis"], flow["base_amount"]) for flow in comparison["flows"]
    ] == [
        (deposit["id"], "IDENTITY", "25.00000000"),
        (withdrawal["id"], "IDENTITY", "-5.00000000"),
    ]
    assert detail(client, first["id"]).json() == first


@pytest.mark.parametrize("revise", ["backdate", "reverse"])
def test_prior_ledger_revision_blocks_interval_attribution(client, clock, revise):
    owner = account(client)["id"]
    deposit = accepted(post(client, owner, "DEPOSIT", amount="100"))
    first = accepted(create(client))
    if revise == "backdate":
        accepted(post(client, owner, "DEPOSIT", amount="20", occurred_at=START.isoformat()))
    else:
        accepted(
            client.post(
                f"{URL}/{owner}/entries/{deposit['id']}/reverse",
                headers=TOKEN,
                json={"request_id": str(uuid4()), "reason": "修正旧流水"},
            )
        )
    clock.at = datetime.now(UTC) + timedelta(seconds=1)
    changed = accepted(create(client))["comparison"]
    assert changed["previous_snapshot_id"] == first["id"]
    assert changed["status"] == "LEDGER_REVISED"
    assert changed["interval_pnl"] is None
    assert changed["external_net_flow"] is None
    assert detail(client, first["id"]).json() == first


def test_incomplete_valuation_and_idempotent_reads_never_reprice(client, clock, monkeypatch):
    owner = account(client)["id"]
    sid = security(client)
    accepted(post(client, owner, "DEPOSIT", amount="100"))
    accepted(post(client, owner, "BUY", security_id=sid, quantity="1", price="20"))
    quote = AsyncMock(side_effect=ConnectionError("测试报价不可用"))
    monkeypatch.setattr(client.app.state, "quote_service", SimpleNamespace(snapshot=quote))
    request_id = str(uuid4())
    first = accepted(create(client, request_id=request_id, note="冻结"))
    assert first["valuation"]["complete"] is False
    assert first["valuation"]["net_asset_value"] is None
    assert first["valuation"]["known_net_asset_value"] == "80.00000000"
    quote.assert_awaited_once()
    clock.at += timedelta(days=1)
    quote.reset_mock()
    latest = AsyncMock(side_effect=AssertionError("冻结读取不应重新查询估值汇率"))
    with monkeypatch.context() as frozen:
        frozen.setattr(consolidated.fx, "latest", latest)
        assert accepted(create(client, request_id=request_id, note="冻结")) == first
        assert detail(client, first["id"]).json() == first
        listing = client.get(SNAPSHOTS, headers=TOKEN).json()
        assert listing["items"][0]["net_asset_value"] is None
        assert listing["items"][0]["known_net_asset_value"] == "80.00000000"
        quote.assert_not_awaited()
        latest.assert_not_awaited()
    conflict = create(client, request_id=request_id, note="修改")
    assert (conflict.status_code, conflict.json()["code"]) == (409, "IDEMPOTENCY_CONFLICT")
    second = accepted(create(client))
    assert second["comparison"]["status"] == "INCOMPLETE_VALUATION"
    assert second["comparison"]["previous_snapshot_id"] == first["id"]
    assert second["comparison"]["interval_pnl"] is None


@pytest.mark.parametrize("has_eligible_batch", [False, True])
def test_flow_fx_uses_archived_utc_dates_and_rejects_lookahead(client, clock, has_eligible_batch):
    owner = account(client, "USD")["id"]
    first = accepted(create(client))
    assert first["valuation"]["complete"] is True
    flow_time = "2026-01-09T01:00:00+08:00"  # UTC 仍是 1 月 8 日。
    deposit = accepted(post(client, owner, "DEPOSIT", amount="1", occurred_at=flow_time))
    accepted(post(client, owner, "DEPOSIT", amount="1", occurred_at=flow_time))
    clock.at = START + timedelta(days=2)
    fx_rates = {"CNY": "2", "HKD": "8", "USD": "3"}
    batch_id = None
    if has_eligible_batch:
        batch_id = archive_fx(client, "2026-01-01", START + timedelta(days=1), **fx_rates)
        archive_fx(client, "2026-01-07", START, **{**fx_rates, "USD": "0"})
    archive_fx(client, "2025-12-31", START, **fx_rates)  # 八天前。
    archive_fx(client, "2026-01-08", clock.at + timedelta(microseconds=1), **fx_rates)
    archive_fx(client, "2026-01-09", START + timedelta(days=1), **{**fx_rates, "CNY": "6"})
    snapshot = accepted(create(client))
    valuation, comparison = snapshot["valuation"], snapshot["comparison"]
    assert valuation["complete"] is True
    assert valuation["net_asset_value"] == "4.00000000"
    flow = next(flow for flow in comparison["flows"] if flow["entry_id"] == deposit["id"])
    assert flow["occurred_at"] == "2026-01-08T17:00:00Z"
    assert flow["native_amount"] == "1.00000000"
    if has_eligible_batch:
        assert comparison["status"] == "COMPARABLE"
        assert comparison["external_net_flow"] == "1.33333334"
        assert comparison["interval_pnl"] == "2.66666666"
        assert flow["fx_basis"] == "DAILY_REFERENCE"
        assert flow["base_amount"] == "0.66666667"
        assert flow["fx_batch"]["id"] == batch_id
        assert flow["fx_batch"]["reference_date"] == "2026-01-01"
        archive_fx(client, "2026-01-08", clock.at, **fx_rates)
        assert detail(client, snapshot["id"]).json() == snapshot
    else:
        assert comparison["status"] == "MISSING_FLOW_FX"
        assert comparison["external_net_flow"] is comparison["interval_pnl"] is None
        assert comparison["missing_fx_dates"] == ["2026-01-08"]
        assert flow["fx_basis"] == "MISSING"
        assert flow["base_amount"] is flow["fx_batch"] is None


def test_snapshot_history_currency_paging_auth_and_clock(client, clock):
    assert client.post(SNAPSHOTS, json={"request_id": str(uuid4())}).status_code == 401
    assert client.get(SNAPSHOTS).status_code == 401
    assert create(client, generated_at=START.isoformat()).status_code == 422
    first = accepted(create(client))
    assert client.get(f"{SNAPSHOTS}/{first['id']}").status_code == 401
    absent = detail(client, str(uuid4()))
    assert (absent.status_code, absent.json()["code"]) == (404, "SNAPSHOT_NOT_FOUND")
    usd = accepted(create(client, base_currency="USD"))
    assert usd["comparison"]["status"] == "FIRST_SNAPSHOT"
    failed = create(client)
    assert (failed.status_code, failed.json()["code"]) == (503, "SNAPSHOT_CLOCK_INVALID")
    clock.at += timedelta(microseconds=1)
    second = accepted(create(client))
    for page, snapshot_id in [(1, second["id"]), (2, first["id"])]:
        response = client.get(SNAPSHOTS, headers=TOKEN, params={"page": page, "page_size": 1})
        data = response.json()
        assert (data["page"], data["page_size"], data["total"]) == (page, 1, 2)
        assert [item["id"] for item in data["items"]] == [snapshot_id]
    response = client.get(SNAPSHOTS, headers=TOKEN, params={"base_currency": "USD"})
    assert [item["id"] for item in response.json()["items"]] == [usd["id"]]


def test_snapshot_concurrent_idempotency_and_integrity(client, clock):
    request_id = str(uuid4())
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, replay = pool.map(
            lambda _: accepted(create(client, request_id=request_id)), range(2)
        )
    assert first == replay
    payload = dict(first)
    integrity = payload.pop("payload_sha256")
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert integrity == sha256(canonical.encode()).hexdigest()
    with sqlite3.connect(client.app.state.engine.url.database) as connection:
        assert connection.execute(f"SELECT count(*) FROM {TABLE}").fetchone()[0] == 1
        first["valuation"]["net_asset_value"] = "1.00000000"
        connection.execute(f"UPDATE {TABLE} SET payload = ?", (json.dumps(first),))
    for response in (
        detail(client, first["id"]),
        client.get(SNAPSHOTS, headers=TOKEN),
        create(client, request_id=request_id),
    ):
        assert (response.status_code, response.json()["code"]) == (503, "SNAPSHOT_CORRUPTED")
