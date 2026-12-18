"""加密平台股票类标的独立报价域的拦截式专项测试。

所有上游响应原文来自 2026-11-25 一手接口实测（验证区证据
`market-probe/artifacts/exchange-stock-instruments-webfetch-20261125.json`），
本机 httpx 采集链路未验收；本文件用 MockTransport 拦截，不触网、不伪造数据。
"""

from datetime import UTC, datetime, timedelta

import fakeredis.aioredis
import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr

from cross_market.modules.exchange_quotes.application.schemas import (
    ExchangeQuoteDTO,
    ExchangeQuotesResponse,
)
from cross_market.modules.exchange_quotes.application.service import ExchangeQuoteService
from cross_market.modules.exchange_quotes.domain.quotes import (
    CX_SYMBOL,
    ELIGIBILITY_MARKERS,
    ExchangeRecordError,
    field_availability,
    is_location_restricted,
    parse_binance_ticker_price,
    parse_bitget_ticker,
    parse_cx_symbol,
)
from cross_market.modules.exchange_quotes.infrastructure.cache import ExchangeQuoteCache
from cross_market.modules.exchange_quotes.infrastructure.sources import (
    BINANCE_HOST,
    BITGET_HOST,
    BinanceTickerPriceSource,
    BitgetTickerSource,
    ExchangeSourceFailure,
)
from cross_market.modules.exchange_quotes.interfaces.router import router
from cross_market.shared.config import Settings
from cross_market.shared.exceptions import register_exception_handlers

BINANCE_SYMBOL = "CX:BINANCE:PERP:TSLAUSDT"
BITGET_SYMBOL = "CX:BITGET:PERP:TSLAUSDT"
SPOT_SYMBOL = "CX:BINANCE:SPOT:NVDABUSDT"

# 一手响应：币安 fapi/v1/ticker/price?symbol=TSLAUSDT（2026-11-25 11:30:34 UTC）
BINANCE_PRICE_RAW = {"price": "374.64000", "symbol": "TSLAUSDT", "time": 1795606234498}
# 一手响应：币安 24hr / fundingRate 的 Eligibility 地域限制拒绝
BINANCE_RESTRICTED = {
    "code": 0,
    "msg": (
        "Service unavailable from a restricted location according to 'b. Eligibility' "
        "in https://www.binance.com/en/terms. Please contact customer service if you "
        "believe you received this message in error."
    ),
}
# 一手响应：Bitget v2/mix/market/ticker（2026-11-25 11:42:55 UTC，verbatim 顶层结构）
BITGET_TICKER_RAW = {
    "code": "00000",
    "msg": "success",
    "requestTime": 1795608175339,
    "data": [
        {
            "symbol": "TSLAUSDT",
            "lastPr": "374.7",
            "askPr": "374.69",
            "bidPr": "374.65",
            "bidSz": "0.83",
            "askSz": "48.4",
            "high24h": "390.51",
            "low24h": "373.12",
            "ts": "1795608175340",
            "change24h": "-0.02389",
            "baseVolume": "57052.71",
            "quoteVolume": "21773075.8108",
            "usdtVolume": "21773075.8108",
            "openUtc": "384.81",
            "changeUtc24h": "-0.02627",
            "indexPrice": "374.4186183526252481",
            "fundingRate": "0.000082",
            "holdingAmount": "17224.3399999999979",
            "deliveryStartTime": None,
            "deliveryTime": None,
            "deliveryStatus": "",
            "open24h": "383.87",
            "markPrice": "374.7",
        }
    ],
}


def make_handler(*, binance=None, bitget=None, seen=None, status=200):
    """按场所分发的一手响应 MockTransport；记录实际请求 URL 用于端点与限流断言。"""

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if seen is not None:
            seen.append(url)
        if BINANCE_HOST in url:
            payload = BINANCE_PRICE_RAW if binance is None else binance
            return httpx.Response(status, json=payload)
        if BITGET_HOST in url:
            payload = BITGET_TICKER_RAW if bitget is None else bitget
            return httpx.Response(status, json=payload)
        return httpx.Response(404)

    return handler


