"""0015 加密平台标的作为独立资产类别：第一批专项回归。

覆盖：显式登记的 CX 身份校验、资产类别/结算资产落库、既有三市场不受影响、
不进账本的显式拒绝，以及迁移回填与有数据时的降级守卫。
只做本地 SQLite 与测试客户端，不访问任何真实交易所接口。
"""

from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, event, text
from sqlalchemy.ext.asyncio import create_async_engine

from cross_market.apps.api.main import create_app
from cross_market.modules.securities.application.schemas import SecurityCreate
from cross_market.shared.config import Settings

ROOT = Path(__file__).resolve().parents[1]
TOKEN = {"Authorization": "Bearer test-token"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    url = f"sqlite+aiosqlite:///{tmp_path / 'asset-class.db'}"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = url
    command.upgrade(config, "head")

    def engine_factory(settings):
        engine = create_async_engine(url)

        @event.listens_for(engine.sync_engine, "connect")
        def foreign_keys(connection, record):
            connection.execute("PRAGMA foreign_keys=ON")

        return engine

    monkeypatch.setattr("cross_market.apps.api.main.create_engine", engine_factory)
    app = create_app(Settings(api_token="test-token"))
    with TestClient(app) as value:
        yield value


def cx_body(**overrides):
    body = {
        "symbol": "CX:BINANCE:PERP:TSLAUSDT",
        "exchange": "BINANCE",
        "security_type": "STOCK_PERP",
        "name": "特斯拉股票永续（观察）",
        "underlying_symbol": "US:TSLA",
    }
    body.update(overrides)
    return body


def create_security(client, body):
    return client.post("/api/v1/securities", headers=TOKEN, json=body)


def test_cx_identity_rules():
    # 合法的永续与代币化现货。
    SecurityCreate(**cx_body())
    SecurityCreate(
        **cx_body(
            symbol="CX:BITGET:SPOT:NVDABUSDT",
            exchange="BITGET",
            security_type="TOKEN_SPOT",
            underlying_symbol=None,
        )
    )
    # 场所、产品与类型必须一致；对应正股必须是三市场合法格式。
    rejects = [
        cx_body(exchange="BITGET"),
        cx_body(security_type="TOKEN_SPOT"),
        cx_body(symbol="CX:BITGET:SPOT:NVDABUSDT"),
        cx_body(underlying_symbol="CX:BINANCE:PERP:TSLAUSDT"),
        cx_body(symbol="CX:OKX:PERP:TSLAUSDT", exchange="OKX"),
        cx_body(symbol="CX:BINANCE:PERP:tsla-usdt"),
        {
            "symbol": "CN:600519",
            "exchange": "SSE",
            "security_type": "STOCK",
            "name": "贵州茅台",
            "underlying_symbol": "US:TSLA",
        },
    ]
    for body in rejects:
        with pytest.raises(ValidationError):
            SecurityCreate(**body)


def test_cx_perp_is_registered_with_separated_currency_and_settlement(client):
    response = create_security(client, cx_body())
    assert response.status_code == 201, response.text
    row = response.json()
    assert row["market"] == "CX"
    assert row["currency"] == "USD"  # 价格单位，不把 USDT 混进币种口径
    assert row["settle_asset"] == "USDT"  # 保证金/结算资产
    assert row["asset_class"] == "EXCHANGE_DERIVATIVE"
    assert row["venue_symbol"] == "TSLAUSDT"
    assert row["underlying_symbol"] == "US:TSLA"
    assert row["source"] == "EXCHANGE_MANUAL"


def test_cx_tokenized_spot_has_distinct_asset_class(client):
    body = cx_body(
        symbol="CX:BITGET:SPOT:NVDABUSDT",
        exchange="BITGET",
        security_type="TOKEN_SPOT",
        name="英伟达代币化股票（观察）",
        underlying_symbol="US:NVDA",
    )
    response = create_security(client, body)
    assert response.status_code == 201, response.text
    assert response.json()["asset_class"] == "TOKENIZED_EQUITY"
    assert response.json()["settle_asset"] == "USDT"


def test_existing_equity_is_unchanged(client):
    response = create_security(
        client,
        {"symbol": "CN:600519", "exchange": "SSE", "security_type": "STOCK", "name": "贵州茅台"},
    )
    assert response.status_code == 201, response.text
    row = response.json()
    assert row["market"] == "CN" and row["currency"] == "CNY"
    assert row["asset_class"] == "EQUITY"
    assert row["settle_asset"] is None
    assert row["venue_symbol"] is None
    assert row["source"] == "MANUAL"


def test_from_quote_rejects_cx_and_does_not_register(client):
    response = client.post(
        "/api/v1/securities/from-quote",
        headers=TOKEN,
        json={"symbol": "CX:BINANCE:PERP:TSLAUSDT"},
    )
    assert response.status_code == 422
    listed = client.get("/api/v1/securities", headers=TOKEN, params={"q": "TSLAUSDT"}).json()
    assert listed["total"] == 0


def test_list_can_filter_by_asset_class(client):
    create_security(client, cx_body())
    create_security(
        client,
        {"symbol": "CN:600519", "exchange": "SSE", "security_type": "STOCK", "name": "贵州茅台"},
    )
    equities = client.get(
        "/api/v1/securities", headers=TOKEN, params={"asset_class": "EQUITY"}
    ).json()
    derivatives = client.get(
        "/api/v1/securities", headers=TOKEN, params={"asset_class": "EXCHANGE_DERIVATIVE"}
    ).json()
    assert equities["total"] == 1 and equities["items"][0]["symbol"] == "CN:600519"
    assert derivatives["total"] == 1 and derivatives["items"][0]["market"] == "CX"
    assert (
        client.get("/api/v1/securities", headers=TOKEN, params={"market": "CX"}).json()["total"]
        == 1
    )


def test_cx_security_is_rejected_by_ledger(client):
    security_id = create_security(client, cx_body()).json()["id"]
    owner = client.post(
        "/api/v1/portfolio/accounts",
        headers=TOKEN,
        json={"name": "美元观察账户", "currency": "USD"},
    )
    assert owner.status_code == 201, owner.text
    account_id = owner.json()["id"]
    # currency=USD 会让同币种校验通过，必须由 asset_class 显式拒绝。
    response = client.post(
        f"/api/v1/portfolio/accounts/{account_id}/entries",
        headers=TOKEN,
        json={
            "request_id": str(uuid4()),
            "kind": "BUY",
            "occurred_at": "2026-11-20T00:00:00Z",
            "security_id": security_id,
            "quantity": "1",
            "price": "100",
        },
    )
    assert response.status_code == 422
    assert response.json()["code"] == "ASSET_CLASS_NOT_LEDGER_ELIGIBLE"


def test_0015_migration_backfills_equity_and_guards_lossy_downgrade(tmp_path):
    path = tmp_path / "asset-class.db"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = f"sqlite+aiosqlite:///{path}"
    command.upgrade(config, "0014")
    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO t_security "
                "(id,symbol,market,exchange,security_type,name,currency,status,source,"
                "created_at,updated_at) VALUES "
                "('legacy','US:AAPL','US','NASDAQ','STOCK','Apple','USD','ACTIVE','MANUAL',"
                "'2026-11-20 00:00:00','2026-11-20 00:00:00')"
            )
        )
    command.upgrade(config, "0015")
    with engine.begin() as connection:
        row = connection.execute(
            text(
                "SELECT asset_class, venue_symbol, underlying_symbol, settle_asset "
                "FROM t_security WHERE id='legacy'"
            )
        ).one()
        assert tuple(row) == ("EQUITY", None, None, None)
        connection.execute(
            text(
                "INSERT INTO t_security "
                "(id,symbol,market,exchange,security_type,name,currency,status,source,"
                "asset_class,venue_symbol,settle_asset,created_at,updated_at) VALUES "
                "('cx-1','CX:BINANCE:PERP:TSLAUSDT','CX','BINANCE','STOCK_PERP','Tesla perp',"
                "'USD','ACTIVE','EXCHANGE_MANUAL','EXCHANGE_DERIVATIVE','TSLAUSDT','USDT',"
                "'2026-11-20 00:00:00','2026-11-20 00:00:00')"
            )
        )
    # 非 EQUITY 记录携带场所与结算资产，降级必须拒绝。
    with pytest.raises(RuntimeError, match="拒绝降级"):
        command.downgrade(config, "0014")
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM t_security WHERE id='cx-1'"))
    command.downgrade(config, "0014")
    with engine.begin() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "0014"
        columns = {row[1] for row in connection.execute(text("PRAGMA table_info(t_security)"))}
        assert "asset_class" not in columns and "settle_asset" not in columns
    engine.dispose()
