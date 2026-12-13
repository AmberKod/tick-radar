"""历史快照补录：按目标交易日收盘价与当日账本重放估值，只追加在最新快照之后。"""

from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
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
SNAPSHOTS = "/api/v1/portfolio/snapshots"
TOKEN = {"Authorization": "Bearer test-token"}
OPENED = "2026-01-02T02:00:00Z"
CLOSE = datetime(2026, 1, 5, 7, 0, tzinfo=UTC)
CLOSE_NEXT = datetime(2026, 1, 6, 7, 0, tzinfo=UTC)


class Calendar:
    """最小日历桩：只回答「这一天是不是交易日、收盘时刻是什么」。"""

    def __init__(self, trading_days=(date(2026, 1, 5), date(2026, 1, 6))):
        self.trading_days = trading_days

    def get_session(self, exchange, session_date, now):
        known = session_date in self.trading_days
        return SimpleNamespace(
            status="KNOWN" if known else "UNKNOWN",
            exchange=exchange,
            requested_date=session_date,
            session_date=session_date,
            carried_forward=not known,
            session_open=None,
            session_close=datetime.combine(session_date, CLOSE.time(), UTC),
            timezone="Asia/Shanghai",
            basis="TEST",
            calendar_version="test",
            warnings=[],
        )


class History:
    """最小历史源桩：bars 按「symbol -> {date: close}」配置，缺当日就返回更早的一根。"""

    def __init__(self, closes):
        self.closes = closes

    async def get_history(self, symbol, limit=120, adjustment="raw", *, end=None):
        series = sorted(self.closes.get(symbol, {}).items())
        available = [(day, close) for day, close in series if end is None or day <= end]
        bars = [
            SimpleNamespace(
                date=day, open=str(close), high=str(close), low=str(close), close=str(close)
            )
            for day, close in available[-limit:]
        ]
        return SimpleNamespace(
            symbol=symbol,
            market=symbol.partition(":")[0],
            currency={"CN": "CNY", "HK": "HKD", "US": "USD"}[symbol.partition(":")[0]],
            adjustment=adjustment,
            bars=bars,
            warnings=[],
            source="tencent_hist",
        )


@pytest.fixture
def client(tmp_path, monkeypatch):
    url = f"sqlite+aiosqlite:///{tmp_path / 'backfill.db'}"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = url
    command.upgrade(config, "head")
    monkeypatch.setattr(
        "cross_market.apps.api.main.create_engine", lambda settings: create_async_engine(url)
    )
    with TestClient(create_app(Settings(api_token="test-token"))) as value:
        value.app.state.market_calendar = Calendar()
        value.app.state.history_service = History(
            {"CN:600519": {date(2026, 1, 5): 12, date(2026, 1, 6): 11}}
        )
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