def build_service(client, redis, **overrides):
    settings = Settings(**overrides)
    return ExchangeQuoteService(client, redis, settings)


def build_app(service, token="test-token"):
    app = FastAPI()
    app.state.exchange_quote_service = service
    app.state.settings = Settings(api_token=SecretStr(token))
    app.include_router(router)
    register_exception_handlers(app)
    return app


# ---------------------------------------------------------------- 纯领域解析


def test_cx_symbol_identity_rules():
    assert CX_SYMBOL.fullmatch(BINANCE_SYMBOL)
    assert parse_cx_symbol(BITGET_SYMBOL) == ("BITGET", "PERP", "TSLAUSDT")
    assert parse_cx_symbol("CX:BITGET:PERP:龙虾USDT") == ("BITGET", "PERP", "龙虾USDT")
    assert parse_cx_symbol(SPOT_SYMBOL) == ("BINANCE", "SPOT", "NVDABUSDT")
    for bad in ("CN:600519", "US:TSLA", "CX:OKX:PERP:TSLAUSDT", "CX:BINANCE:FUT:TSLAUSDT", ""):
        with pytest.raises(ValueError):
            parse_cx_symbol(bad)


def test_field_availability_matrix_matches_first_hand_evidence():
    binance = field_availability("BINANCE", "PERP")
    bitget = field_availability("BITGET", "PERP")
    spot = field_availability("BINANCE", "SPOT")
    assert binance["price"] == "AVAILABLE"
    assert binance["funding_rate_raw"] == "LOCATION_RESTRICTED"
    assert binance["change_24h_raw"] == "LOCATION_RESTRICTED"
    assert set(bitget.values()) == {"AVAILABLE"}
    # 代币化现货挂牌端点未实测，全部 NOT_PROVIDED，禁止猜测端点。
    assert set(spot.values()) == {"NOT_PROVIDED_BY_SOURCE"}
    assert all(
        marker.lower() in BINANCE_RESTRICTED["msg"].lower() for marker in ELIGIBILITY_MARKERS
    )


def test_location_restriction_detection():
    assert is_location_restricted(BINANCE_RESTRICTED)
    assert not is_location_restricted(BINANCE_PRICE_RAW)
    assert not is_location_restricted({"msg": "success"})


def test_binance_parse_from_first_hand_response():
    fields = parse_binance_ticker_price("TSLAUSDT", BINANCE_PRICE_RAW)
    assert fields["price"] == "374.64000"
    assert fields["source_time_raw"] == "1795606234498"
    assert fields["source_time_field"] == "time"
    # 地域限制字段一律 None，不补零、不跨场所拼接。
    assert fields["change_24h_raw"] is None and fields["funding_rate_raw"] is None
    assert fields["index_price"] is None and fields["mark_price"] is None


@pytest.mark.parametrize(
    "payload,expected",
    [
        (BINANCE_RESTRICTED, "LOCATION_RESTRICTED"),
        ({"price": "374.64", "symbol": "BTCUSDT", "time": 1795606234498}, "INVALID"),
        ({"price": "0", "symbol": "TSLAUSDT", "time": 1795606234498}, "INVALID"),
        ({"price": "NaN", "symbol": "TSLAUSDT", "time": 1795606234498}, "INVALID"),
        ({"price": "374.64", "symbol": "TSLAUSDT", "time": 1795606234}, "INVALID"),
    ],
)
def test_binance_parse_rejects_invalid_records(payload, expected):
    with pytest.raises(ExchangeRecordError) as exc:
        parse_binance_ticker_price("TSLAUSDT", payload)
    if expected == "LOCATION_RESTRICTED":
        assert exc.value.code == "LOCATION_RESTRICTED"
    else:
        assert exc.value.code == "INVALID_PROVIDER_RECORD"


