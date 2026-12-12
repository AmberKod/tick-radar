"""期初存量建仓：入金由系统反推、整批原子、重放命中同一批事实。"""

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
    url = f"sqlite+aiosqlite:///{tmp_path / 'opening.db'}"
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


def opening(client, owner, positions, *, cash="0", occurred_at=TIME, note="", request_id=None):
    return client.post(
        f"{ACCOUNTS}/{owner}/opening",
        headers=TOKEN,
        json={
            "request_id": request_id or str(uuid4()),
            "occurred_at": occurred_at,
            "cash": cash,
            "note": note,
            "positions": positions,
        },
    )


def ledger(client, owner):
    return client.get(f"{ACCOUNTS}/{owner}/ledger", headers=TOKEN).json()


def test_opening_writes_deposit_plus_buys_and_cash_is_residual(client):
    owner = account(client)
    first = security(client, "CN:600519", "SSE", "贵州茅台")
    second = security(client, "CN:601318", "SSE", "中国平安")
    response = opening(
        client,
        owner["id"],
        [
            {"security_id": first, "quantity": "100", "price": "10", "fee": "5"},
            {"security_id": second, "quantity": "200", "price": "20", "fee": "0", "tax": "1"},
        ],
        cash="500",
        note="券商对账单",
    )
    assert response.status_code == 201, response.text
    body = response.json()
    # 入金 = 100×10 + 200×20 + 6 费用 + 500 期初现金 = 5506
    assert body["cost_total"] == "5000.00000000"
    assert body["fee_total"] == "6.00000000"
    assert body["cash"] == "500.00000000"
    assert body["deposit_total"] == "5506.00000000"
    assert body["deposit"]["amount"] == "5506.00000000"
    assert body["deposit"]["kind"] == "DEPOSIT"
    assert body["position_count"] == 2
    assert [item["symbol"] for item in body["positions"]] == ["CN:600519", "CN:601318"]
    assert body["positions"][1]["cost"] == "4001.00000000"
    assert body["replayed"] is False
    rows = ledger(client, owner["id"])
    assert rows["total"] == 3
    # 账本按发生时间倒序；同一时刻按序号倒序，所以入金（序号1）排在最后。
    assert rows["items"][-1]["kind"] == "DEPOSIT"
    assert rows["items"][-1]["sequence"] == 1
    summary = client.get(f"{ACCOUNTS}/{owner['id']}/summary", headers=TOKEN).json()
    assert summary["cash_balance"] == "500.00000000"
    assert summary["total_cost"] == "5006.00000000"
    assert {item["symbol"] for item in summary["positions"]} == {"CN:600519", "CN:601318"}
    assert all("期初存量建仓" in row["note"] for row in rows["items"])


def test_opening_replay_returns_same_facts(client):
    owner = account(client)
    sid = security(client)
    request_id = str(uuid4())
    body = [{"security_id": sid, "quantity": "100", "price": "10"}]
    first = opening(client, owner["id"], body, cash="10", request_id=request_id)
    assert first.status_code == 201, first.text
    replay = opening(client, owner["id"], body, cash="10", request_id=request_id)
    assert replay.status_code == 201, replay.text
    assert replay.json()["replayed"] is True
    assert replay.json()["deposit"]["id"] == first.json()["deposit"]["id"]
    assert ledger(client, owner["id"])["total"] == 2
    # 同一批请求ID换内容必须冲突，不能悄悄改事实。
    conflict = opening(
        client, owner["id"], [{"security_id": sid, "quantity": "200", "price": "10"}],
        cash="10", request_id=request_id,
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"


def test_opening_rejected_when_account_already_has_facts(client):
    owner = account(client)
    sid = security(client)
    position = [{"security_id": sid, "quantity": "100", "price": "10"}]
    assert opening(client, owner["id"], position).status_code == 201
    again = opening(client, owner["id"], position)
    assert again.status_code == 409, again.text
    assert again.json()["code"] == "OPENING_NOT_FIRST"
    assert ledger(client, owner["id"])["total"] == 2


def test_opening_rolls_back_everything_on_currency_mismatch(client):
    owner = account(client)
    sid = security(client)
    usd = security(client, "US:AAPL", "NASDAQ", "苹果")
    mixed = opening(
        client,
        owner["id"],
        [
            {"security_id": sid, "quantity": "100", "price": "10"},
            {"security_id": usd, "quantity": "1", "price": "180"},
        ],
    )
    assert mixed.status_code == 409, mixed.text
    assert mixed.json()["code"] == "CURRENCY_MISMATCH"
    assert "AAPL" in mixed.json()["message"]
    assert ledger(client, owner["id"])["total"] == 0


def test_opening_quantity_must_be_whole_shares_for_cn_hk(client):
    owner = account(client)
    sid = security(client)
    response = opening(
        client, owner["id"], [{"security_id": sid, "quantity": "100.5", "price": "10"}]
    )
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "INVALID_QUANTITY"
    assert ledger(client, owner["id"])["total"] == 0


def test_opening_rejects_duplicate_symbols_and_bad_shape(client):
    owner = account(client)
    sid = security(client)
    duplicate = opening(
        client,
        owner["id"],
        [
            {"security_id": sid, "quantity": "100", "price": "10"},
            {"security_id": sid, "quantity": "100", "price": "10"},
        ],
    )
    assert duplicate.status_code == 422, duplicate.text
    assert duplicate.json()["code"] == "VALIDATION_ERROR"
    empty = opening(client, owner["id"], [])
    assert empty.status_code == 422
    future = opening(
        client,
        owner["id"],
        [{"security_id": sid, "quantity": "100", "price": "10"}],
        occurred_at="2999-01-01T00:00:00Z",
    )
    assert future.status_code == 422
    too_many = opening(
        client,
        owner["id"],
        [{"security_id": sid, "quantity": "100", "price": "10"}] * 51,
    )
    assert too_many.status_code == 422
    assert ledger(client, owner["id"])["total"] == 0


def test_opening_rejects_unregistered_or_inactive_security(client):
    owner = account(client)
    missing = opening(
        client,
        owner["id"],
        [{"security_id": str(uuid4()), "quantity": "100", "price": "10"}],
    )
    assert missing.status_code == 404, missing.text
    assert missing.json()["code"] == "SECURITY_NOT_FOUND"
    sid = security(client)
    client.put(
        f"/api/v1/securities/{sid}", headers=TOKEN, json={"name": "改名", "status": "INACTIVE"}
    )
    inactive = opening(
        client, owner["id"], [{"security_id": sid, "quantity": "100", "price": "10"}]
    )
    assert inactive.status_code == 409, inactive.text
    assert inactive.json()["code"] == "SECURITY_INACTIVE"


def test_opening_rejects_amount_that_rounds_to_zero(client):
    owner = account(client, currency="USD")
    sid = security(client, "US:AAPL", "NASDAQ", "苹果")
    response = opening(
        client, owner["id"], [{"security_id": sid, "quantity": "0.00000001", "price": "0.00000001"}]
    )
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "OPENING_AMOUNT_TOO_SMALL"
    assert ledger(client, owner["id"])["total"] == 0
