"""批量记账：一次提交多笔，整批原子、按序号派生请求ID、重放命中同一批事实。"""

from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from cross_market.apps.api.main import create_app
from cross_market.shared.config import Settings

ROOT = Path(__file__).resolve().parents[1]
ACCOUNTS = "/api/v1/portfolio/accounts"
TOKEN = {"Authorization": "Bearer test-token"}
TIME = "2026-01-01T10:00:00.123456Z"


@pytest.fixture
def client(tmp_path, monkeypatch):
    url = f"sqlite+aiosqlite:///{tmp_path / 'batch.db'}"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = url
    command.upgrade(config, "head")
    monkeypatch.setattr(
        "cross_market.apps.api.main.create_engine", lambda settings: create_async_engine(url)
    )
    with TestClient(create_app(Settings(api_token="test-token"))) as value:
        yield value


def account(client, currency="CNY"):
    response = client.post(
        ACCOUNTS, headers=TOKEN, json={"name": str(uuid4()), "currency": currency}
    )
    assert response.status_code == 201, response.text
    return response.json()


def security(client, symbol="CN:600519", exchange="SSE", name="测试证券"):
    response = client.post(
        "/api/v1/securities",
        headers=TOKEN,
        json={"symbol": symbol, "exchange": exchange, "security_type": "STOCK", "name": name},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def batch(client, owner, entries, request_id=None):
    return client.post(
        f"{ACCOUNTS}/{owner}/entries/batch",
        headers=TOKEN,
        json={"request_id": request_id or str(uuid4()), "entries": entries},
    )


def ledger(client, owner):
    return client.get(f"{ACCOUNTS}/{owner}/ledger", headers=TOKEN).json()


def deposit(amount):
    return {"kind": "DEPOSIT", "occurred_at": TIME, "amount": amount}


def buy(security_id, quantity, price, fee="0"):
    return {
        "kind": "BUY",
        "occurred_at": TIME,
        "security_id": security_id,
        "quantity": quantity,
        "price": price,
        "fee": fee,
    }


def test_batch_writes_every_entry_in_one_request(client):
    owner = account(client)
    sid = security(client)
    response = batch(
        client,
        owner["id"],
        [deposit("10000"), buy(sid, "100", "10", "5"), buy(sid, "200", "10", "5")],
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["count"] == 3
    assert body["replayed"] is False
    assert [item["sequence"] for item in body["entries"]] == [1, 2, 3]
    assert [item["kind"] for item in body["entries"]] == ["DEPOSIT", "BUY", "BUY"]
    rows = ledger(client, owner["id"])
    assert rows["total"] == 3
    summary = client.get(f"{ACCOUNTS}/{owner['id']}/summary", headers=TOKEN).json()
    assert summary["cash_balance"] == "6990.00000000"
    assert summary["total_cost"] == "3010.00000000"
    assert summary["positions"][0]["quantity"] == "300.00000000"


def test_batch_replay_returns_same_facts_and_conflicts_on_changed_content(client):
    owner = account(client)
    sid = security(client)
    request_id = str(uuid4())
    entries = [deposit("1000"), buy(sid, "10", "10")]
    first = batch(client, owner["id"], entries, request_id)
    assert first.status_code == 201, first.text
    replay = batch(client, owner["id"], entries, request_id)
    assert replay.status_code == 201, replay.text
    assert replay.json()["replayed"] is True
    assert [item["id"] for item in replay.json()["entries"]] == [
        item["id"] for item in first.json()["entries"]
    ]
    assert ledger(client, owner["id"])["total"] == 2
    conflict = batch(client, owner["id"], [deposit("2000"), buy(sid, "10", "10")], request_id)
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
    assert ledger(client, owner["id"])["total"] == 2


def test_batch_rolls_back_when_any_row_fails_at_ledger_level(client):
    owner = account(client)
    sid = security(client)
    response = batch(client, owner["id"], [deposit("1"), buy(sid, "100", "10")])
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "LEDGER_REPLAY_INVALID"
    assert ledger(client, owner["id"])["total"] == 0


def test_batch_rejects_duplicate_rows_and_bad_shape(client):
    owner = account(client)
    sid = security(client)
    duplicate = batch(client, owner["id"], [buy(sid, "100", "10"), buy(sid, "100", "10")])
    assert duplicate.status_code == 422, duplicate.text
    assert duplicate.json()["code"] == "VALIDATION_ERROR"
    assert batch(client, owner["id"], []).status_code == 422
    too_many = batch(client, owner["id"], [deposit(str(index + 1)) for index in range(51)])
    assert too_many.status_code == 422
    fractional = batch(client, owner["id"], [buy(sid, "100.5", "10")])
    assert fractional.status_code == 422
    assert ledger(client, owner["id"])["total"] == 0


def test_batch_rejects_unknown_account_and_cross_currency_row(client):
    sid = security(client)
    missing = batch(client, str(uuid4()), [buy(sid, "100", "10")])
    assert missing.status_code == 404, missing.text
    assert missing.json()["code"] == "ACCOUNT_NOT_FOUND"
    usd = account(client, currency="USD")
    mixed = batch(client, usd["id"], [deposit("100"), buy(sid, "100", "10")])
    assert mixed.status_code == 409, mixed.text
    assert mixed.json()["code"] == "CURRENCY_MISMATCH"
    assert ledger(client, usd["id"])["total"] == 0
