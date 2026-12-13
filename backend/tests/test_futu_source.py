"""富途 OpenAPI 快照源专项测试：代码映射、记录解析、错误码与按标的降级。

重点不是「能取到价」，而是把三个容易埋雷的契约点钉住：
1. `fetch` 返回的 key 必须等于 `symbol_key(symbol)`，否则 QuoteService 永远取不到记录；
2. 部分标的无权限只能降级该标的，不能整批失败；
3. 401 只允许触发一次 token 刷新，避免失效 Token 把一轮采集拖成多次超时。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx
import pytest

from cross_market.modules.market_data.application.ports import ProviderFailure
from cross_market.modules.market_data.domain.futu import (
    futu_exchange,
    futu_symbol_key,
    parse_futu_snapshot,
)
from cross_market.modules.market_data.infrastructure.futu import FutuRestSource

UPDATE_MS = 1795406397000
SNAPSHOT_URL = "https://webapi.futunn.com/api/v1.0/quote/snapshot"


def snapshot(code: str, **overrides):
    payload = {
        "code": code,
        "name": "TENCENT",
        "sc_name": "腾讯控股",
        "last_price": 337.8,
        "prev_close_price": 344.0,
        "update_time": UPDATE_MS,
        "data_date": "2026-11-23",
        "sec_status": "NORMAL",
        "suspension": False,
    }
    payload.update(overrides)
    return payload


def envelope(*items, ret_code: int = 0, skipped=None):
    body = {"ret_code": ret_code, "ret_msg": "success" if ret_code == 0 else "failed"}
    if ret_code == 0:
        body["data"] = {"snapshot_list": list(items)}
        if skipped:
            body["skipped"] = skipped
    return body


def client_for(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


# --- 代码映射 ---------------------------------------------------------------


@pytest.mark.parametrize(
    "symbol,expected",
    [
        ("CN:600519", "SH.600519"),
        ("CN:688981", "SH.688981"),
        ("CN:510300", "SH.510300"),
        ("CN:000001", "SZ.000001"),
        ("CN:300750", "SZ.300750"),
        ("CN:159915", "SZ.159915"),
        ("CN:830799", "BJ.830799"),
        ("CN:920001", "BJ.920001"),
        ("HK:00700", "HK.00700"),
        ("US:AAPL", "US.AAPL"),
        ("US:BRK.B", "US.BRK.B"),
        ("US:BF-B", "US.BF-B"),
        # 未验证覆盖：港股四位码、小写美股、非标准市场、空代码
        ("HK:700", None),
        ("US:aapl", None),
        ("CN:60051", None),
        ("XX:AAPL", None),
        ("US:", None),
    ],
)
def test_futu_symbol_key(symbol, expected):
    assert futu_symbol_key(symbol) == expected


@pytest.mark.parametrize(
    "code,expected",
    [
        ("SH.600519", "SSE"),
        ("SZ.000001", "SZSE"),
        ("BJ.830799", "BSE"),
        ("HK.00700", "HKEX"),
        # 美股交易所无法从富途代码区分，宁可为 None 也不猜 NASDAQ/NYSE
        ("US.AAPL", None),
    ],
)
def test_futu_exchange(code, expected):
    assert futu_exchange(code) == expected


# --- 记录解析 ---------------------------------------------------------------


def test_futu_parse_snapshot_fields():
    fields = parse_futu_snapshot("HK:00700", json.dumps(snapshot("HK.00700")))
    assert fields["price"] == "337.8"
    assert fields["prev_close"] == "344"
    assert fields["change"] == "-6.2"
    assert fields["change_percent"] == "-1.8023"
    assert fields["name"] == "腾讯控股"
    assert fields["provider_exchange"] == "HKEX"
    assert fields["market_timestamp"] == datetime.fromtimestamp(UPDATE_MS / 1000, tz=UTC)
    assert fields["source_time_raw"] == str(UPDATE_MS)
    assert fields["timestamp_timezone_basis"] == "UTC_EXPLICIT"


def test_futu_parse_without_update_time_reports_unavailable():
    """update_time=0 表示无数据：时区基准记 UNAVAILABLE，不拿接收时刻冒充来源时刻。"""
    fields = parse_futu_snapshot("HK:00700", json.dumps(snapshot("HK.00700", update_time=0)))
    assert fields["market_timestamp"] is None
    assert fields["source_time_raw"] is None
    assert fields["timestamp_timezone_basis"] == "UNAVAILABLE"


def test_futu_parse_falls_back_to_english_name():
    fields = parse_futu_snapshot(
        "US:AAPL", json.dumps(snapshot("US.AAPL", sc_name="", name="APPLE"))
    )
    assert fields["name"] == "APPLE"


def test_futu_parse_rejects_mismatched_code():
    with pytest.raises(ValueError):
        parse_futu_snapshot("HK:00700", json.dumps(snapshot("US.TSLA")))


@pytest.mark.parametrize(
    "overrides",
    [
        {"last_price": 0},
        {"prev_close_price": 0},
        {"last_price": None},
        {"last_price": -1.5},
    ],
)
def test_futu_parse_rejects_unusable_prices(overrides):
    with pytest.raises(ValueError):
        parse_futu_snapshot("HK:00700", json.dumps(snapshot("HK.00700", **overrides)))


@pytest.mark.parametrize("raw", ["not-json", "[]", '"text"'])
def test_futu_parse_rejects_malformed_payload(raw):
    with pytest.raises(ValueError):
        parse_futu_snapshot("HK:00700", raw)


def test_futu_parse_rejects_unmapped_symbol():
    with pytest.raises(ValueError):
        parse_futu_snapshot("HK:700", json.dumps(snapshot("HK.00700")))


# --- 适配器抓取 -------------------------------------------------------------


async def test_futu_fetch_posts_code_list_with_bearer_token():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200, json=envelope(snapshot("HK.00700"), snapshot("US.AAPL", name="APPLE"))
        )

    async with client_for(handler) as client:
        records, received_at = await FutuRestSource(client, "tok-123").fetch(
            ["HK:00700", "US:AAPL"]
        )

    assert seen["method"] == "POST"
    assert seen["url"] == SNAPSHOT_URL
    assert seen["auth"] == "Bearer tok-123"
    assert seen["body"] == {"code_list": ["HK.00700", "US.AAPL"]}
    assert set(records) == {"HK.00700", "US.AAPL"}
    assert received_at.tzinfo is not None


async def test_futu_fetch_deduplicates_and_skips_unmapped():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=envelope(snapshot("HK.00700")))

    async with client_for(handler) as client:
        await FutuRestSource(client, "t").fetch(["HK:00700", "HK:00700", "HK:700"])

    assert seen["body"] == {"code_list": ["HK.00700"]}


async def test_futu_fetch_output_is_consumable_by_parse():
    """fetch 的 key 必须与 symbol_key 一致，否则 QuoteService 按 key 取不到记录。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=envelope(snapshot("HK.00700")))

    async with client_for(handler) as client:
        source = FutuRestSource(client, "t")
        records, _ = await source.fetch(["HK:00700"])

    key = source.symbol_key("HK:00700")
    assert key == "HK.00700"
    assert source.parse("HK:00700", records[key])["price"] == "337.8"


