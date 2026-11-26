"""0015 加密平台标的作为独立资产类别：第一批专项回归。

覆盖：显式登记的 CX 身份和长度校验、资产类别/结算资产落库、既有三市场不受影响、
登记冲突与停启用身份、分页组合过滤、不进自选与账本，以及迁移回填和降级守卫。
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
from cross_market.modules.securities.application.schemas import SecurityCreate, SecurityFromQuote
from cross_market.modules.watchlist.application.service import list_quote_targets
from cross_market.shared.config import Settings

ROOT = Path(__file__).resolve().parents[1]
TOKEN = {"Authorization": "Bearer test-token"}
CX_CASES = [
    ("BINANCE", "PERP", "STOCK_PERP"),
    ("BINANCE", "SPOT", "TOKEN_SPOT"),
    ("BITGET", "PERP", "STOCK_PERP"),
    ("BITGET", "SPOT", "TOKEN_SPOT"),
]


# 使用标准 tmp_path fixture；验证命令以 --basetemp 指定项目产物目录，
# 不硬编码仓库外的临时路径，使干净导出树和常规工作区均可运行。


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


@pytest.mark.parametrize(("exchange", "product", "security_type"), CX_CASES)
@pytest.mark.parametrize("length", [40, 41])
def test_cx_symbol_length_boundaries(client, exchange, product, security_type, length):
    prefix = f"CX:{exchange}:{product}:"
    symbol = prefix + "A" * (length - len(prefix))
    body = cx_body(symbol=symbol, exchange=exchange, security_type=security_type)
    assert len(symbol) == length
    if length == 40:
        assert SecurityCreate(**body).symbol == symbol
        response = create_security(client, body)
        assert response.status_code == 201, response.text
        assert response.json()["symbol"] == symbol
        assert response.json()["venue_symbol"] == symbol.removeprefix(prefix)
    else:
        with pytest.raises(ValidationError) as error:
            SecurityCreate(**body)
        detail = error.value.errors()[0]
        assert detail["loc"] == ("symbol",)
        assert detail["type"] == "string_too_long"
        assert detail["ctx"]["max_length"] == 40
        response = create_security(client, body)
        assert response.status_code == 422, response.text
        assert response.json()["code"] == "VALIDATION_ERROR"
        listed = client.get("/api/v1/securities", headers=TOKEN).json()
        assert listed["total"] == 0 and listed["items"] == []


@pytest.mark.parametrize(("exchange", "product", "security_type"), CX_CASES)
def test_cx_symbol_normalization_precedes_length(exchange, product, security_type):
    prefix = f"CX:{exchange}:{product}:"
    symbol = prefix + "A" * (40 - len(prefix))
    raw = " \t" * 40 + symbol.lower() + "\n " * 40
    assert len(raw) > 64
    row = SecurityCreate(
        **cx_body(
            symbol=raw,
            exchange=f" {exchange.lower()} ",
            security_type=f" {security_type.lower()} ",
            underlying_symbol=" us:tsla ",
        )
    )
    assert row.symbol == symbol
    assert row.exchange == exchange
    assert row.security_type == security_type
    assert row.underlying_symbol == "US:TSLA"
    with pytest.raises(ValidationError) as error:
        SecurityCreate(
            **cx_body(
                symbol=" " * 80 + (symbol + "A").lower() + " " * 80,
                exchange=exchange,
                security_type=security_type,
            )
        )
    assert error.value.errors()[0]["type"] == "string_too_long"


def test_from_quote_symbol_limit_preserves_provider_validation():
    assert SecurityFromQuote.model_json_schema()["properties"]["symbol"]["maxLength"] == 40
    assert SecurityFromQuote(symbol=" US:AAPL ", exchange="NASDAQ").symbol == "US:AAPL"
    with pytest.raises(ValidationError) as error:
        SecurityFromQuote(symbol="US:" + "A" * 38, exchange="NASDAQ")
    detail = error.value.errors()[0]
    assert detail["loc"] == ("symbol",)
    assert detail["type"] == "string_too_long"
    assert detail["ctx"]["max_length"] == 40


@pytest.mark.parametrize(("symbol", "exchange"), [("HK:00700", "HKEX"), ("US:TSLA", "NASDAQ")])
@pytest.mark.parametrize("security_type", ["STOCK_PERP", "TOKEN_SPOT"])
def test_hk_us_reject_cx_security_types(client, symbol, exchange, security_type):
    body = {"symbol": symbol, "exchange": exchange, "security_type": security_type, "name": "校验"}
    with pytest.raises(ValidationError):
        SecurityCreate(**body)
    response = create_security(client, body)
    assert response.status_code == 422, response.text
    listed = client.get("/api/v1/securities", headers=TOKEN).json()
    assert listed["total"] == 0 and listed["items"] == []


@pytest.mark.parametrize(("symbol", "exchange"), [("HK:00700", "HKEX"), ("US:TSLA", "NASDAQ")])
@pytest.mark.parametrize("security_type", ["STOCK", "ETF", "ADR"])
def test_hk_us_accept_equity_security_types(symbol, exchange, security_type):
    row = SecurityCreate(symbol=symbol, exchange=exchange, security_type=security_type, name="校验")
    assert row.security_type == security_type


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


@pytest.mark.parametrize(("exchange", "product", "security_type"), CX_CASES)
def test_cx_duplicate_registration_is_conflict(client, exchange, product, security_type):
    body = cx_body(
        symbol=f"CX:{exchange}:{product}:TSLAUSDT", exchange=exchange, security_type=security_type
    )
    original = create_security(client, body)
    assert original.status_code == 201, original.text
    duplicate = create_security(client, body)
    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["code"] == "CONFLICT"
    listed = client.get("/api/v1/securities", headers=TOKEN, params={"market": "CX"}).json()
    assert listed["total"] == 1
    assert listed["items"][0]["id"] == original.json()["id"]


@pytest.mark.parametrize(("exchange", "product", "security_type"), CX_CASES)
def test_cx_status_toggle_preserves_identity(client, exchange, product, security_type):
    response = create_security(
        client,
        cx_body(
            symbol=f"CX:{exchange}:{product}:TSLAUSDT",
            exchange=exchange,
            security_type=security_type,
        ),
    )
    assert response.status_code == 201, response.text
    original = response.json()
    assert original["status"] == "ACTIVE"
    identity = {
        key: value
        for key, value in original.items()
        if key not in {"name", "status", "created_at", "updated_at"}
    }
    for status in ["INACTIVE", "ACTIVE"]:
        updated = client.put(
            f"/api/v1/securities/{original['id']}", headers=TOKEN, json={"status": status}
        )
        assert updated.status_code == 200, updated.text
        row = updated.json()
        assert row["status"] == status
        assert {key: row[key] for key in identity} == identity
        detail = client.get(f"/api/v1/securities/{original['id']}", headers=TOKEN)
        assert detail.status_code == 200, detail.text
        assert detail.json()["status"] == status
        assert {key: detail.json()[key] for key in identity} == identity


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
    bodies = [
        cx_body(),
        cx_body(symbol="CX:BITGET:PERP:TSLAUSDT", exchange="BITGET"),
        cx_body(symbol="CX:BITGET:SPOT:TSLAUSDT", exchange="BITGET", security_type="TOKEN_SPOT"),
        {"symbol": "CN:600519", "exchange": "SSE", "security_type": "STOCK", "name": "贵州茅台"},
    ]
    for body in bodies:
        response = create_security(client, body)
        assert response.status_code == 201, response.text
    equities = client.get(
        "/api/v1/securities", headers=TOKEN, params={"asset_class": "EQUITY"}
    ).json()
    derivatives = client.get(
        "/api/v1/securities", headers=TOKEN, params={"asset_class": "EXCHANGE_DERIVATIVE"}
    ).json()
    assert equities["total"] == 1 and equities["items"][0]["symbol"] == "CN:600519"
    assert derivatives["total"] == 2
    assert all(row["market"] == "CX" for row in derivatives["items"])

    rows = []
    for page in [1, 2, 3, 4]:
        response = client.get(
            "/api/v1/securities",
            headers=TOKEN,
            params={"market": "CX", "page": page, "page_size": 1},
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert (data["total"], data["page"], data["page_size"]) == (3, page, 1)
        assert len(data["items"]) == (1 if page <= 3 else 0)
        rows.extend(data["items"])
    assert [row["symbol"] for row in rows] == sorted(body["symbol"] for body in bodies[:3])
    assert {row["security_type"] for row in rows} == {"STOCK_PERP", "TOKEN_SPOT"}
    assert all(row["market"] == "CX" for row in rows)

    for market, asset_class, expected in [
        ("CX", "EXCHANGE_DERIVATIVE", 2),
        ("CX", "TOKENIZED_EQUITY", 1),
        ("CX", "EQUITY", 0),
        ("CN", "EXCHANGE_DERIVATIVE", 0),
        ("CN", "TOKENIZED_EQUITY", 0),
        ("CN", "EQUITY", 1),
    ]:
        response = client.get(
            "/api/v1/securities",
            headers=TOKEN,
            params={"market": market, "asset_class": asset_class},
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["total"] == len(data["items"]) == expected
        assert all(
            row["market"] == market and row["asset_class"] == asset_class for row in data["items"]
        )


@pytest.mark.parametrize(("exchange", "product", "security_type"), CX_CASES)
def test_cx_security_is_rejected_by_watchlist_without_residue(
    client, exchange, product, security_type
):
    security = create_security(
        client,
        cx_body(
            symbol=f"CX:{exchange}:{product}:TSLAUSDT",
            exchange=exchange,
            security_type=security_type,
        ),
    )
    assert security.status_code == 201, security.text
    group = client.post("/api/v1/watchlist-groups", headers=TOKEN, json={"name": "股票观察"})
    assert group.status_code == 201, group.text
    group_id = group.json()["id"]
    body = {"group_id": group_id, "security_id": security.json()["id"]}
    response = client.post("/api/v1/watchlists", headers=TOKEN, json=body)
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "ASSET_CLASS_NOT_WATCHLIST_ELIGIBLE"
    assert "独立币股观察" in response.json()["message"]
    listed = client.get("/api/v1/watchlists", headers=TOKEN, params={"group_id": group_id})
    assert listed.status_code == 200, listed.text
    assert listed.json()["items"] == []

    async def quote_targets():
        async with client.app.state.session_factory() as session:
            return await list_quote_targets(session)

    assert client.portal.call(quote_targets) == []
    equity = create_security(
        client,
        {"symbol": "CN:600519", "exchange": "SSE", "security_type": "STOCK", "name": "贵州茅台"},
    )
    assert equity.status_code == 201, equity.text
    added = client.post(
        "/api/v1/watchlists",
        headers=TOKEN,
        json={"group_id": group_id, "security_id": equity.json()["id"]},
    )
    assert added.status_code == 201, added.text
    assert added.json()["position"] == 0
    listed = client.get("/api/v1/watchlists", headers=TOKEN, params={"group_id": group_id}).json()
    assert [row["security_id"] for row in listed["items"]] == [equity.json()["id"]]
    assert client.portal.call(quote_targets) == ["CN:600519"]


@pytest.mark.parametrize("status", ["ACTIVE", "INACTIVE"])
@pytest.mark.parametrize("security_type", ["STOCK", "ETF", "ADR"])
def test_equity_watchlist_keeps_existing_status_contract(client, status, security_type):
    security = create_security(
        client,
        {"symbol": "US:TSLA", "exchange": "NASDAQ", "security_type": security_type, "name": "校验"},
    )
    assert security.status_code == 201, security.text
    security_id = security.json()["id"]
    updated = client.put(
        f"/api/v1/securities/{security_id}", headers=TOKEN, json={"status": status}
    )
    assert updated.status_code == 200, updated.text
    group = client.post("/api/v1/watchlist-groups", headers=TOKEN, json={"name": "股票观察"})
    assert group.status_code == 201, group.text
    group_id = group.json()["id"]
    response = client.post(
        "/api/v1/watchlists", headers=TOKEN, json={"group_id": group_id, "security_id": security_id}
    )
    assert response.status_code == 201, response.text
    assert response.json()["security"]["asset_class"] == "EQUITY"
    assert response.json()["security"]["status"] == status
    listed = client.get("/api/v1/watchlists", headers=TOKEN, params={"group_id": group_id}).json()
    assert [row["security_id"] for row in listed["items"]] == [security_id]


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
