"""Bitget 合约账户只读持仓专项测试。

全部 HTTP 走 MockTransport，不触网；凭据测试用临时 SQLite + 独立密钥文件，
验证密文存储与接口不回显。响应字段取自 Bitget v2 文档 / ccxt 字段注释。
"""

import base64
import hashlib
import hmac
import json
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import fakeredis.aioredis
import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cross_market.apps.worker.exchange_account_collector import (
    collect_account_once,
    collect_all_accounts_once,
)
from cross_market.apps.worker.task_registry import registered_tasks
from cross_market.modules.exchange_account.application.schemas import (
    ExchangeAccountError,
    ExchangePositionsResponse,
)
from cross_market.modules.exchange_account.application.service import (
    ExchangeAccountService,
)
from cross_market.modules.exchange_account.domain.positions import (
    AccountRecordError,
    parse_binance_account,
    parse_binance_positions,
    parse_binance_spot_balances,
    parse_bitget_accounts,
    parse_bitget_positions,
    parse_bitget_uta_accounts,
    parse_bitget_uta_positions,
)
from cross_market.modules.exchange_account.infrastructure.binance_private import (
    BinancePrivateSource,
    binance_signature,
    build_binance_request,
)
from cross_market.modules.exchange_account.infrastructure.bitget_private import (
    BitgetPrivateSource,
    ExchangeAccountFailure,
    bitget_signature,
    build_bitget_headers,
)
from cross_market.modules.exchange_account.interfaces.router import router
from cross_market.modules.system.application import exchange_account_settings
from cross_market.modules.system.application.exchange_account_settings import (
    BinanceAccountSettingsInput,
    BitgetAccountSettingsInput,
    load_binance_credentials,
    load_bitget_credentials,
    save_binance_account_settings,
    save_bitget_account_settings,
)
from cross_market.modules.system.infrastructure.models import SystemSetting
from cross_market.modules.system.infrastructure.task_status import task_statuses
from cross_market.modules.system.interfaces.settings import router as settings_router
from cross_market.shared.config import Settings
from cross_market.shared.exceptions import AppError, register_exception_handlers

API_KEY = "bg-qa-api-key-0001"
API_SECRET = "bg-qa-secret-abcdef123456"
PASSPHRASE = "Qa-Passphrase-9"
TOKEN = {"Authorization": "Bearer test-token"}

POSITIONS_RAW = {
    "code": "00000",
    "msg": "success",
    "requestTime": 1700807810221,
    "data": [
        {
            "marginCoin": "USDT",
            "symbol": "BTCUSDT",
            "holdSide": "long",
            "openDelegateSize": "0",
            "marginSize": "3.73555",
            "available": "0.002",
            "locked": "0",
            "total": "0.002",
            "leverage": "20",
            "achievedProfits": "0",
            "openPriceAvg": "37355.5",
            "marginMode": "crossed",
            "posMode": "hedge_mode",
            "unrealizedPL": "0.03",
            "liquidationPrice": "31725.023602417",
            "keepMarginRate": "0.004",
            "markPrice": "37370.5",
            "marginRatio": "0.029550120396",
            "cTime": "1700807507275",
        }
    ],
}
ACCOUNTS_RAW = {
    "code": "00000",
    "msg": "success",
    "requestTime": 1700625127294,
    "data": [
        {
            "marginCoin": "USDT",
            "locked": "0",
            "available": "120.5",
            "crossedMaxAvailable": "0",
            "isolatedMaxAvailable": "0",
            "maxTransferOut": "100",
            "accountEquity": "123.45",
            "usdtEquity": "123.45",
            "btcEquity": "0",
            "crossedRiskRate": "0.12",
            "unrealizedPL": "3.2",
            "coupon": "0",
        }
    ],
}


CLASSIC_MODE_ERROR = {
    "code": "40085",
    "msg": (
        "You are in Unified Account mode, and the Classic Account API is not supported"
        " at this time"
    ),
    "requestTime": 1797522454872,
    "data": None,
}
UTA_POSITIONS_RAW = {
    "code": "00000",
    "msg": "success",
    "requestTime": 1750929905423,
    "data": {
        "list": [
            {
                "category": "USDT-FUTURES",
                "symbol": "BTCUSDT",
                "marginCoin": "USDT",
                "holdMode": "hedge_mode",
                "posSide": "long",
                "marginMode": "crossed",
                "positionBalance": "5.435199",
                "available": "0.001",
                "frozen": "0",
                "total": "0.001",
                "leverage": "20",
                "curRealisedPnl": "0",
                "avgPrice": "107410.3",
                "positionStatus": "normal",
                "unrealisedPnl": "0.0047",
                "liquidationPrice": "0",
                "mmr": "0.004",
                "profitRate": "0.0008647337475591",
                "markPrice": "107415.3",
                "breakEvenPrice": "107539.2",
                "totalFunding": "0",
                "openFeeTotal": "-0.06444618",
                "closeFeeTotal": "0",
                "createdTime": "1750495670699",
                "updatedTime": "1750929883465",
            }
        ]
    },
}
UTA_ACCOUNTS_RAW = {
    "code": "00000",
    "msg": "success",
    "requestTime": 1749980065089,
    "data": {
        "accountEquity": "578.82309563",
        "usdtEquity": "579.43991876",
        "btcEquity": "0.01271934",
        "unrealisedPnl": "-881.80357513",
        "usdtUnrealisedPnl": "-882.74326958",
        "effEquity": "544.98371297",
        "mmr": "34.08",
        "imr": "133.88",
        "mgnRatio": "0.0625",
        "positionValue": "1854.92711852",
        "leverage": "3.4",
        "assets": [
            {
                "coin": "USDT",
                "equity": "545.56447515",
                "usdValue": "544.98371297",
                "balance": "1428.30774473",
                "available": "545.56447515",
                "debt": "0",
                "locked": "0",
                "bonus": "0",
            }
        ],
    },
}


def make_uta_transport(seen: list[httpx.Request]):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.startswith("/api/v2/"):
            return httpx.Response(400, json=CLASSIC_MODE_ERROR)
        if request.url.path == "/api/v3/position/current-position":
            return httpx.Response(200, json=UTA_POSITIONS_RAW)
        if request.url.path == "/api/v3/account/assets":
            return httpx.Response(200, json=UTA_ACCOUNTS_RAW)
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def make_transport(seen: list[httpx.Request], *, positions=None, accounts=None, status=200):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if status != 200:
            return httpx.Response(status, json={"code": "40009", "msg": "denied"})
        if "/position/all-position" in request.url.path:
            return httpx.Response(200, json=POSITIONS_RAW if positions is None else positions)
        if "/account/accounts" in request.url.path:
            return httpx.Response(200, json=ACCOUNTS_RAW if accounts is None else accounts)
        return httpx.Response(404)

    return httpx.MockTransport(handler)


