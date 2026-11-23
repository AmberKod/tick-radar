import re
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from cross_market.apps.api.main import create_app
from cross_market.modules.portfolio.domain.as_of import (
    AsOfAuditError,
    FrozenFactEvent,
    select_records,
)
from cross_market.modules.portfolio.domain.replay import Fact, ReplayError
from cross_market.shared.config import Settings

ROOT = Path(__file__).resolve().parents[1]
URL = "/api/v1/portfolio/accounts"
TOKEN = {"Authorization": "Bearer test-token"}
START = datetime(2000, 1, 1, tzinfo=UTC)
CUTOFF = START + timedelta(days=1)
LATER = CUTOFF + timedelta(microseconds=1)
KNOWN = CUTOFF + timedelta(days=1)


def event(seq, fact, *, occurred=CUTOFF, created=CUTOFF, **changes):
    return replace(
        FrozenFactEvent(
            str(seq), "owner", seq, fact.kind, occurred, created, "ACTIVE", None, None, fact
        ),
        **changes,
    )


def select(rows, *, known_at=CUTOFF, view="RECORDED"):
    return select_records(rows, account_id="owner", cutoff=CUTOFF, known_at=known_at, view=view)


def test_bitemporal_selection_and_stable_audit():
    deposit = event(1, Fact("DEPOSIT", amount=Decimal("100")))
    late = event(2, Fact("DEPOSIT", amount=Decimal("40")), occurred=START, created=LATER)
    outside = event(3, Fact("DEPOSIT", amount=Decimal("99")), occurred=LATER)
    audit = event(4, Fact("REVERSAL"), occurred=LATER, created=KNOWN, reversal_of_id=deposit.id)
    reversed_deposit = replace(deposit, status="REVERSED", reversed_by_id=audit.id)
    before = select([outside, late, deposit])
    recorded = select([audit, outside, late, reversed_deposit])
    assert recorded == before
    assert recorded.included_entry_ids == [deposit.id]
    assert recorded.excluded_late_entry_count == 1
    assert recorded.result.cash_balance == Decimal(100)
    assert re.fullmatch(r"[0-9a-f]{64}", recorded.audit_sha256)

    at_recording = select([reversed_deposit, late, outside, audit], known_at=LATER)
    assert at_recording.included_entry_ids == [deposit.id, late.id]
    assert at_recording.result.cash_balance == Decimal(140)
    for view in ("RECORDED", "RESTATED"):
        after = select([reversed_deposit, late, outside, audit], known_at=KNOWN, view=view)
        assert after.included_entry_ids == [late.id]
        assert after.reversed_entry_ids == [deposit.id]
        assert after.excluded_late_entry_count == 0
        assert after.result.cash_balance == Decimal(40)
        assert after.audit_sha256 != at_recording.audit_sha256


def test_recorded_needs_audit_business_and_recording_dates():
    original = event(1, Fact("DEPOSIT", amount=Decimal(10)), status="REVERSED", reversed_by_id="2")
    audit = event(2, Fact("REVERSAL"), occurred=LATER, reversal_of_id="1")
    assert select([original, audit]).included_entry_ids == ["1"]
    assert select([original, audit], known_at=LATER).reversed_entry_ids == ["1"]


def test_audit_identity_errors():
    original = event(1, Fact("DEPOSIT", amount=Decimal(10)), status="REVERSED", reversed_by_id="2")
    audit = event(2, Fact("REVERSAL"), reversal_of_id="1")
    for rows in (
        [original],
        [original, audit, replace(audit, id="3", sequence=3)],
        [original, replace(audit, account_id="other")],
        [original, replace(audit, kind="FEE")],
        [original, replace(audit, status="REVERSED")],
        [original, replace(audit, reversal_of_id="other")],
        [replace(original, status="ACTIVE", reversed_by_id=None), audit],
    ):
        with pytest.raises(AsOfAuditError):
            select(rows)


