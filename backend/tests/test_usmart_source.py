"""uSMART SG 行情源专项测试：代码映射、记录解析、签名请求与错误码。

重点钉住四个契约点：
1. 沪市（sh）与北交所不映射——实测沪市停更，不能拿它兜底；
2. `fetch` 返回的 key 必须等于 `symbol_key(symbol)`，否则 QuoteService 永远取不到记录；
3. 请求必须带登录态与 X-Sign 签名头，业务失败按稳定错误码抛出、不透传上游原文；
4. 令牌过期/缺失时返回 (None, 原因)，由调用方跳过该源而不是逐标的失败。
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path

import fakeredis.aioredis
import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from cross_market.modules.market_data.application.ports import ProviderFailure
from cross_market.modules.market_data.application.service import QuoteService
from cross_market.modules.market_data.domain.usmart import (
    parse_usmart_snapshot,
    usmart_exchange,
    usmart_symbol_key,
)
from cross_market.modules.market_data.infrastructure.usmart import (
    UsmartRestSource,
    UsmartSession,
    load_usmart_session,
)
from cross_market.shared.config import Settings

USMART_URL = "https://open-hz.usmartsg.com:8443/quotes-openservice/api/v1/realtime"
FUTU_URL = "webapi.futunn.com/api/v1.0/quote/snapshot"
TENCENT_HOST = "qt.gtimg.cn"
LATEST_TIME = 20261217160910000


def snapshot(market: str, symbol: str, **overrides):
    payload = {
        "market": market,
        "symbol": symbol,
        "latestPrice": 342,
        "preClose": 342.4,
        "latestTime": LATEST_TIME,
    }
    payload.update(overrides)
    return payload


def envelope(*items, code: int = 0):
    return {
        "code": code,
        "msg": "success" if code == 0 else "failed",
        "data": {"list": list(items)},
    }


def rsa_key_pair():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return private, pem


def write_session(tmp_path: Path, *, expiration_ms: int | None = None):
    private, pem = rsa_key_pair()
    key_file = tmp_path / "usmart_private.pem"
    key_file.write_bytes(pem)
    token_file = tmp_path / "usmart_token.json"
    record = {
        "env": "prod",
        "channel": "1000386688",
        "token": "test-jwt",
        "expiration": expiration_ms or int(time.time() * 1000) + 86400_000,
    }
    token_file.write_text(json.dumps(record), encoding="utf-8")
    return token_file, key_file, UsmartSession(
        token="test-jwt", channel="1000386688", env="prod", private_key=private
    )


# --- 代码映射 ---------------------------------------------------------------


@pytest.mark.parametrize(
    "symbol,expected",
    [
        ("CN:000001", "sz000001"),
        ("CN:300750", "sz300750"),
        ("CN:159915", "sz159915"),
        ("HK:00700", "hk00700"),
        ("US:AAPL", "usAAPL"),
        # 沪市实测停更暂不接入；北交所、带点划线美股、四位港股码、小写美股均不映射
        ("CN:600519", None),
        ("CN:688981", None),
        ("CN:510300", None),
        ("CN:830799", None),
        ("US:BRK.B", None),
        ("HK:700", None),
        ("US:aapl", None),
        ("XX:AAPL", None),
        ("US:", None),
    ],
)
def test_usmart_symbol_key(symbol, expected):
    assert usmart_symbol_key(symbol) == expected


@pytest.mark.parametrize(
    "code,expected",
    [("sz000001", "SZSE"), ("hk00700", "HKEX"), ("usAAPL", None)],
)
def test_usmart_exchange(code, expected):
    assert usmart_exchange(code) == expected


# --- 记录解析 ---------------------------------------------------------------


def test_usmart_parse_snapshot_fields():
    fields = parse_usmart_snapshot("HK:00700", json.dumps(snapshot("hk", "00700")))
    assert fields["price"] == "342"
    assert fields["prev_close"] == "342.4"
    assert fields["change"] == "-0.4"
    assert fields["change_percent"] == "-0.1168"
    assert fields["name"] is None
    assert fields["provider_exchange"] == "HKEX"
    assert fields["market_timestamp"] == datetime(2026, 12, 17, 8, 9, 10, tzinfo=UTC)
    assert fields["source_time_raw"] == str(LATEST_TIME)
    assert fields["timestamp_timezone_basis"] == "MARKET_INFERRED"


def test_usmart_parse_without_latest_time_reports_unavailable():
    fields = parse_usmart_snapshot(
        "US:AAPL", json.dumps(snapshot("us", "AAPL", latestTime=0))
    )
    assert fields["market_timestamp"] is None
    assert fields["source_time_raw"] is None
    assert fields["timestamp_timezone_basis"] == "UNAVAILABLE"


@pytest.mark.parametrize(
    "symbol,payload,message",
    [
        ("CN:600519", snapshot("sh", "600519"), "未覆盖"),
        ("HK:00700", snapshot("hk", "00700", latestPrice=0), "价格必须为正数"),
        ("HK:00700", snapshot("us", "00700"), "代码不匹配"),
        ("HK:00700", "not-json", "不可解析"),
    ],
)
def test_usmart_parse_rejects_invalid_records(symbol, payload, message):
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    with pytest.raises(ValueError, match=message):
        parse_usmart_snapshot(symbol, raw)


# --- 会话加载 ---------------------------------------------------------------


def test_load_session_reports_missing_and_expired(tmp_path):
    session, reason = load_usmart_session(None, None)
    assert session is None and "未配置" in reason

    token_file, key_file, _ = write_session(tmp_path, expiration_ms=int(time.time() * 1000) - 1000)
    session, reason = load_usmart_session(token_file, key_file)
    assert session is None and "已过期" in reason

    token_file, key_file, _ = write_session(tmp_path)
    session, reason = load_usmart_session(token_file, tmp_path / "missing.pem")
    assert session is None and "私钥" in reason


def test_load_session_reads_token_and_private_key(tmp_path):
    token_file, key_file, _ = write_session(tmp_path)
    session, reason = load_usmart_session(token_file, key_file)
    assert session is not None and reason == ""
    assert session.token == "test-jwt" and session.channel == "1000386688"
    assert session.env == "prod"
    assert session.expires_at is not None
    assert "令牌有效期至" in session.expiry_note()
    assert "test-jwt" not in session.expiry_note()


def test_session_expiry_note_warns_when_expiring_soon(tmp_path):
    now = 1_800_000_000.0
    token_file, key_file, _ = write_session(tmp_path)
    session, _ = load_usmart_session(token_file, key_file)
    soon = UsmartSession(
        token=session.token,
        channel=session.channel,
        env=session.env,
        private_key=session.private_key,
        expires_at=now + 3 * 86400,
    )
    note = soon.expiry_note(now=now)
    assert "剩余 3 天" in note and "probe_usmart.py --login" in note
    far = UsmartSession(
        token=session.token,
        channel=session.channel,
        env=session.env,
        private_key=session.private_key,
        expires_at=now + 20 * 86400,
    )
    assert "剩余 20 天" in far.expiry_note(now=now)
    assert "probe_usmart.py --login" not in far.expiry_note(now=now)
    assert soon.expiry_note(now=now + 5 * 86400).startswith("令牌已于")


# --- 抓取与错误码 -----------------------------------------------------------


async def test_usmart_fetch_signs_request_and_maps_records(tmp_path):
    _, _, session = write_session(tmp_path)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = json.loads(request.content)
        items = [
            snapshot("hk", "00700"),
            snapshot("sz", "000001", latestPrice=11.78, preClose=11.85),
        ]
        selected = [i for i in items if i["market"] + i["symbol"] in body["secuIds"]]
        return httpx.Response(200, json=envelope(*selected))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = UsmartRestSource(client, session)
        records, received_at = await source.fetch(["HK:00700", "CN:000001", "CN:600519"])
    assert set(records) == {"hk00700", "sz000001"}
    assert received_at.tzinfo is not None
    request = seen[0]
    assert str(request.url) == USMART_URL
    assert request.headers["Authorization"] == "test-jwt"
    assert request.headers["X-Channel"] == "1000386688"
    assert len(request.headers["X-Request-Id"]) == 19
    assert request.headers["X-Sign"]
    # 沪市标的不会发给 uSMART
    assert json.loads(request.content)["secuIds"] == ["hk00700", "sz000001"]


@pytest.mark.parametrize(
    "response,code",
    [
        (httpx.Response(401), "PROVIDER_AUTH_FAILED"),
        (httpx.Response(429), "PROVIDER_RATE_LIMIT"),
        (httpx.Response(500), "PROVIDER_HTTP_ERROR"),
        (httpx.Response(200, json=envelope(code=806109)), "PROVIDER_PERMISSION_DENIED"),
        (httpx.Response(200, json=envelope(code=999999)), "PROVIDER_BUSINESS_ERROR"),
        (httpx.Response(200, json={"code": 0, "data": {}}), "PROVIDER_BODY_INVALID"),
        (httpx.Response(200, json=envelope()), "PROVIDER_NO_RECORD"),
    ],
)
async def test_usmart_fetch_maps_failures_to_stable_codes(tmp_path, response, code):
    _, _, session = write_session(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return response

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ProviderFailure) as excinfo:
            await UsmartRestSource(client, session).fetch(["HK:00700"])
    assert excinfo.value.code == code


async def test_usmart_fetch_returns_empty_when_no_supported_symbols(tmp_path):
    _, _, session = write_session(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("不应发出请求")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        records, received_at = await UsmartRestSource(client, session).fetch(["CN:600519"])
    assert records == {} and received_at.tzinfo is not None


# --- 服务链路 ---------------------------------------------------------------


def service(client, **settings):
    return QuoteService(client, fakeredis.aioredis.FakeRedis(), Settings(**settings))


async def test_usmart_is_primary_when_futu_not_configured(tmp_path):
    token_file, key_file, _ = write_session(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if "open-hz.usmartsg.com" in str(request.url):
            return httpx.Response(200, json=envelope(snapshot("hk", "00700")))
        raise AssertionError(f"不应请求其它源：{request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        quote = (
            await service(
                client,
                usmart_token_file=str(token_file),
                usmart_private_key_file=str(key_file),
            ).get_quotes(["HK:00700"])
        ).quotes[0]
    assert quote.source == "usmart_openapi"
    assert quote.fallback_used is False
    assert quote.price == "342"
    assert any("uSMART SG OpenAPI" in warning for warning in quote.warnings)


async def test_usmart_falls_back_from_futu(tmp_path):
    token_file, key_file, _ = write_session(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if FUTU_URL in url:
            return httpx.Response(200, json={"ret_code": -11, "ret_msg": "rate_limited"})
        if "open-hz.usmartsg.com" in url:
            item = snapshot("us", "AAPL", latestPrice=326.57, preClose=327.68)
            return httpx.Response(200, json=envelope(item))
        raise AssertionError(f"不应请求其它源：{url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        svc = service(
            client,
            futu_access_token="futu-token",
            usmart_token_file=str(token_file),
            usmart_private_key_file=str(key_file),
        )
        quote = (await svc.get_quotes(["US:AAPL"])).quotes[0]
    assert quote.source == "usmart_openapi"
    assert quote.fallback_used is True
    assert any("已降级到 uSMART SG 行情源" in warning for warning in quote.warnings)


async def test_usmart_skips_shanghai_and_falls_through_to_tencent(tmp_path):
    token_file, key_file, _ = write_session(tmp_path)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if TENCENT_HOST in str(request.url):
            parts = [""] * 31
            parts[0:5] = ["1", "贵州茅台", "600519", "1512", "1514.02"]
            parts[30] = "20261217150000"
            return httpx.Response(200, content=f'v_sh600519="{"~".join(parts)}";'.encode("gb18030"))
        raise AssertionError(f"不应请求：{request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        quote = (
            await service(
                client,
                usmart_token_file=str(token_file),
                usmart_private_key_file=str(key_file),
            ).get_quotes(["CN:600519"])
        ).quotes[0]
    assert quote.source == "tencent_public"
    assert all("open-hz.usmartsg.com" not in url for url in seen)