@pytest.fixture
async def factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'account.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(SystemSetting.__table__.create)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def save_credentials(factory, key_file: str) -> None:
    async with factory() as session, session.begin():
        await save_bitget_account_settings(
            session,
            key_file,
            BitgetAccountSettingsInput(
                api_key=API_KEY, api_secret=API_SECRET, passphrase=PASSPHRASE
            ),
        )


def build_service(client, factory, key_file, redis=None, **overrides):
    settings = Settings(**overrides)
    if redis is None:
        redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    return ExchangeAccountService(client, redis, settings, factory, key_file)


# ---------- 签名与请求头 ----------


def test_signature_matches_bitget_concatenation_order():
    timestamp = "1700807507275"
    path = "/api/v2/mix/position/all-position?marginCoin=USDT&productType=USDT-FUTURES"
    expected = base64.b64encode(
        hmac.new(
            API_SECRET.encode(),
            f"{timestamp}GET{path}".encode(),
            hashlib.sha256,
        ).digest()
    ).decode()
    assert bitget_signature(API_SECRET, timestamp, "get", path) == expected
    assert bitget_signature(API_SECRET, timestamp, "GET", path + "&x=1") != expected
    headers = build_bitget_headers(
        API_KEY, API_SECRET, PASSPHRASE, "GET", path, timestamp_ms=int(timestamp)
    )
    assert headers == {
        "ACCESS-KEY": API_KEY,
        "ACCESS-SIGN": expected,
        "ACCESS-TIMESTAMP": timestamp,
        "ACCESS-PASSPHRASE": PASSPHRASE,
    }


# ---------- 领域解析 ----------


def test_parse_positions_keeps_raw_values_and_rejects_invalid_records():
    positions = parse_bitget_positions(POSITIONS_RAW)
    assert len(positions) == 1
    item = positions[0]
    assert item["symbol"] == "BTCUSDT"
    assert item["hold_side"] == "long"
    assert item["total"] == "0.002"
    assert item["open_price_avg"] == "37355.5"
    assert item["mark_price"] == "37370.5"
    assert item["unrealized_pl"] == "0.03"
    assert item["leverage"] == "20"
    assert item["liquidation_price"] == "31725.023602417"
    assert item["c_time_raw"] == "1700807507275"
    assert item["open_time_utc"] == datetime(2023, 11, 24, 6, 31, 47, 275000, tzinfo=UTC)

    broken = json.loads(json.dumps(POSITIONS_RAW))
    broken["data"][0]["markPrice"] = "NaN"
    with pytest.raises(AccountRecordError) as error:
        parse_bitget_positions(broken)
    assert error.value.code == "INVALID_PROVIDER_RECORD"

    wrong_side = json.loads(json.dumps(POSITIONS_RAW))
    wrong_side["data"][0]["holdSide"] = "buy"
    with pytest.raises(AccountRecordError):
        parse_bitget_positions(wrong_side)

    with pytest.raises(AccountRecordError):
        parse_bitget_positions({"code": "40009", "msg": "denied", "data": []})


def test_parse_accounts_finds_usdt_row_and_returns_none_when_missing():
    account = parse_bitget_accounts(ACCOUNTS_RAW)
    assert account == {
        "margin_coin": "USDT",
        "account_equity": "123.45",
        "available": "120.5",
        "unrealized_pl": "3.2",
        "crossed_risk_rate": "0.12",
        "usdt_equity": "123.45",
        "max_transfer_out": "100",
    }
    other = {"code": "00000", "msg": "success", "data": [{"marginCoin": "BTC"}]}
    assert parse_bitget_accounts(other) is None


def test_parse_uta_positions_and_accounts():
    positions = parse_bitget_uta_positions(UTA_POSITIONS_RAW)
    assert len(positions) == 1
    item = positions[0]
    assert item["symbol"] == "BTCUSDT"
    assert item["hold_side"] == "long"
    assert item["total"] == "0.001"
    assert item["open_price_avg"] == "107410.3"
    assert item["mark_price"] == "107415.3"
    assert item["unrealized_pl"] == "0.0047"
    assert item["leverage"] == "20"
    assert item["position_balance"] == "5.435199"
    assert item["margin_size"] is None
    assert item["break_even_price"] == "107539.2"
    assert item["profit_rate"] == "0.0008647337475591"
    assert item["mmr"] == "0.004"
    assert item["position_status"] == "normal"
    assert item["pos_mode"] == "hedge_mode"
    assert item["c_time_raw"] == "1750495670699"
    assert item["open_time_utc"] == datetime(2025, 6, 21, 8, 47, 50, 699000, tzinfo=UTC)

    account = parse_bitget_uta_accounts(UTA_ACCOUNTS_RAW)
    assert account["account_equity"] == "578.82309563"
    assert account["available"] == "545.56447515"
    assert account["unrealized_pl"] == "-881.80357513"
    assert account["usdt_equity"] == "579.43991876"
    assert account["margin_ratio"] == "0.0625"
    assert account["position_value"] == "1854.92711852"
    assert account["mmr"] == "34.08"
    assert account["effective_equity"] == "544.98371297"

    signed = json.loads(json.dumps(UTA_POSITIONS_RAW))
    signed["data"]["list"][0]["breakEvenPrice"] = "-136.78"
    assert parse_bitget_uta_positions(signed)[0]["break_even_price"] == "-136.78"

    broken = json.loads(json.dumps(UTA_POSITIONS_RAW))
    broken["data"]["list"][0]["avgPrice"] = "NaN"
    with pytest.raises(AccountRecordError):
        parse_bitget_uta_positions(broken)
    with pytest.raises(AccountRecordError):
        parse_bitget_uta_positions({"code": "00000", "msg": "success", "data": []})


# ---------- 私有客户端 ----------


async def test_private_source_signs_requests_and_parses_snapshot():
    seen: list[httpx.Request] = []
    async with httpx.AsyncClient(transport=make_transport(seen)) as client:
        source = BitgetPrivateSource(
            client, api_key=API_KEY, api_secret=API_SECRET, passphrase=PASSPHRASE
        )
        positions, account, received_at, account_mode = await source.fetch_snapshot()
    assert account_mode == "CLASSIC"
    assert len(seen) == 2
    assert [request.url.path for request in seen] == [
        "/api/v2/mix/position/all-position",
        "/api/v2/mix/account/accounts",
    ]
    assert [request.url.query.decode() for request in seen] == [
        "marginCoin=USDT&productType=USDT-FUTURES",
        "productType=USDT-FUTURES",
    ]
    for request in seen:
        assert request.method == "GET"
        assert request.headers["ACCESS-KEY"] == API_KEY
        assert request.headers["ACCESS-PASSPHRASE"] == PASSPHRASE
        timestamp = request.headers["ACCESS-TIMESTAMP"]
        assert timestamp.isdigit() and len(timestamp) == 13
        expected = bitget_signature(
            API_SECRET,
            timestamp,
            "GET",
            request.url.path + "?" + request.url.query.decode(),
        )
        assert request.headers["ACCESS-SIGN"] == expected
    assert positions[0]["symbol"] == "BTCUSDT"
    assert account["account_equity"] == "123.45"
    assert received_at.tzinfo is not None