def test_replay_business_order_and_exact_native_currency():
    d = Decimal
    rows = [
        event(1, Fact("BUY", "synthetic", d(2), d(10), fee=d("0.00000002"))),
        event(2, Fact("SELL", "synthetic", d(1), d(11))),
        event(3, Fact("DEPOSIT", amount=d(100)), occurred=START),
        event(4, Fact("TRANSFER_OUT", amount=d(50), fee=d("0.12345678"))),
        event(5, Fact("TRANSFER_IN", amount=d(10))),
        event(6, Fact("FEE", amount=d("1.87654322"))),
    ]
    selection = select(reversed(rows))
    assert selection.included_entry_ids == ["1", "2", "3", "4", "5", "6"]
    result = selection.result
    assert result.cash_balance == d("48.99999998")
    assert result.external_net_flow == d(100)
    assert result.internal_net_flow == d(-40)
    assert result.standalone_fees == d(2)
    assert result.positions["synthetic"].average_cost == d("10.00000001")
    assert result.realized_pnl == d("0.99999999")
    assert select(rows).audit_sha256 == selection.audit_sha256
    with pytest.raises(ReplayError, match="卖出数量超过持仓"):
        select(rows[1:3])
    with pytest.raises(ReplayError, match="现金余额不足"):
        select(rows[:1])


@pytest.fixture
def client(tmp_path, monkeypatch):
    url = f"sqlite+aiosqlite:///{tmp_path / 'portfolio-as-of.db'}"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = url
    command.upgrade(config, "head")
    monkeypatch.setattr(
        "cross_market.apps.api.main.create_engine", lambda settings: create_async_engine(url)
    )
    with TestClient(create_app(Settings(api_token="test-token"))) as client:
        yield client


def create_account(client):
    response = client.post(URL, headers=TOKEN, json={"name": "合成测试账户", "currency": "CNY"})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def request(client, owner, cutoff=CUTOFF, **kwargs):
    return client.post(
        f"{URL}/{owner}/as-of", headers=TOKEN, json={"cutoff": cutoff.isoformat(), **kwargs}
    )


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def test_http_boundaries_auth_and_empty_account(client):
    owner = create_account(client)
    path = f"{URL}/{owner}/as-of"
    assert client.post(path, json={"cutoff": CUTOFF.isoformat()}).status_code == 401
    for body in (
        {"cutoff": "1899-12-31T23:59:59.999999Z"},
        {"cutoff": -2208988801},
        {"cutoff": "2000-01-02T00:00:00"},
        {"cutoff": "9999-01-01T00:00:00Z"},
        {"cutoff": CUTOFF.isoformat(), "known_at": START.isoformat()},
        {"cutoff": CUTOFF.isoformat(), "known_at": "9999-01-01T00:00:00Z"},
        {"cutoff": CUTOFF.isoformat(), "view": "RESTATED", "known_at": CUTOFF.isoformat()},
    ):
        assert client.post(path, headers=TOKEN, json=body).status_code == 422
    for cutoff in (CUTOFF, datetime(1900, 1, 1, tzinfo=UTC)):
        response = request(client, owner, cutoff)
        assert response.status_code == 409
        assert response.json()["code"] == "ACCOUNT_NOT_YET_RECORDED"
    assert request(client, uuid4()).status_code == 404
    empty = ok(request(client, owner, view="RESTATED"))
    assert empty["summary"]["cash_balance"] == "0.00000000"
    assert empty["summary"]["entry_count"] == 0
    assert empty["summary"]["checked_at"] == empty["known_at"]