def test_bitget_parse_from_first_hand_response():
    fields = parse_bitget_ticker("TSLAUSDT", BITGET_TICKER_RAW)
    assert fields["price"] == "374.7"
    assert fields["source_time_raw"] == "1795608175340"
    assert fields["source_time_field"] == "ts"
    assert fields["funding_rate_raw"] == "0.000082"
    assert fields["change_24h_raw"] == "-0.02389"  # 允许负值，保留原文
    assert fields["index_price"] == "374.4186183526252481"
    assert fields["mark_price"] == "374.7"
    assert fields["high_24h"] == "390.51" and fields["low_24h"] == "373.12"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.update(code="00001"),
        lambda p: p.update(msg="error"),
        lambda p: p.update(data=[]),
        lambda p: p["data"].append(dict(p["data"][0])),
        lambda p: p["data"][0].update(symbol="BTCUSDT"),
        lambda p: p["data"][0].update(lastPr="0"),
        lambda p: p["data"][0].update(ts="2026-11-25"),
    ],
)
def test_bitget_parse_rejects_invalid_records(mutate):
    import copy

    payload = copy.deepcopy(BITGET_TICKER_RAW)
    mutate(payload)
    with pytest.raises(ExchangeRecordError):
        parse_bitget_ticker("TSLAUSDT", payload)


def test_bitget_missing_fields_stay_none():
    import copy

    payload = copy.deepcopy(BITGET_TICKER_RAW)
    del payload["data"][0]["fundingRate"]
    payload["data"][0]["change24h"] = ""
    fields = parse_bitget_ticker("TSLAUSDT", payload)
    assert fields["funding_rate_raw"] is None and fields["change_24h_raw"] is None
    assert fields["price"] == "374.7"


# ---------------------------------------------------------------- 适配器链路


async def test_sources_use_only_verified_endpoints():
    seen: list[str] = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler(seen=seen))) as client:
        binance_fields, _ = await BinanceTickerPriceSource(client).fetch("PERP", "TSLAUSDT")
        bitget_fields, _ = await BitgetTickerSource(client).fetch("PERP", "TSLAUSDT")
        with pytest.raises(ExchangeSourceFailure) as exc:
            await BinanceTickerPriceSource(client).fetch("SPOT", "NVDABUSDT")
    assert binance_fields["price"] == "374.64000"
    assert bitget_fields["price"] == "374.7"
    assert exc.value.code == "ENDPOINT_UNVERIFIED"
    assert len(seen) == 2, "SPOT 端点未实测，不得发出任何请求"
    assert "/fapi/v1/ticker/price" in seen[0] and "symbol=TSLAUSDT" in seen[0]
    assert "/api/v2/mix/market/ticker" in seen[1]
    assert "productType=USDT-FUTURES" in seen[1]


async def test_source_maps_http_and_transport_failures():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(429))
    ) as client:
        with pytest.raises(ExchangeSourceFailure) as exc:
            await BinanceTickerPriceSource(client).fetch("PERP", "TSLAUSDT")
    assert exc.value.code == "PROVIDER_RATE_LIMIT"

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b"not-json"))
    ) as client:
        with pytest.raises(ExchangeSourceFailure) as exc:
            await BitgetTickerSource(client).fetch("PERP", "TSLAUSDT")
    assert exc.value.code == "INVALID_PROVIDER_RECORD"


# ---------------------------------------------------------------- 报价服务


async def test_service_success_for_both_venues():
    redis = fakeredis.aioredis.FakeRedis()
    async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler())) as client:
        response = await build_service(client, redis).get_quotes([BINANCE_SYMBOL, BITGET_SYMBOL])
    assert isinstance(response, ExchangeQuotesResponse)
    assert response.observation_only is True and len(response.quotes) == 2
    b, g = response.quotes
    assert b.symbol == BINANCE_SYMBOL and b.venue == "BINANCE"
    assert b.asset_class == "EXCHANGE_DERIVATIVE"
    assert b.source == "binance_usdm_public" and b.price == "374.64000"
    assert b.market_status == "ALWAYS_OPEN" and b.delay_status == "UNKNOWN"
    assert b.observation_only is True and b.quality_status == "UNKNOWN"
    assert b.location_restricted is True
    assert b.field_availability["funding_rate_raw"] == "LOCATION_RESTRICTED"
    assert b.change_24h_raw is None and b.funding_rate_raw is None
    assert b.timestamp_semantics == "VENDOR_RAW_UNVERIFIED"
    assert b.source_time_raw == "1795606234498"
    assert "非真实股票" in b.disclosure and "USDT" in b.disclosure
    assert g.symbol == BITGET_SYMBOL and g.location_restricted is False
    assert g.price == "374.7" and g.funding_rate_raw == "0.000082"
    assert g.change_24h_raw == "-0.02389" and g.index_price is not None