async def test_private_source_falls_back_to_uta_when_classic_is_unsupported():
    seen: list[httpx.Request] = []
    async with httpx.AsyncClient(transport=make_uta_transport(seen)) as client:
        source = BitgetPrivateSource(
            client, api_key=API_KEY, api_secret=API_SECRET, passphrase=PASSPHRASE
        )
        positions, account, received_at, account_mode = await source.fetch_snapshot()
    assert account_mode == "UTA"
    assert [request.url.path for request in seen] == [
        "/api/v2/mix/position/all-position",
        "/api/v3/position/current-position",
        "/api/v3/account/assets",
    ]
    assert seen[1].url.query.decode() == "category=USDT-FUTURES"
    assert seen[2].url.query.decode() == ""
    for request in seen[1:]:
        timestamp = request.headers["ACCESS-TIMESTAMP"]
        query = request.url.query.decode()
        path = request.url.path + (f"?{query}" if query else "")
        assert request.headers["ACCESS-SIGN"] == bitget_signature(
            API_SECRET, timestamp, "GET", path
        )
    assert positions[0]["symbol"] == "BTCUSDT"
    assert positions[0]["position_balance"] == "5.435199"
    assert account["available"] == "545.56447515"
    assert account["margin_ratio"] == "0.0625"
    assert received_at.tzinfo is not None


async def test_service_supports_uta_account_mode(factory, tmp_path):
    key_file = str(tmp_path / "settings.key")
    await save_credentials(factory, key_file)
    seen: list[httpx.Request] = []
    async with httpx.AsyncClient(transport=make_uta_transport(seen)) as client:
        service = build_service(client, factory, key_file)
        response = await service.get_positions(refresh=True)
    assert response.account_mode == "UTA"
    assert response.error is None and response.quality_status == "UNKNOWN"
    assert response.positions[0].symbol == "BTCUSDT"
    assert response.positions[0].position_balance == "5.435199"
    assert response.positions[0].break_even_price == "107539.2"
    assert response.account is not None
    assert response.account.account_equity == "578.82309563"
    assert response.account.available == "545.56447515"
    assert response.account.margin_ratio == "0.0625"
    assert len(seen) == 3


async def test_private_source_maps_auth_rejection_and_http_status():
    async with httpx.AsyncClient(transport=make_transport([], status=401)) as client:
        source = BitgetPrivateSource(
            client, api_key=API_KEY, api_secret=API_SECRET, passphrase=PASSPHRASE
        )
        with pytest.raises(ExchangeAccountFailure) as error:
            await source.fetch_positions()
    assert error.value.code == "AUTH_FAILED"

    rejected = {"code": "40009", "msg": "apikey invalid"}
    async with httpx.AsyncClient(
        transport=make_transport([], positions=rejected)
    ) as client:
        source = BitgetPrivateSource(
            client, api_key=API_KEY, api_secret=API_SECRET, passphrase=PASSPHRASE
        )
        with pytest.raises(ExchangeAccountFailure) as error:
            await source.fetch_positions()
    assert error.value.code == "PROVIDER_REJECTED"


# ---------- 凭据设置：加密存储与不回显 ----------


async def test_settings_roundtrip_encrypts_credentials(factory, tmp_path):
    key_file = str(tmp_path / "settings.key")
    async with factory() as session, session.begin():
        saved = await save_bitget_account_settings(
            session,
            key_file,
            BitgetAccountSettingsInput(
                api_key=API_KEY, api_secret=API_SECRET, passphrase=PASSPHRASE
            ),
        )
        assert saved.configured is True
        assert saved.api_key_configured and saved.api_secret_configured
        assert saved.passphrase_configured
    async with factory() as session:
        row = await session.scalar(
            select(SystemSetting).where(SystemSetting.key == exchange_account_settings.BITGET_KEY)
        )
        stored_text = json.dumps(row.value)
        for secret in (API_KEY, API_SECRET, PASSPHRASE):
            assert secret not in stored_text
        assert await load_bitget_credentials(session, key_file) == {
            "api_key": API_KEY,
            "api_secret": API_SECRET,
            "passphrase": PASSPHRASE,
        }
    # 留空字段沿用已保存值。
    async with factory() as session, session.begin():
        kept = await save_bitget_account_settings(
            session, key_file, BitgetAccountSettingsInput()
        )
        assert kept.configured is True
    async with factory() as session, session.begin():
        with pytest.raises(AppError) as error:
            await save_bitget_account_settings(
                session,
                key_file,
                BitgetAccountSettingsInput(api_key=SecretStr("bad key with space")),
            )
        assert error.value.code == "BITGET_ACCOUNT_CONFIG_INVALID"
        assert "bad key with space" not in error.value.message