def test_sqlite_api_replays_without_writes(client):
    owner = create_account(client)
    account_path = f"{URL}/{owner}"
    security = ok(
        client.post(
            "/api/v1/securities",
            headers=TOKEN,
            json={
                "symbol": "CN:600519",
                "exchange": "SSE",
                "security_type": "STOCK",
                "name": "合成测试证券",
            },
        ),
        201,
    )["id"]

    def post(kind, **values):
        return ok(
            client.post(
                f"{account_path}/entries",
                headers=TOKEN,
                json={
                    "request_id": str(uuid4()),
                    "kind": kind,
                    "occurred_at": CUTOFF.isoformat(),
                    **values,
                },
            ),
            201,
        )["id"]

    deposit = post("DEPOSIT", amount="100")
    purchase = post("BUY", security_id=security, quantity="2", price="10", fee="1")
    late = post("DEPOSIT", amount="40")
    exit_fee = post("FEE", amount="2", occurred_at=LATER.isoformat())
    db = client.app.state.engine.url.database
    # 仅在测试库中设定合成录入时刻，从而可精确覆盖微秒边界。
    with sqlite3.connect(db) as connection:
        connection.execute("UPDATE t_account SET created_at = ? WHERE id = ?", (START, owner))
        connection.executemany(
            "UPDATE t_portfolio_transaction SET created_at = ? WHERE id = ?",
            [(CUTOFF, deposit), (CUTOFF, purchase), (LATER, late), (LATER, exit_fee)],
        )
    before = ok(request(client, owner))
    correction = ok(
        client.post(
            f"{account_path}/entries/{purchase}/reverse",
            headers=TOKEN,
            json={"request_id": str(uuid4()), "reason": "合成测试冲正"},
        ),
        201,
    )["id"]
    ok(client.put(account_path, headers=TOKEN, json={"name": "当前停用账户", "is_active": False}))
    with sqlite3.connect(db) as connection:
        connection.execute(
            "UPDATE t_portfolio_transaction SET occurred_at = ?, created_at = ? WHERE id = ?",
            (LATER, KNOWN, correction),
        )

    def state():
        with sqlite3.connect(db) as connection:
            return tuple(connection.iterdump())

    baseline = state()
    summary_before = ok(client.get(f"{account_path}/summary", headers=TOKEN))
    tz = timezone(timedelta(hours=8))
    recorded = ok(request(client, owner, cutoff=CUTOFF.astimezone(tz)))
    assert recorded["audit_sha256"] == before["audit_sha256"]
    assert recorded["included_entry_ids"] == [deposit, purchase]
    assert recorded["reversed_entry_ids"] == []
    assert recorded["excluded_late_entry_count"] == 1
    assert recorded["summary"]["cash_balance"] == "79.00000000"
    assert recorded["summary"]["positions"][0]["average_cost"] == "10.50000000"
    assert recorded["summary"]["positions"][0]["name"] == "合成测试证券"
    assert recorded["metadata_basis"] == "CURRENT_METADATA"
    assert recorded["summary"]["account"]["name"] == "当前停用账户"
    assert not recorded["summary"]["account"]["is_active"]
    assert len(recorded["warnings"]) == 3

    updated = ok(request(client, owner, known_at=KNOWN.isoformat()))
    restated = ok(request(client, owner, view="RESTATED"))
    for view in (updated, restated):
        assert view["included_entry_ids"] == [deposit, late]
        assert view["reversed_entry_ids"] == [purchase]
        assert view["summary"]["cash_balance"] == "140.00000000"
        assert view["summary"]["positions"] == []
        assert view["summary"]["entry_count"] == 2
    assert updated["audit_sha256"] == restated["audit_sha256"]
    assert restated["summary"]["checked_at"] == restated["known_at"]
    assert state() == baseline
    summary_after = ok(client.get(f"{account_path}/summary", headers=TOKEN))
    assert summary_before.pop("checked_at") <= summary_after.pop("checked_at")
    assert summary_before == summary_after
    assert summary_after["cash_balance"] == "138.00000000"

    with sqlite3.connect(db) as connection:
        connection.execute(
            "UPDATE t_portfolio_transaction SET reversed_by_id = ? WHERE id = ?",
            (str(uuid4()), purchase),
        )
    broken = request(client, owner, view="RESTATED")
    assert broken.status_code == 409
    assert broken.json()["code"] == "AS_OF_AUDIT_INVALID"


def test_http_historical_replay_conflict(client):
    owner = create_account(client)
    for kind, occurred in (("DEPOSIT", START), ("WITHDRAWAL", CUTOFF)):
        ok(
            client.post(
                f"{URL}/{owner}/entries",
                headers=TOKEN,
                json={
                    "request_id": str(uuid4()),
                    "kind": kind,
                    "amount": "10",
                    "occurred_at": occurred.isoformat(),
                },
            ),
            201,
        )
    with sqlite3.connect(client.app.state.engine.url.database) as connection:
        connection.execute("UPDATE t_account SET created_at = ? WHERE id = ?", (START, owner))
        connection.execute(
            "UPDATE t_portfolio_transaction SET created_at = ? WHERE account_id = ? AND kind = ?",
            (CUTOFF, owner, "WITHDRAWAL"),
        )
    response = request(client, owner)
    assert response.status_code == 409
    assert response.json()["code"] == "AS_OF_REPLAY_INVALID"