async def test_service_binance_location_restriction_never_fills_zero():
    redis = fakeredis.aioredis.FakeRedis()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(make_handler(binance=BINANCE_RESTRICTED))
    ) as client:
        quote = (await build_service(client, redis).get_quotes([BINANCE_SYMBOL])).quotes[0]
    assert quote.price is None and quote.error is not None
    assert quote.error.code == "LOCATION_RESTRICTED"
    assert quote.quality_status == "UNAVAILABLE"
    assert quote.location_restricted is True
    assert quote.change_24h_raw is None and quote.funding_rate_raw is None
    assert quote.received_at is None


async def test_service_spot_makes_no_request():
    seen: list[str] = []
    redis = fakeredis.aioredis.FakeRedis()
    async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler(seen=seen))) as client:
        quote = (await build_service(client, redis).get_quotes([SPOT_SYMBOL])).quotes[0]
    assert seen == []
    assert quote.error is not None and quote.error.code == "ENDPOINT_UNVERIFIED"
    assert quote.asset_class == "TOKENIZED_EQUITY"
    assert set(quote.field_availability.values()) == {"NOT_PROVIDED_BY_SOURCE"}
    assert quote.price is None


async def test_service_cache_hit_and_explicit_refresh():
    seen: list[str] = []
    redis = fakeredis.aioredis.FakeRedis()
    async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler(seen=seen))) as client:
        service = build_service(client, redis)
        first = (await service.get_quotes([BINANCE_SYMBOL])).quotes[0]
        second = (await service.get_quotes([BINANCE_SYMBOL])).quotes[0]
        assert len(seen) == 1, "新鲜缓存命中不得重复请求上游"
        assert second.price == first.price
        # 与既有链路一致：成功刷新后租约在 TTL 内保留，强制刷新前先清理租约。
        await redis.delete(f"exchange:refresh:{BINANCE_SYMBOL}")
        third = (await service.get_quotes([BINANCE_SYMBOL], refresh=True)).quotes[0]
        assert len(seen) == 2 and third.price == first.price


async def test_service_stale_fallback_keeps_original_price():
    redis = fakeredis.aioredis.FakeRedis()
    async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler(status=503))) as client:
        service = build_service(client, redis)
        old = ExchangeQuoteDTO(
            **service._identity(BINANCE_SYMBOL, *parse_cx_symbol(BINANCE_SYMBOL)),
            price="370.00",
            received_at=datetime.now(UTC) - timedelta(seconds=400),
            quality_status="UNKNOWN",
        )
        await ExchangeQuoteCache(redis).preload(BINANCE_SYMBOL, old.model_dump_json())
        quote = (await service.get_quotes([BINANCE_SYMBOL])).quotes[0]
    assert quote.price == "370.00" and quote.quality_status == "STALE"
    assert quote.error is not None and quote.error.code == "PROVIDER_HTTP_ERROR"
    assert quote.cache_age_seconds is not None and quote.cache_age_seconds > 180


async def test_service_budget_is_independent_and_exhausts_cleanly():
    seen: list[str] = []
    redis = fakeredis.aioredis.FakeRedis()
    async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler(seen=seen))) as client:
        service = build_service(client, redis, exchange_quote_budget_per_minute=1)
        await service.get_quotes([BINANCE_SYMBOL])
        await redis.delete(f"exchange:refresh:{BINANCE_SYMBOL}")
        second = (await service.get_quotes([BINANCE_SYMBOL], refresh=True)).quotes[0]
    assert len(seen) == 1
    assert second.error is not None and second.error.code == "BUDGET_EXHAUSTED"