async def test_settings_api_never_returns_secrets(factory, tmp_path):
    key_file = str(tmp_path / "settings.key")
    app = FastAPI()
    app.state.settings = SimpleNamespace(
        api_token=SecretStr("test-token"),
        system_settings_key_file=key_file,
    )
    app.state.session_factory = factory
    app.state.engine = factory.kw["bind"]
    register_exception_handlers(app)
    app.include_router(settings_router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/api/v1/system/settings/exchange/bitget")).status_code == 401
        initial = await client.get("/api/v1/system/settings/exchange/bitget", headers=TOKEN)
        assert initial.status_code == 200 and initial.json()["configured"] is False

        partial = await client.put(
            "/api/v1/system/settings/exchange/bitget",
            json={"api_key": API_KEY},
            headers=TOKEN,
        )
        assert partial.status_code == 422
        assert partial.json()["code"] == "BITGET_ACCOUNT_CONFIG_INVALID"
        bad = await client.put(
            "/api/v1/system/settings/exchange/bitget",
            json={"api_key": API_KEY, "api_secret": "bad secret", "passphrase": PASSPHRASE},
            headers=TOKEN,
        )
        assert bad.status_code == 422
        assert "bad secret" not in bad.text

        saved = await client.put(
            "/api/v1/system/settings/exchange/bitget",
            json={"api_key": API_KEY, "api_secret": API_SECRET, "passphrase": PASSPHRASE},
            headers=TOKEN,
        )
        assert saved.status_code == 200
        body = saved.json()
        assert body["configured"] is True and body["api_key_configured"] is True
        for secret in (API_KEY, API_SECRET, PASSPHRASE):
            assert secret not in saved.text

        read = await client.get("/api/v1/system/settings/exchange/bitget", headers=TOKEN)
        assert read.status_code == 200 and read.json()["configured"] is True
        for secret in (API_KEY, API_SECRET, PASSPHRASE):
            assert secret not in read.text

        deleted = await client.delete(
            "/api/v1/system/settings/exchange/bitget", headers=TOKEN
        )
        assert deleted.status_code == 204
        after = await client.get("/api/v1/system/settings/exchange/bitget", headers=TOKEN)
        assert after.json()["configured"] is False


# ---------- 服务层：缓存、失败降级 ----------


async def test_service_not_configured_makes_no_request(factory, tmp_path):
    key_file = str(tmp_path / "settings.key")
    seen: list[httpx.Request] = []
    async with httpx.AsyncClient(transport=make_transport(seen)) as client:
        service = build_service(client, factory, key_file)
        response = await service.get_positions(refresh=True)
    assert response.configured is False
    assert response.error is not None and response.error.code == "NOT_CONFIGURED"
    assert response.positions == [] and response.quality_status == "UNAVAILABLE"
    assert seen == []


async def test_service_caches_snapshot_and_degrades_stale_on_failure(factory, tmp_path):
    key_file = str(tmp_path / "settings.key")
    await save_credentials(factory, key_file)
    seen: list[httpx.Request] = []
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    async with httpx.AsyncClient(transport=make_transport(seen)) as client:
        service = build_service(client, factory, key_file, redis=redis)
        first = await service.get_positions()
        assert first.configured is True
        assert first.error is None and first.quality_status == "UNKNOWN"
        assert first.positions[0].symbol == "BTCUSDT"
        assert first.account is not None and first.account.account_equity == "123.45"
        assert len(seen) == 2
        # 新鲜缓存命中，不再发起请求。
        second = await service.get_positions()
        assert second.received_at == first.received_at
        assert len(seen) == 2
        # 强制刷新再发两次请求。
        third = await service.get_positions(refresh=True)
        assert third.error is None and len(seen) == 4
    # 上游失败：保留旧快照降 STALE，不补零。
    async with httpx.AsyncClient(transport=make_transport([], status=500)) as client:
        service = build_service(client, factory, key_file, redis=redis)
        stale = await service.get_positions(refresh=True)
    assert stale.quality_status == "STALE"
    assert stale.error is not None and stale.error.code == "PROVIDER_HTTP_ERROR"
    assert stale.positions[0].symbol == "BTCUSDT"
    assert stale.account is not None
    assert any("STALE" in warning for warning in stale.warnings)


async def test_service_without_cache_returns_empty_on_auth_failure(factory, tmp_path):
    key_file = str(tmp_path / "settings.key")
    await save_credentials(factory, key_file)
    async with httpx.AsyncClient(transport=make_transport([], status=401)) as client:
        service = build_service(client, factory, key_file)
        response = await service.get_positions(refresh=True)
    assert response.configured is True
    assert response.quality_status == "UNAVAILABLE"
    assert response.error is not None and response.error.code == "AUTH_FAILED"
    assert response.positions == [] and response.account is None
    assert API_KEY not in response.model_dump_json()


# ---------- 路由鉴权 ----------


async def test_positions_router_requires_token_and_refreshes(factory, tmp_path):
    key_file = str(tmp_path / "settings.key")
    await save_credentials(factory, key_file)
    seen: list[httpx.Request] = []
    async with httpx.AsyncClient(transport=make_transport(seen)) as client:
        service = build_service(client, factory, key_file)
        app = FastAPI()
        app.state.settings = Settings(api_token=SecretStr("test-token"))
        app.state.exchange_account_service = service
        register_exception_handlers(app)
        app.include_router(router)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as api:
            assert (
                await api.get("/api/v1/exchange-accounts/bitget/positions")
            ).status_code == 401
            read = await api.get(
                "/api/v1/exchange-accounts/bitget/positions", headers=TOKEN
            )
            assert read.status_code == 200
            assert read.json()["positions"][0]["symbol"] == "BTCUSDT"
            refreshed = await api.post(
                "/api/v1/exchange-accounts/bitget/positions/refresh", headers=TOKEN
            )
            assert refreshed.status_code == 200
            assert refreshed.json()["quality_status"] == "UNKNOWN"


# ---------- Worker 任务与系统状态 ----------


async def test_collect_account_once_maps_states():
    class FakeService:
        def __init__(self, response):
            self.response = response

        async def get_positions(self, refresh=False):
            assert refresh is True
            return self.response

    now = datetime.now(UTC)
    ok = ExchangePositionsResponse(configured=True, quality_status="UNKNOWN", checked_at=now)
    assert await collect_account_once(FakeService(ok)) == (
        "success",
        0,
        0,
        "BITGET_ACCOUNT_UPDATED",
    )
    missing = ExchangePositionsResponse(
        configured=False,
        quality_status="UNAVAILABLE",
        error=ExchangeAccountError(code="NOT_CONFIGURED", message="未配置"),
        checked_at=now,
    )
    assert await collect_account_once(FakeService(missing)) == (
        "idle",
        0,
        0,
        "NOT_CONFIGURED",
    )
    failed = ExchangePositionsResponse(
        configured=True,
        quality_status="UNAVAILABLE",
        error=ExchangeAccountError(code="AUTH_FAILED", message="鉴权失败"),
        checked_at=now,
    )
    assert await collect_account_once(FakeService(failed)) == (
        "error",
        0,
        1,
        "AUTH_FAILED",
    )


def test_task_registry_registers_account_collector_when_enabled():
    settings = Settings(exchange_account_enabled=True)
    tasks = registered_tasks(
        session_factory=object(), settings=settings, exchange_account_service=object()
    )
    assert any(
        getattr(task.func, "__name__", "") == "exchange_account_collector" for task in tasks
    )
    disabled = registered_tasks(
        session_factory=object(),
        settings=Settings(exchange_account_enabled=False),
        exchange_account_service=object(),
    )
    assert all(
        getattr(task.func, "__name__", "") != "exchange_account_collector"
        for task in disabled
    )


async def test_task_status_reports_account_collector_idle_and_disabled():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    payload = {
        "state": "idle",
        "detail": "NOT_CONFIGURED",
        "symbol_count": 0,
        "checked_at": (datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
        "last_success_at": None,
    }
    await redis.set(
        "health:worker:task:exchange_account_collector", json.dumps(payload), ex=180
    )
    statuses = {
        item.name: item
        for item in await task_statuses(redis, Settings(exchange_account_enabled=True))
    }
    account = statuses["exchange_account_collector"]
    assert account.status == "idle"
    assert "尚未在系统设置页配置 Bitget 或币安只读 API 凭据" in account.detail

    disabled = {
        item.name: item
        for item in await task_statuses(redis, Settings(exchange_account_enabled=False))
    }
    assert disabled["exchange_account_collector"].status == "disabled"


# ---------- 币安：签名、解析、私有客户端、凭据、服务与路由 ----------

BINANCE_KEY = "bn-qa-api-key-0001"
BINANCE_SECRET = "bn-qa-secret-abcdef123456"

BINANCE_POSITIONS_RAW = [
    {
        "symbol": "BTCUSDT",
        "positionSide": "BOTH",
        "positionAmt": "0.500",
        "entryPrice": "42000.10",
        "breakEvenPrice": "42001.50",
        "markPrice": "42100.00",
        "unRealizedProfit": "49.95",
        "liquidationPrice": "0",
        "leverage": "10",
        "maxNotional": "1000000",
        "marginType": "cross",
        "isolatedMargin": "0.00000000",
        "notional": "21050.00",
        "marginAsset": "USDT",
        "isolatedWallet": "0.00000000",
        "updateTime": 1700000000123,
    },
    {
        "symbol": "ETHUSDT",
        "positionSide": "BOTH",
        "positionAmt": "-2.000",
        "entryPrice": "2300.00",
        "markPrice": "2290.00",
        "unRealizedProfit": "20.00",
        "liquidationPrice": "0",
        "leverage": "5",
        "marginType": "cross",
        "isolatedMargin": "0.00000000",
        "notional": "4580.00",
        "marginAsset": "USDT",
        "isolatedWallet": "0.00000000",
        "updateTime": 1700000000456,
    },
    {
        "symbol": "SOLUSDT",
        "positionSide": "BOTH",
        "positionAmt": "3.000",
        "entryPrice": "100.00",
        "markPrice": "101.00",
        "unRealizedProfit": "3.00",
        "liquidationPrice": "80.00",
        "leverage": "3",
        "marginType": "isolated",
        "isolatedMargin": "101.50",
        "notional": "303.00",
        "marginAsset": "USDT",
        "isolatedWallet": "101.50",
        "updateTime": 1700000000789,
    },
    {
        "symbol": "XRPUSDT",
        "positionSide": "BOTH",
        "positionAmt": "0",
        "entryPrice": "0.0",
        "markPrice": "0.5",
        "unRealizedProfit": "0",
        "liquidationPrice": "0",
        "leverage": "20",
        "marginType": "cross",
        "isolatedMargin": "0",
        "notional": "0",
        "marginAsset": "USDT",
        "isolatedWallet": "0",
        "updateTime": 0,
    },
]
BINANCE_ACCOUNT_RAW = {
    "feeTier": 0,
    "canTrade": True,
    "updateTime": 0,
    "totalInitialMargin": "2115.30",
    "totalMaintMargin": "215.10",
    "totalWalletBalance": "12500.55",
    "totalUnrealizedProfit": "72.95",
    "totalMarginBalance": "12573.50",
    "totalPositionInitialMargin": "2115.30",
    "availableBalance": "10458.00",
    "maxWithdrawAmount": "10458.00",
    "assets": [],
    "positions": [],
}
BINANCE_SPOT_RAW = {
    "accountType": "SPOT",
    "canTrade": True,
    "balances": [
        {"asset": "BTC", "free": "0.10000000", "locked": "0.00000000"},
        {"asset": "USDT", "free": "50.50000000", "locked": "10.00000000"},
        {"asset": "ETH", "free": "0.00000000", "locked": "0.00000000"},
    ],
}


def _query_pairs(request: httpx.Request) -> dict[str, str]:
    return dict(pair.split("=", 1) for pair in request.url.query.decode().split("&"))


def build_binance_service(client, factory, key_file, redis=None):
    if redis is None:
        redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    return ExchangeAccountService(client, redis, Settings(), factory, key_file, venue="BINANCE")


def make_binance_transport(
    seen: list[httpx.Request],
    *,
    positions=None,
    account=None,
    spot=None,
    spot_status=200,
    skew_first=False,
    statuses=None,
):
    statuses = statuses or {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        override = statuses.get(path)
        if override is not None:
            return override
        if path.endswith("/time"):
            return httpx.Response(200, json={"serverTime": int(time.time() * 1000)})
        if path == "/fapi/v2/positionRisk":
            if skew_first and not any(
                item.url.path == "/fapi/v2/positionRisk" for item in seen[:-1]
            ):
                return httpx.Response(
                    400, json={"code": -1021, "msg": "Timestamp outside recvWindow"}
                )
            return httpx.Response(
                200, json=BINANCE_POSITIONS_RAW if positions is None else positions
            )
        if path == "/fapi/v3/account":
            return httpx.Response(200, json=BINANCE_ACCOUNT_RAW if account is None else account)
        if path == "/api/v3/account":
            if spot_status != 200:
                return httpx.Response(spot_status, json={"code": -2015, "msg": "Invalid key"})
            return httpx.Response(200, json=BINANCE_SPOT_RAW if spot is None else spot)
        return httpx.Response(404)

    return httpx.MockTransport(handler)


async def save_binance(factory, key_file: str) -> None:
    async with factory() as session, session.begin():
        await save_binance_account_settings(
            session,
            key_file,
            BinanceAccountSettingsInput(api_key=BINANCE_KEY, api_secret=BINANCE_SECRET),
        )


def test_binance_signature_covers_timestamp_and_recv_window():
    path, headers = build_binance_request(
        BINANCE_KEY, BINANCE_SECRET, "/fapi/v3/account", {}, 1700000000000
    )
    assert headers == {"X-MBX-APIKEY": BINANCE_KEY}
    query, signature = path.split("&signature=")
    assert query == "/fapi/v3/account?recvWindow=5000&timestamp=1700000000000"
    assert signature == binance_signature(BINANCE_SECRET, query.split("?", 1)[1])
    assert binance_signature(BINANCE_SECRET, "a=1") != binance_signature(BINANCE_SECRET, "a=2")
    with_params, _ = build_binance_request(
        BINANCE_KEY, BINANCE_SECRET, "/fapi/v3/account", {"b": "2", "a": "1"}, 1
    )
    assert with_params.startswith("/fapi/v3/account?a=1&b=2&recvWindow=5000&timestamp=1&signature=")


def test_parse_binance_positions_supports_one_way_and_hedge_modes():
    positions = parse_binance_positions(BINANCE_POSITIONS_RAW)
    assert [item["symbol"] for item in positions] == ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    long_one_way, short_one_way, hedge_long = positions
    assert long_one_way["hold_side"] == "long" and long_one_way["pos_mode"] == "one_way_mode"
    assert long_one_way["position_amt"] == "0.500" and long_one_way["total"] == "0.500"
    assert long_one_way["liquidation_price"] is None
    assert long_one_way["break_even_price"] == "42001.50"
    assert long_one_way["notional"] == "21050.00"
    assert short_one_way["hold_side"] == "short"
    assert short_one_way["position_amt"] == "-2.000" and short_one_way["total"] == "2.000"
    assert hedge_long["hold_side"] == "long" and hedge_long["pos_mode"] == "one_way_mode"
    assert hedge_long["liquidation_price"] == "80.00"
    assert hedge_long["margin_size"] == "101.50" and hedge_long["margin_mode"] == "isolated"

    broken = json.loads(json.dumps(BINANCE_POSITIONS_RAW))
    broken[0]["positionSide"] = "BUY"
    with pytest.raises(AccountRecordError):
        parse_binance_positions(broken)
    broken = json.loads(json.dumps(BINANCE_POSITIONS_RAW))
    broken[0]["entryPrice"] = "0"
    with pytest.raises(AccountRecordError):
        parse_binance_positions(broken)
    with pytest.raises(AccountRecordError):
        parse_binance_positions({"code": -2015, "msg": "Invalid API-key"})

    hedge = json.loads(json.dumps(BINANCE_POSITIONS_RAW))
    for item in hedge:
        item["positionSide"] = "LONG" if item["positionAmt"] != "0" else "SHORT"
    hedge[1]["positionSide"] = "SHORT"
    parsed = parse_binance_positions(hedge)
    assert [item["pos_mode"] for item in parsed] == ["hedge_mode"] * 3
    assert [item["hold_side"] for item in parsed] == ["long", "short", "long"]


def test_parse_binance_account_and_spot_balances():
    account = parse_binance_account(BINANCE_ACCOUNT_RAW)
    assert account["account_equity"] == "12573.50"
    assert account["available"] == "10458.00"
    assert account["unrealized_pl"] == "72.95"
    assert account["usdt_equity"] == "12500.55"
    assert account["max_transfer_out"] == "10458.00"
    assert account["position_value"] == "2115.30"
    assert account["mmr"] == "215.10"
    assert account["margin_ratio"] is None

    balances = parse_binance_spot_balances(BINANCE_SPOT_RAW)
    assert balances == [
        {"asset": "BTC", "free": "0.10000000", "locked": "0.00000000"},
        {"asset": "USDT", "free": "50.50000000", "locked": "10.00000000"},
    ]
    with pytest.raises(AccountRecordError):
        parse_binance_spot_balances({"balances": [{"asset": "BTC", "free": "NaN", "locked": "0"}]})
    # 线上 v3 positionRisk 不返回 leverage/marginType：缺失为 None，不补默认值、不整份拒绝。
    v3_style = json.loads(json.dumps(BINANCE_POSITIONS_RAW[:1]))
    for field in ("leverage", "marginType", "breakEvenPrice"):
        v3_style[0].pop(field)
    minimal = parse_binance_positions(v3_style)
    assert minimal[0]["leverage"] is None and minimal[0]["margin_mode"] is None
    assert minimal[0]["break_even_price"] is None
    # liquidationPrice 缺失或为空字符串时不得抛 TypeError（P0 回归）。
    for missing_val in (None, ""):
        no_liq = json.loads(json.dumps(BINANCE_POSITIONS_RAW[:1]))
        if missing_val is None:
            no_liq[0].pop("liquidationPrice", None)
        else:
            no_liq[0]["liquidationPrice"] = ""
        parsed_no_liq = parse_binance_positions(no_liq)
        assert parsed_no_liq[0]["liquidation_price"] is None
    # 线上现货余额含单字母零余额占位币种：零余额跳过；非零单字母币种可保留。
    mixed = {
        "balances": [
            {"asset": "T", "free": "0.00000000", "locked": "0.00000000"},
            {"asset": "USDC", "free": "0.54794520", "locked": "0.00000000"},
            {"asset": "X", "free": "1.5", "locked": "0.0"},
        ]
    }
    assert parse_binance_spot_balances(mixed) == [
        {"asset": "USDC", "free": "0.54794520", "locked": "0.00000000"},
        {"asset": "X", "free": "1.5", "locked": "0.0"},
    ]
    # 线上 v2 positionRisk 不返回 marginAsset：USDⓈ-M 按 USDT 标注，不整份拒绝。
    v2_style = json.loads(json.dumps(BINANCE_POSITIONS_RAW[:1]))
    v2_style[0].pop("marginAsset")
    assert parse_binance_positions(v2_style)[0]["margin_coin"] == "USDT"
    v2_style[0]["marginAsset"] = 123
    with pytest.raises(AccountRecordError):
        parse_binance_positions(v2_style)
    with pytest.raises(AccountRecordError):
        parse_binance_account({"code": -2015, "msg": "Invalid API-key"})


async def test_binance_private_source_syncs_clock_and_signs_every_request():
    seen: list[httpx.Request] = []
    async with httpx.AsyncClient(transport=make_binance_transport(seen)) as client:
        source = BinancePrivateSource(client, api_key=BINANCE_KEY, api_secret=BINANCE_SECRET)
        positions, account, spot, received_at, mode, spot_error = await source.fetch_snapshot()
    assert mode == "ONE_WAY" and spot_error is None
    assert len(positions) == 3 and spot[0]["asset"] == "BTC"
    assert account["account_equity"] == "12573.50"
    assert received_at.tzinfo is not None
    assert [(request.url.host, request.url.path) for request in seen] == [
        ("fapi.binance.com", "/fapi/v1/time"),
        ("fapi.binance.com", "/fapi/v2/positionRisk"),
        ("fapi.binance.com", "/fapi/v3/account"),
        ("api.binance.com", "/api/v3/time"),
        ("api.binance.com", "/api/v3/account"),
    ]
    # 合约两次签名请求共用一次时钟校准；现货域独立校准。
    assert "X-MBX-APIKEY" not in seen[0].headers
    for request in seen[1:]:
        if request.url.path.endswith("/time"):
            continue
        assert request.method == "GET"
        assert request.headers["X-MBX-APIKEY"] == BINANCE_KEY
        query = request.url.query.decode()
        signed, signature = query.rsplit("&signature=", 1)
        assert signature == binance_signature(BINANCE_SECRET, signed)
        assert "recvWindow=5000" in signed and "timestamp=" in signed
    timestamps = [
        int(_query_pairs(request)["timestamp"])
        for request in seen[1:]
        if not request.url.path.endswith("/time")
    ]
    # 合约域只校准一次时间；三次签名时间戳均为「本地时钟 + 校准偏移」，彼此相差在秒级以内。
    local_now = time.time() * 1000
    assert all(abs(stamp - local_now) < 60_000 for stamp in timestamps)
    assert max(timestamps[:3]) - min(timestamps[:3]) < 5_000


async def test_binance_private_source_resyncs_clock_after_skew_rejection():
    seen: list[httpx.Request] = []
    transport = make_binance_transport(seen, skew_first=True)
    async with httpx.AsyncClient(transport=transport) as client:
        source = BinancePrivateSource(client, api_key=BINANCE_KEY, api_secret=BINANCE_SECRET)
        positions, _ = await source.fetch_positions()
    assert len(positions) == 3
    assert [request.url.path for request in seen] == [
        "/fapi/v1/time",
        "/fapi/v2/positionRisk",
        "/fapi/v1/time",
        "/fapi/v2/positionRisk",
    ]


async def test_binance_private_source_maps_failures_to_stable_codes():
    async def run(**overrides):
        seen: list[httpx.Request] = []
        transport = make_binance_transport(seen, **overrides)
        async with httpx.AsyncClient(transport=transport) as client:
            source = BinancePrivateSource(client, api_key=BINANCE_KEY, api_secret=BINANCE_SECRET)
            with pytest.raises(ExchangeAccountFailure) as error:
                await source.fetch_positions()
        return error.value.code

    denied = httpx.Response(401, json={"code": -2015, "msg": "Invalid API-key, IP, or permissions"})
    limited = httpx.Response(429, json={"code": -1003, "msg": "Too many requests"})
    assert await run(statuses={"/fapi/v2/positionRisk": denied}) == "AUTH_FAILED"
    assert await run(statuses={"/fapi/v2/positionRisk": limited}) == "PROVIDER_RATE_LIMIT"
    assert (
        await run(statuses={"/fapi/v2/positionRisk": httpx.Response(451)}) == "LOCATION_RESTRICTED"
    )
    assert (
        await run(statuses={"/fapi/v2/positionRisk": httpx.Response(503, text="<html>")})
        == "PROVIDER_HTTP_ERROR"
    )
    assert (
        await run(statuses={"/fapi/v1/time": httpx.Response(200, json={"serverTime": "x"})})
        == "INVALID_PROVIDER_RECORD"
    )
    seen: list[httpx.Request] = []
    async with httpx.AsyncClient(
        transport=make_binance_transport(
            seen, statuses={"/fapi/v1/time": httpx.Response(200, json={"serverTime": 1})}
        )
    ) as client:
        source = BinancePrivateSource(client, api_key=BINANCE_KEY, api_secret=BINANCE_SECRET)
        with pytest.raises(ExchangeAccountFailure) as error:
            await source.fetch_positions()
    assert error.value.code == "CLOCK_UNRELIABLE"
    assert len(seen) == 1


async def test_binance_settings_roundtrip_and_venue_isolation(factory, tmp_path):
    key_file = str(tmp_path / "settings.key")
    await save_credentials(factory, key_file)
    async with factory() as session, session.begin():
        saved = await save_binance_account_settings(
            session,
            key_file,
            BinanceAccountSettingsInput(api_key=BINANCE_KEY, api_secret=BINANCE_SECRET),
        )
        assert saved.venue == "BINANCE" and saved.configured is True
        assert saved.api_key_configured and saved.api_secret_configured
    async with factory() as session:
        row = await session.scalar(
            select(SystemSetting).where(SystemSetting.key == exchange_account_settings.BINANCE_KEY)
        )
        stored_text = json.dumps(row.value)
        assert BINANCE_KEY not in stored_text and BINANCE_SECRET not in stored_text
        assert set(row.value) == {"api_key_ciphertext", "api_secret_ciphertext"}
        assert await load_binance_credentials(session, key_file) == {
            "api_key": BINANCE_KEY,
            "api_secret": BINANCE_SECRET,
        }
        # 币安密文不能拿 Bitget 的 AAD 解密，两所凭据互不可读。
        with pytest.raises(AppError) as error:
            exchange_account_settings.decrypt_secret(
                key_file, row.value["api_key_ciphertext"], exchange_account_settings.BITGET_AAD
            )
        assert error.value.code == "SYSTEM_SETTINGS_DECRYPT_FAILED"
        # Bitget 凭据不受影响。
        assert (await load_bitget_credentials(session, key_file))["api_key"] == API_KEY
    async with factory() as session, session.begin():
        kept = await save_binance_account_settings(session, key_file, BinanceAccountSettingsInput())
        assert kept.configured is True
        with pytest.raises(AppError) as error:
            await save_binance_account_settings(
                session, key_file, BinanceAccountSettingsInput(api_key=SecretStr("bad key"))
            )
        assert error.value.code == "BINANCE_ACCOUNT_CONFIG_INVALID"
    async with factory() as session:
        assert (await load_binance_credentials(session, key_file))["api_secret"] == BINANCE_SECRET


async def test_binance_settings_api_never_returns_secrets(factory, tmp_path):
    key_file = str(tmp_path / "settings.key")
    app = FastAPI()
    app.state.settings = SimpleNamespace(
        api_token=SecretStr("test-token"), system_settings_key_file=key_file
    )
    app.state.session_factory = factory
    app.state.engine = factory.kw["bind"]
    register_exception_handlers(app)
    app.include_router(settings_router)
    url = "/api/v1/system/settings/exchange/binance"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(url)).status_code == 401
        initial = await client.get(url, headers=TOKEN)
        assert initial.status_code == 200 and initial.json()["configured"] is False
        partial = await client.put(url, json={"api_key": BINANCE_KEY}, headers=TOKEN)
        assert partial.status_code == 422
        assert partial.json()["code"] == "BINANCE_ACCOUNT_CONFIG_INVALID"
        saved = await client.put(
            url,
            json={"api_key": BINANCE_KEY, "api_secret": BINANCE_SECRET},
            headers=TOKEN,
        )
        assert saved.status_code == 200 and saved.json()["configured"] is True
        assert BINANCE_KEY not in saved.text and BINANCE_SECRET not in saved.text
        read = await client.get(url, headers=TOKEN)
        assert read.json()["api_secret_configured"] is True
        assert "passphrase_configured" not in read.json()
        # 币安凭据不影响 Bitget 配置。
        bitget = await client.get("/api/v1/system/settings/exchange/bitget", headers=TOKEN)
        assert bitget.json()["configured"] is False
        assert (await client.delete(url, headers=TOKEN)).status_code == 204
        assert (await client.get(url, headers=TOKEN)).json()["configured"] is False


async def test_binance_service_returns_snapshot_with_spot_balances(factory, tmp_path):
    key_file = str(tmp_path / "settings.key")
    await save_binance(factory, key_file)
    seen: list[httpx.Request] = []
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    async with httpx.AsyncClient(transport=make_binance_transport(seen)) as client:
        service = ExchangeAccountService(
            client, redis, Settings(), factory, key_file, venue="BINANCE"
        )
        first = await service.get_positions(refresh=True)
    assert first.venue == "BINANCE" and first.product_type == "USDM-PERPETUAL"
    assert first.source == "binance_usdm_private" and first.account_mode == "ONE_WAY"
    assert first.error is None and first.quality_status == "UNKNOWN"
    assert [item.symbol for item in first.positions] == ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    assert first.positions[1].hold_side == "short" and first.positions[1].total == "2.000"
    assert first.account is not None and first.account.account_equity == "12573.50"
    assert [item.asset for item in first.spot_balances] == ["BTC", "USDT"]
    assert first.spot_balances[1].locked == "10.00000000"
    assert len(seen) == 5 and BINANCE_KEY not in first.model_dump_json()
    assert await redis.exists("exchange_account:binance:v1")
    assert not await redis.exists("exchange_account:bitget:v1")
    # 新鲜缓存命中不再请求；强制刷新再发 5 个请求。
    async with httpx.AsyncClient(transport=make_binance_transport(seen)) as client:
        service = ExchangeAccountService(
            client, redis, Settings(), factory, key_file, venue="BINANCE"
        )
        assert (await service.get_positions()).received_at == first.received_at
        assert len(seen) == 5
        await service.get_positions(refresh=True)
        assert len(seen) == 10


async def test_binance_service_keeps_futures_snapshot_when_spot_fails(factory, tmp_path):
    key_file = str(tmp_path / "settings.key")
    await save_binance(factory, key_file)
    seen: list[httpx.Request] = []
    transport = make_binance_transport(seen, spot_status=429)
    async with httpx.AsyncClient(transport=transport) as client:
        service = build_binance_service(client, factory, key_file)
        response = await service.get_positions(refresh=True)
    assert response.error is None and len(response.positions) == 3
    assert response.spot_balances == []
    assert any("现货余额查询失败" in warning and "限流" in warning for warning in response.warnings)


async def test_binance_service_degrades_and_reports_not_configured(factory, tmp_path):
    key_file = str(tmp_path / "settings.key")
    seen: list[httpx.Request] = []
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    async with httpx.AsyncClient(transport=make_binance_transport(seen)) as client:
        service = ExchangeAccountService(
            client, redis, Settings(), factory, key_file, venue="BINANCE"
        )
        missing = await service.get_positions(refresh=True)
        assert missing.configured is False
        assert missing.error is not None and missing.error.code == "NOT_CONFIGURED"
        assert "币安" in missing.error.message and seen == []
        assert missing.product_type == "USDM-PERPETUAL" and missing.account_mode == "ONE_WAY"
        await save_binance(factory, key_file)
        await service.get_positions(refresh=True)
    denied = httpx.Response(401, json={"code": -2015, "msg": "Invalid API-key"})
    transport = make_binance_transport(seen, statuses={"/fapi/v2/positionRisk": denied})
    async with httpx.AsyncClient(transport=transport) as client:
        service = ExchangeAccountService(
            client, redis, Settings(), factory, key_file, venue="BINANCE"
        )
        stale = await service.get_positions(refresh=True)
    assert stale.quality_status == "STALE" and stale.error.code == "AUTH_FAILED"
    assert len(stale.positions) == 3 and "币安" in stale.error.message
    with pytest.raises(ValueError):
        ExchangeAccountService(None, redis, Settings(), factory, key_file, venue="OKX")


async def test_binance_router_requires_token_and_uses_binance_service(factory, tmp_path):
    key_file = str(tmp_path / "settings.key")
    await save_binance(factory, key_file)
    seen: list[httpx.Request] = []
    async with httpx.AsyncClient(transport=make_binance_transport(seen)) as client:
        app = FastAPI()
        app.state.settings = Settings(api_token=SecretStr("test-token"))
        app.state.exchange_account_service = build_service(client, factory, key_file)
        app.state.exchange_account_binance_service = build_binance_service(
            client, factory, key_file
        )
        register_exception_handlers(app)
        app.include_router(router)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as api:
            assert (await api.get("/api/v1/exchange-accounts/binance/positions")).status_code == 401
            read = await api.get("/api/v1/exchange-accounts/binance/positions", headers=TOKEN)
            assert read.status_code == 200 and read.json()["venue"] == "BINANCE"
            assert read.json()["account_mode"] == "ONE_WAY"
            assert read.json()["spot_balances"][0]["asset"] == "BTC"
            refreshed = await api.post(
                "/api/v1/exchange-accounts/binance/positions/refresh", headers=TOKEN
            )
            assert refreshed.status_code == 200 and refreshed.json()["error"] is None
            bitget = await api.get("/api/v1/exchange-accounts/bitget/positions", headers=TOKEN)
            assert bitget.json()["venue"] == "BITGET" and bitget.json()["spot_balances"] == []


async def test_worker_aggregates_both_venues():
    class FakeService:
        def __init__(self, response):
            self.response = response

        async def get_positions(self, refresh=False):
            assert refresh is True
            return self.response

    now = datetime.now(UTC)
    ok_bitget = ExchangePositionsResponse(configured=True, quality_status="UNKNOWN", checked_at=now)
    ok_binance = ExchangePositionsResponse(
        venue="BINANCE", configured=True, quality_status="UNKNOWN", checked_at=now
    )
    idle_binance = ExchangePositionsResponse(
        venue="BINANCE",
        configured=False,
        error=ExchangeAccountError(code="NOT_CONFIGURED", message="未配置"),
        checked_at=now,
    )
    failed_binance = ExchangePositionsResponse(
        venue="BINANCE",
        configured=True,
        error=ExchangeAccountError(code="AUTH_FAILED", message="鉴权失败"),
        checked_at=now,
    )
    assert await collect_account_once(FakeService(ok_binance)) == (
        "success",
        0,
        0,
        "BINANCE_ACCOUNT_UPDATED",
    )
    assert await collect_all_accounts_once(FakeService(ok_bitget), FakeService(ok_binance)) == (
        "success",
        0,
        0,
        "ACCOUNTS_UPDATED",
    )
    assert await collect_all_accounts_once(FakeService(ok_bitget), FakeService(idle_binance)) == (
        "partial",
        0,
        0,
        "BITGET_ACCOUNT_UPDATED",
    )
    both_idle = await collect_all_accounts_once(
        FakeService(idle_binance), FakeService(idle_binance)
    )
    assert both_idle == (
        "idle",
        0,
        0,
        "NOT_CONFIGURED",
    )
    binance_failed = await collect_all_accounts_once(
        FakeService(ok_bitget), FakeService(failed_binance)
    )
    assert binance_failed == (
        "error",
        0,
        1,
        "AUTH_FAILED",
    )
    assert await collect_all_accounts_once(FakeService(ok_bitget)) == (
        "success",
        0,
        0,
        "BITGET_ACCOUNT_UPDATED",
    )
    tasks = registered_tasks(
        session_factory=object(),
        settings=Settings(exchange_account_enabled=True),
        exchange_account_service=object(),
        exchange_account_binance_service=object(),
    )
    account_task = next(
        task for task in tasks if getattr(task.func, "__name__", "") == "exchange_account_collector"
    )
    assert account_task.keywords["exchange_account_binance_service"] is not None
