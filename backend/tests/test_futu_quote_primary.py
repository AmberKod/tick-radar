"""富途快照作为行情主源：首选、降级、熔断与健康视图。

重点钉住四件事：
1. 配了 Token 后富途是**首选**，命中时不再请求腾讯/Finnhub，`fallback_used=False`；
2. 富途失败按标的降级到原链路，`fallback_used=True` 并带降级文案，熔断器记失败；
3. 富途不可用（Token 文件不存在）时链路与接入前完全一致；
4. 缓存里已有更新的 Finnhub WS 逐笔时，不被更旧的富途快照倒退现价。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import fakeredis.aioredis
import httpx

from cross_market.modules.market_data.application.schemas import QuoteDTO
from cross_market.modules.market_data.application.service import QuoteService, _merge_with_ws_tick
from cross_market.modules.market_data.infrastructure.circuit_breaker import SourceCircuitBreaker
from cross_market.shared.config import Settings

FUTU_URL = "webapi.futunn.com/api/v1.0/quote/snapshot"
TENCENT_HOST = "qt.gtimg.cn"
FINNHUB_HOST = "finnhub.io"

UPDATE_MS = 1797261110286


def futu_item(
    code: str, price: float, prev: float, *, update_ms: int = UPDATE_MS, name: str = "测试"
):
    return {
        "code": code,
        "name": name,
        "sc_name": name,
        "last_price": price,
        "prev_close_price": prev,
        "update_time": update_ms,
    }


def futu_envelope(*items, ret_code: int = 0, skipped=None):
    body = {"ret_code": ret_code, "ret_msg": "success" if ret_code == 0 else "failed"}
    if ret_code == 0:
        body["data"] = {"snapshot_list": list(items)}
        if skipped:
            body["skipped"] = skipped
    return body


def tencent_record(key="sh600519", ticker="600519", price="12.345"):
    parts = [""] * 31
    parts[0:5] = ["1", "测试证券", ticker, price, "10.001"]
    parts[30] = "20261120150000"
    return f'v_{key}="{"~".join(parts)}";'


def service(client, *, circuit_breaker=None, **settings):
    return QuoteService(
        client,
        fakeredis.aioredis.FakeRedis(),
        Settings(**settings),
        circuit_breaker=circuit_breaker,
    )


async def test_futu_is_primary_for_all_markets():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if FUTU_URL in str(request.url):
            body = json.loads(request.content)
            items = {
                "SH.600519": futu_item("SH.600519", 1539.8, 1542.0, name="贵州茅台"),
                "HK.00700": futu_item("HK.00700", 351.2, 347.2, name="腾讯控股"),
                "US.AAPL": futu_item("US.AAPL", 338.26, 338.65, name="苹果"),
            }
            return httpx.Response(
                200, json=futu_envelope(*(items[code] for code in body["code_list"]))
            )
        raise AssertionError(f"不应请求其它源：{request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        quotes = (
            await service(client, futu_access_token="test-token").get_quotes(
                ["CN:600519", "HK:00700", "US:AAPL"]
            )
        ).quotes
    assert [quote.source for quote in quotes] == ["futu_openapi"] * 3
    assert all(quote.fallback_used is False for quote in quotes)
    assert quotes[0].price == "1539.8" and quotes[0].prev_close == "1542"
    assert quotes[2].name == "苹果" and quotes[2].change_percent == "-0.1152"
    # 一次批量请求覆盖三市场，不触发腾讯/Finnhub。
    assert len(seen) == 1 and FUTU_URL in seen[0]
    assert all(any("富途 OpenAPI" in warning for warning in quote.warnings) for quote in quotes)


async def test_futu_failure_falls_back_to_tencent_and_marks_fallback():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if FUTU_URL in str(request.url):
            return httpx.Response(200, json=futu_envelope(ret_code=-9))
        if TENCENT_HOST in str(request.url):
            return httpx.Response(200, content=tencent_record().encode("gb18030"))
        raise AssertionError(f"不应请求：{request.url}")

    breaker = SourceCircuitBreaker(failure_threshold=3, cooldown_seconds=60.0)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        quote = (
            await service(
                client, futu_access_token="test-token", circuit_breaker=breaker
            ).get_quotes(["CN:600519"])
        ).quotes[0]
    assert quote.source == "tencent_public"
    assert quote.fallback_used is True
    assert quote.price == "12.345"
    assert any("已降级到腾讯公开源" in warning for warning in quote.warnings)
    assert any(FUTU_URL in url for url in seen) and any(TENCENT_HOST in url for url in seen)
    state = breaker.snapshot()["futu_openapi"]
    assert state["consecutive_failures"] == 1
    assert state["last_error_code"] == "PROVIDER_PERMISSION_DENIED"


async def test_futu_failure_falls_back_to_finnhub_for_us():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if FUTU_URL in url:
            return httpx.Response(200, json=futu_envelope(ret_code=-11))
        if FINNHUB_HOST in url:
            return httpx.Response(
                200,
                json={
                    "c": 338.5,
                    "d": -0.15,
                    "dp": -0.0443,
                    "h": 340.0,
                    "l": 337.0,
                    "o": 339.0,
                    "pc": 338.65,
                    "t": 1797261110,
                },
            )
        raise AssertionError(f"不应请求：{request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        quote = (
            await service(
                client, futu_access_token="test-token", finnhub_api_key="fh-key"
            ).get_quotes(["US:AAPL"])
        ).quotes[0]
    assert quote.source == "finnhub_rest"
    assert quote.fallback_used is True
    assert quote.price == "338.5"


async def test_futu_circuit_open_skips_request_and_degrades():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if FUTU_URL in str(request.url):
            return httpx.Response(200, json=futu_envelope(ret_code=-9))
        return httpx.Response(200, content=tencent_record().encode("gb18030"))

    breaker = SourceCircuitBreaker(failure_threshold=1, cooldown_seconds=60.0)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        configured = service(client, futu_access_token="test-token", circuit_breaker=breaker)
        await configured.get_quotes(["CN:600519"])
        seen.clear()
        configured._attempts.clear()
        second = (await configured.get_quotes(["CN:600519"])).quotes[0]
    # 第二轮熔断已开：不再请求富途，直接降级。
    assert not any(FUTU_URL in url for url in seen)
    assert second.source == "tencent_public" and second.fallback_used is True


async def test_missing_token_file_disables_futu_and_keeps_legacy_chain(tmp_path):
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, content=tencent_record().encode("gb18030"))

    settings = Settings(futu_token_file=str(tmp_path / "missing.json"))
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        configured = service(client, futu_token_file=settings.futu_token_file)
        assert configured.futu_source is None
        quote = (await configured.get_quotes(["CN:600519"])).quotes[0]
    assert quote.source == "tencent_public" and quote.fallback_used is False
    assert all(FUTU_URL not in url for url in seen)


async def test_sources_health_lists_futu_as_enabled_primary():
    async with httpx.AsyncClient() as client:
        configured = service(client, futu_access_token="test-token")
        disabled = service(client)
    item = {row.name: row for row in configured.sources_health().sources}["futu_openapi"]
    assert item.enabled is True
    assert item.markets == ["CN", "HK", "US"]
    assert "首选主源" in item.note
    off = {row.name: row for row in disabled.sources_health().sources}["futu_openapi"]
    assert off.enabled is False and off.circuit_status == "n/a"


async def test_health_view_never_leaks_futu_token():
    async with httpx.AsyncClient() as client:
        configured = service(client, futu_access_token="futu-super-secret-token")
        dumped = configured.sources_health().model_dump_json()
    assert "futu-super-secret-token" not in dumped


def test_fresher_ws_tick_is_not_overwritten_by_older_futu_snapshot():
    newer = datetime(2026, 12, 14, 15, 20, 0, tzinfo=UTC)
    older = datetime(2026, 12, 14, 15, 19, 0, tzinfo=UTC)
    old = QuoteDTO(
        symbol="US:AAPL",
        market="US",
        currency="USD",
        source="finnhub_ws",
        provider_symbol="AAPL",
        price="400.5",
        prev_close="338.65",
        market_timestamp=newer,
        received_at=newer,
    )
    fields = {
        "price": "338.26",
        "prev_close": "338.65",
        "market_timestamp": older,
        "timestamp_timezone_basis": "UTC_EXPLICIT",
    }
    merged, source = _merge_with_ws_tick("US:AAPL", fields, "futu_openapi", old)
    assert source == "finnhub_ws"
    assert merged["price"] == "400.5"
    # 富途更新的快照仍应胜出。
    fresh = {**fields, "market_timestamp": datetime(2026, 12, 14, 15, 21, 0, tzinfo=UTC)}
    merged2, source2 = _merge_with_ws_tick("US:AAPL", fresh, "futu_openapi", old)
    assert source2 == "futu_openapi" and merged2["price"] == "338.26"