async def test_service_rejects_invalid_symbol_and_over_limit():
    redis = fakeredis.aioredis.FakeRedis()
    async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler())) as client:
        service = build_service(client, redis)
        with pytest.raises(ValueError):
            await service.get_quotes(["CN:600519"])
        with pytest.raises(ValueError):
            await service.get_quotes([BINANCE_SYMBOL] * 21)


async def test_service_disabled_makes_no_request():
    seen: list[str] = []
    redis = fakeredis.aioredis.FakeRedis()
    async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler(seen=seen))) as client:
        quote = (
            await build_service(client, redis, exchange_quote_enabled=False).get_quotes(
                [BINANCE_SYMBOL]
            )
        ).quotes[0]
    assert seen == [] and quote.error is not None
    assert quote.error.code == "OBSERVATION_DISABLED" and quote.price is None


async def test_independent_keyspace_does_not_touch_market_prefix():
    redis = fakeredis.aioredis.FakeRedis()
    async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler())) as client:
        await build_service(client, redis).get_quotes([BINANCE_SYMBOL])
    keys = [key.decode() if isinstance(key, bytes) else key for key in await redis.keys("*")]
    assert any(key.startswith("exchange:quote:") for key in keys)
    assert any(key.startswith("exchange:upstream:budget:") for key in keys)
    assert not any(key.startswith("market:") for key in keys)


# ---------------------------------------------------------------- 独立端点


async def test_endpoints_read_only_and_auth():
    redis = fakeredis.aioredis.FakeRedis()
    headers = {"Authorization": "Bearer test-token"}
    async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler())) as client:
        app = build_app(build_service(client, redis))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as caller:
            anon_get = await caller.get(
                "/api/v1/exchange-quotes/quotes", params={"symbols": BINANCE_SYMBOL}
            )
            assert anon_get.status_code == 401
            ok = await caller.get(
                "/api/v1/exchange-quotes/quotes",
                params={"symbols": BINANCE_SYMBOL},
                headers=headers,
            )
            assert ok.status_code == 200 and ok.json()["quotes"][0]["price"] == "374.64000"
            bad_refresh = await caller.get(
                "/api/v1/exchange-quotes/quotes",
                params={"symbols": BINANCE_SYMBOL, "refresh": "true"},
                headers=headers,
            )
            assert bad_refresh.status_code == 422
            assert bad_refresh.json()["code"] == "REFRESH_REQUIRES_POST"
            bad_symbol = await caller.get(
                "/api/v1/exchange-quotes/quotes",
                params={"symbols": "CN:600519"},
                headers=headers,
            )
            assert bad_symbol.status_code == 422
            assert bad_symbol.json()["code"] == "INVALID_EXCHANGE_SYMBOLS"
            no_token = await caller.post(
                "/api/v1/exchange-quotes/refresh", json={"symbols": [BINANCE_SYMBOL]}
            )
            assert no_token.status_code == 401
            with_token = await caller.post(
                "/api/v1/exchange-quotes/refresh",
                json={"symbols": [BINANCE_SYMBOL]},
                headers=headers,
            )
            assert with_token.status_code == 200
            assert with_token.json()["observation_only"] is True


def test_exchange_quote_proxy_is_optional_secret():
    """代理配置仅作用于观察域：默认空（直连），值按密文读取不进日志。"""
    assert Settings().exchange_quote_proxy_url.get_secret_value() == ""
    configured = Settings(exchange_quote_proxy_url=SecretStr("http://host.docker.internal:7890"))
    assert configured.exchange_quote_proxy_url.get_secret_value() == (
        "http://host.docker.internal:7890"
    )


def test_refresh_lease_outlives_request_timeout():
    """租约 TTL 必须大于请求超时，防请求进行中租约过期导致同标的并发双刷新。"""
    from cross_market.modules.exchange_quotes.infrastructure.cache import LEASE_SECONDS
    from cross_market.modules.exchange_quotes.infrastructure.sources import REQUEST_TIMEOUT

    assert LEASE_SECONDS > REQUEST_TIMEOUT