def opening(client, owner, security_id, *, quantity="100", price="10", cash="0"):
    response = client.post(
        f"{ACCOUNTS}/{owner}/opening",
        headers=TOKEN,
        json={
            "request_id": str(uuid4()),
            "occurred_at": OPENED,
            "cash": cash,
            "positions": [{"security_id": security_id, "quantity": quantity, "price": price}],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def backfill(client, trade_date, *, base_currency="CNY", request_id=None):
    return client.post(
        f"{SNAPSHOTS}/backfill",
        headers=TOKEN,
        json={
            "request_id": request_id or str(uuid4()),
            "base_currency": base_currency,
            "trade_date": trade_date,
            "note": "补录验收",
        },
    )


def portfolio(client, currency="CNY"):
    """一个「买入 100 股 @10 并留 10000 现金」的最小组合，入金 11000。"""
    owner = account(client, currency=currency)
    sid = security(client)
    opening(client, owner["id"], sid, cash="10000")
    return owner, sid


def test_backfill_values_positions_at_target_close(client):
    portfolio(client)
    response = backfill(client, "2026-01-05")
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["kind"] == "HISTORICAL_CLOSE_BACKFILL"
    # 建仓后现金 10000 + 100 股 × 收盘 12 = 11200
    assert body["valuation"]["net_asset_value"] == "11200.00000000"
    assert body["valuation"]["complete"] is True
    assert body["comparison"]["status"] == "FIRST_SNAPSHOT"
    assert body["valuation"]["fx"]["status"] == "UNAVAILABLE"
    assert any("历史补录" in warning for warning in body["warnings"])
    position = body["valuation"]["accounts"][0]["positions"][0]
    assert position["price"] == "12.00000000"
    assert position["market_value"] == "1200.00000000"


def test_second_backfill_produces_comparable_interval(client):
    portfolio(client)
    assert backfill(client, "2026-01-05").status_code == 201
    response = backfill(client, "2026-01-06")
    assert response.status_code == 201, response.text
    body = response.json()
    # 收盘 11 → 10000 + 1100 = 11100，与前一快照差 -100，无外部出入金
    assert body["valuation"]["net_asset_value"] == "11100.00000000"
    assert body["comparison"]["status"] == "COMPARABLE"
    assert body["comparison"]["external_net_flow"] == "0.00000000"
    assert body["comparison"]["interval_pnl"] == "-100.00000000"
    listed = client.get(SNAPSHOTS, headers=TOKEN).json()
    assert listed["total"] == 2
    assert {item["kind"] for item in listed["items"]} == {"HISTORICAL_CLOSE_BACKFILL"}


def test_backfill_rejects_date_not_after_latest_snapshot(client):
    portfolio(client)
    assert backfill(client, "2026-01-06").status_code == 201
    response = backfill(client, "2026-01-05")
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "SNAPSHOT_BACKFILL_NOT_LATEST"
    assert client.get(SNAPSHOTS, headers=TOKEN).json()["total"] == 1


def test_backfill_is_idempotent(client):
    portfolio(client)
    request_id = str(uuid4())
    first = backfill(client, "2026-01-05", request_id=request_id)
    assert first.status_code == 201, first.text
    replay = backfill(client, "2026-01-05", request_id=request_id)
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == first.json()["id"]
    assert client.get(SNAPSHOTS, headers=TOKEN).json()["total"] == 1
    conflict = backfill(client, "2026-01-06", request_id=request_id)
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"


def test_backfill_rejects_missing_close_for_target_day(client):
    client.app.state.history_service = History({"CN:600519": {date(2026, 1, 2): 12}})
    portfolio(client)
    response = backfill(client, "2026-01-05")
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "SNAPSHOT_BACKFILL_PRICE_MISSING"
    assert "CN:600519" in response.json()["message"]
    assert client.get(SNAPSHOTS, headers=TOKEN).json()["total"] == 0


def test_backfill_rejects_non_trading_day_and_future_date(client):
    portfolio(client)
    client.app.state.market_calendar = Calendar(trading_days=())
    holiday = backfill(client, "2026-01-05")
    assert holiday.status_code == 422
    assert holiday.json()["code"] == "SNAPSHOT_BACKFILL_NOT_TRADING_DAY"
    client.app.state.market_calendar = Calendar()
    today = datetime.now(UTC).date().isoformat()
    future = backfill(client, today)
    assert future.status_code == 422
    assert future.json()["code"] == "SNAPSHOT_BACKFILL_DATE_UNAVAILABLE"


def test_backfill_rejects_foreign_currency_account(client):
    portfolio(client)
    account(client, currency="USD")
    response = backfill(client, "2026-01-05")
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "SNAPSHOT_BACKFILL_FX_UNSUPPORTED"
    assert client.get(SNAPSHOTS, headers=TOKEN).json()["total"] == 0


def test_backfill_requires_at_least_one_account(client):
    response = backfill(client, "2026-01-05")
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "SNAPSHOT_BACKFILL_NO_ACCOUNT"


def test_candidates_list_recent_closed_sessions_and_mark_covered(client):
    # 候选日从「当地昨天」往回找，所以这里用靠近当前时间的交易日。
    client.app.state.market_calendar = Calendar((date(2026, 12, 10), date(2026, 12, 11)))
    client.app.state.history_service = History(
        {"CN:600519": {date(2026, 12, 10): 12, date(2026, 12, 11): 11}}
    )
    portfolio(client)
    listed = client.get(f"{SNAPSHOTS}/backfill/candidates?base_currency=CNY&limit=5", headers=TOKEN)
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert body["latest_snapshot_at"] is None
    assert [item["trade_date"] for item in body["items"]] == ["2026-12-11", "2026-12-10"]
    assert all(item["already_covered"] is False for item in body["items"])
    assert backfill(client, "2026-12-10").status_code == 201
    covered = client.get(f"{SNAPSHOTS}/backfill/candidates?base_currency=CNY", headers=TOKEN).json()
    assert covered["latest_snapshot_at"].startswith("2026-12-10")
    assert [(item["trade_date"], item["already_covered"]) for item in covered["items"]] == [
        ("2026-12-11", False),
        ("2026-12-10", True),
    ]


def test_candidates_reject_out_of_range_limit(client):
    response = client.get(f"{SNAPSHOTS}/backfill/candidates?limit=11", headers=TOKEN)
    assert response.status_code == 422