async def test_futu_fetch_drops_codes_not_requested():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=envelope(snapshot("HK.00700"), snapshot("US.TSLA")))

    async with client_for(handler) as client:
        records, _ = await FutuRestSource(client, "t").fetch(["HK:00700"])

    assert set(records) == {"HK.00700"}


async def test_futu_partial_skipped_returns_available_records():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=envelope(
                snapshot("HK.00700"),
                skipped=[{"code": "SH.600519", "reason": "permission_denied"}],
            ),
        )

    async with client_for(handler) as client:
        records, _ = await FutuRestSource(client, "t").fetch(["HK:00700", "CN:600519"])

    assert set(records) == {"HK.00700"}


async def test_futu_all_skipped_raises_no_record():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=envelope(skipped=[{"code": "SH.600519", "reason": "permission_denied"}]),
        )

    async with client_for(handler) as client:
        with pytest.raises(ProviderFailure) as exc:
            await FutuRestSource(client, "t").fetch(["CN:600519"])

    assert exc.value.code == "PROVIDER_NO_RECORD"


@pytest.mark.parametrize(
    "ret_code,expected",
    [
        (-3, "PROVIDER_REQUEST_INVALID"),
        (-5, "PROVIDER_INTERNAL_ERROR"),
        (-7, "PROVIDER_SYMBOL_INVALID"),
        (-8, "PROVIDER_UNSUPPORTED"),
        (-9, "PROVIDER_PERMISSION_DENIED"),
        (-11, "PROVIDER_RATE_LIMIT"),
        (-13, "PROVIDER_QUOTA_UNAVAILABLE"),
        (-99, "PROVIDER_BUSINESS_ERROR"),
    ],
)
async def test_futu_business_error_codes(ret_code, expected):
    """业务失败仍是 HTTP 200，必须读 ret_code；-9 与 -11 不能混为一谈。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=envelope(ret_code=ret_code))

    async with client_for(handler) as client:
        with pytest.raises(ProviderFailure) as exc:
            await FutuRestSource(client, "t").fetch(["HK:00700"])

    assert exc.value.code == expected


async def test_futu_http_error_and_rate_limit():
    for status, expected in [(500, "PROVIDER_HTTP_ERROR"), (429, "PROVIDER_RATE_LIMIT")]:

        def handler(request: httpx.Request, status=status) -> httpx.Response:
            return httpx.Response(status)

        async with client_for(handler) as client:
            with pytest.raises(ProviderFailure) as exc:
                await FutuRestSource(client, "t").fetch(["HK:00700"])
        assert exc.value.code == expected


async def test_futu_malformed_body_rejected():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"<html>gateway</html>")

    async with client_for(handler) as client:
        with pytest.raises(ProviderFailure) as exc:
            await FutuRestSource(client, "t").fetch(["HK:00700"])

    assert exc.value.code == "PROVIDER_BODY_INVALID"


async def test_futu_unauthorized_without_refresh_fails():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403)

    async with client_for(handler) as client:
        with pytest.raises(ProviderFailure) as exc:
            await FutuRestSource(client, "t").fetch(["HK:00700"])

    assert exc.value.code == "PROVIDER_AUTH_FAILED"


async def test_futu_refreshes_token_once_and_retries():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(401)
        assert request.headers["authorization"] == "Bearer new-token"
        return httpx.Response(200, json=envelope(snapshot("HK.00700")))

    issued = ["new-token"]

    async def refresh() -> str:
        # 只发一个：若适配器重试超过一次，这里会 IndexError 让测试失败。
        return issued.pop(0)

    async with client_for(handler) as client:
        source = FutuRestSource(client, "old-token", refresh=refresh)
        records, _ = await source.fetch(["HK:00700"])

    assert set(records) == {"HK.00700"}
    assert calls["n"] == 2


async def test_futu_refresh_attempted_only_once_when_still_unauthorized():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    refreshed: list[int] = []

    async def refresh() -> str:
        refreshed.append(1)
        return "still-bad"

    async with client_for(handler) as client:
        source = FutuRestSource(client, "bad", refresh=refresh)
        with pytest.raises(ProviderFailure) as exc:
            await source.fetch(["HK:00700"])

    assert exc.value.code == "PROVIDER_AUTH_FAILED"
    assert len(refreshed) == 1


async def test_futu_missing_token_fails_before_request():
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("缺 Token 时不应发出请求")

    async with client_for(handler) as client:
        with pytest.raises(ProviderFailure) as exc:
            await FutuRestSource(client, "   ").fetch(["HK:00700"])

    assert exc.value.code == "PROVIDER_AUTH_FAILED"


async def test_futu_lazy_token_from_refresh_when_initially_empty():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer lazy"
        return httpx.Response(200, json=envelope(snapshot("HK.00700")))

    async def refresh() -> str:
        return "lazy"

    async with client_for(handler) as client:
        source = FutuRestSource(client, "", refresh=refresh)
        records, _ = await source.fetch(["HK:00700"])

    assert set(records) == {"HK.00700"}


@pytest.mark.parametrize("count", [0, 51])
async def test_futu_fetch_rejects_batch_size_out_of_range(count):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("越界批次不应发出请求")

    async with client_for(handler) as client:
        with pytest.raises(ValueError):
            await FutuRestSource(client, "t").fetch([f"HK:0070{i % 10}" for i in range(count)])


async def test_futu_unmapped_symbols_skip_request():
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("全部未映射时不应发出请求")

    async with client_for(handler) as client:
        records, received_at = await FutuRestSource(client, "t").fetch(["HK:700"])

    assert records == {}
    assert received_at.tzinfo is not None
