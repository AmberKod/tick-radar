"""加密平台股票类标的独立 K 线域的拦截式专项测试。

原始响应片段来自 2026-11-25 7890 出口一手实测（见 ADR-023「接口实测」）；
本文件用 MockTransport 拦截，不触网、不伪造上游数据。
"""

from datetime import UTC, datetime

import fakeredis.aioredis
import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr

from cross_market.modules.exchange_quotes.application.candle_schemas import (
    ExchangeCandlesResponse,
    validate_interval,
    validate_limit,
)
from cross_market.modules.exchange_quotes.application.candle_service import (
    ExchangeCandleService,
)
from cross_market.modules.exchange_quotes.domain.candles import (
    BITGET_GRANULARITY,
    INTERVALS,
    candle_field_availability,
    interval_parameter,
    parse_binance_klines,
    parse_bitget_candles,
)
from cross_market.modules.exchange_quotes.domain.quotes import ExchangeRecordError
from cross_market.modules.exchange_quotes.infrastructure.candle_cache import (
    CANDLE_BUDGET_KEY,
)
from cross_market.modules.exchange_quotes.infrastructure.candle_sources import (
    BinanceKlineSource,
    BitgetCandleSource,
)
from cross_market.modules.exchange_quotes.infrastructure.sources import (
    BINANCE_HOST,
    BITGET_HOST,
    ExchangeSourceFailure,
)
from cross_market.modules.exchange_quotes.interfaces.router import router
from cross_market.shared.config import Settings
from cross_market.shared.exceptions import register_exception_handlers

BINANCE_SYMBOL = "CX:BINANCE:PERP:NVDAUSDT"
BITGET_SYMBOL = "CX:BITGET:PERP:NVDAUSDT"
SPOT_SYMBOL = "CX:BINANCE:SPOT:NVDABUSDT"

# 一手响应：fapi/v1/klines?symbol=NVDAUSDT&interval=1m&limit=2（2026-11-25 15:38 UTC）
BINANCE_KLINES_RAW = [
    [
        1795623480000,
        "141.86000",
        "141.98000",
        "141.73000",
        "141.79000",
        "16585.33",
        1795623539999,
        "2352243.2766000",
        2510,
        "8000.11",
        "1134000.11",
        "0",
    ],
    [
        1795623540000,
        "141.79000",
        "141.91000",
        "141.70000",
        "141.88000",
        "9231.02",
        1795623599999,
        "1310000.1000000",
        1900,
        "4100.11",
        "583000.11",
        "0",
    ],
]
# 一手响应：v2/mix/market/candles?symbol=NVDAUSDT&granularity=1m&limit=2
BITGET_CANDLES_RAW = {
    "code": "00000",
    "msg": "success",
    "requestTime": 1795623602730,
    "data": [
        ["1795623540000", "141.78", "141.88", "141.66", "141.79", "1891.63", "268187.7453"],
        ["1795623600000", "141.79", "141.95", "141.70", "141.90", "2100.11", "298000.1000"],
    ],
}


def make_handler(*, binance=None, bitget=None, seen=None, status=200):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if seen is not None:
            seen.append(url)
        if "/fapi/v1/klines" in url:
            return httpx.Response(status, json=BINANCE_KLINES_RAW if binance is None else binance)
        if "/v2/mix/market/candles" in url:
            return httpx.Response(status, json=BITGET_CANDLES_RAW if bitget is None else bitget)
        return httpx.Response(404)

    return handler


def build_app(service, token="test-token"):
    app = FastAPI()
    app.state.exchange_candle_service = service
    app.state.settings = Settings(api_token=SecretStr(token))
    app.include_router(router)
    register_exception_handlers(app)
    return app


async def get_json(app, path, token="test-token"):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        return await client.get(path, headers=headers)


# ---------------------------------------------------------------- 纯领域解析


def test_interval_whitelist_and_per_venue_mapping():
    assert INTERVALS == ("1m", "5m", "15m", "1h", "1d")
    assert [interval_parameter("BINANCE", i) for i in INTERVALS] == ["1m", "5m", "15m", "1h", "1d"]
    assert [interval_parameter("BITGET", i) for i in INTERVALS] == ["1m", "5m", "15m", "1H", "1D"]
    assert BITGET_GRANULARITY["1d"] == "1D"  # 实测小写 1d 返回 400171
    for bad in ("3m", "1H", "1d ", "1w", ""):
        with pytest.raises(ValueError):
            validate_interval(bad)
    for bad in (0, 201, -1):
        with pytest.raises(ValueError):
            validate_limit(bad)


def test_parse_binance_klines_preserves_raw_values_and_utc():
    bars = parse_binance_klines(BINANCE_KLINES_RAW, 2)
    assert len(bars) == 2
    assert bars[0]["open"] == "141.86000" and bars[0]["volume"] == "16585.33"
    assert bars[0]["close_time_raw"] == "1795623539999"
    assert bars[0]["confirmed"] is None
    assert bars[0]["open_time_utc"] == datetime.fromtimestamp(1795623480, tz=UTC)
    assert bars[1]["open_time_raw"] == "1795623540000"


def test_parse_bitget_candles_has_no_close_time():
    bars = parse_bitget_candles(BITGET_CANDLES_RAW, 2)
    assert [b["close"] for b in bars] == ["141.79", "141.90"]
    assert all(b["close_time_raw"] is None for b in bars)
    assert all(b["confirmed"] is None for b in bars)
    matrix = candle_field_availability("BITGET")
    assert matrix["close_time"] == "NOT_PROVIDED_BY_SOURCE"
    assert matrix["confirmed"] == "NOT_PROVIDED_BY_SOURCE"


def test_invalid_records_are_rejected_not_silently_dropped():
    bad_rows = [
        [1795623480000, "141.86", "140.00", "141.73", "141.79", "1", 1795623539999],  # high < close
        [1795623480000, "141.86", "141.98", "141.73", "141.79", "1", "not-a-ts"],
        [1795623480000, "NaN", "141.98", "141.73", "141.79", "1", 1795623539999],
    ]
    for row in bad_rows:
        with pytest.raises(ExchangeRecordError):
            parse_binance_klines([row], 1)
    with pytest.raises(ExchangeRecordError):
        parse_binance_klines([BINANCE_KLINES_RAW[1], BINANCE_KLINES_RAW[0]], 2)  # 乱序
    with pytest.raises(ExchangeRecordError):
        parse_binance_klines([BINANCE_KLINES_RAW[0], BINANCE_KLINES_RAW[0]], 2)  # 重复
    with pytest.raises(ExchangeRecordError):
        parse_bitget_candles({"code": "400171", "msg": "Parameter verification failed"}, 2)
    with pytest.raises(ExchangeRecordError):
        parse_binance_klines([], 2)


def test_limit_truncates_without_padding():
    assert len(parse_binance_klines(BINANCE_KLINES_RAW, 1)) == 1
    assert len(parse_binance_klines(BINANCE_KLINES_RAW, 200)) == 2  # 不补足到 limit


# ---------------------------------------------------------------- 适配器


async def test_sources_use_only_measured_endpoints_and_parameters():
    seen: list[str] = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler(seen=seen))) as client:
        binance_bars, _ = await BinanceKlineSource(client).fetch("PERP", "NVDAUSDT", "1h", 120)
        bitget_bars, _ = await BitgetCandleSource(client).fetch("PERP", "NVDAUSDT", "1d", 120)
        with pytest.raises(ExchangeSourceFailure) as exc:
            await BinanceKlineSource(client).fetch("SPOT", "NVDABUSDT", "1m", 120)
    assert len(binance_bars) == 2 and len(bitget_bars) == 2
    assert exc.value.code == "ENDPOINT_UNVERIFIED"
    assert len(seen) == 2, "SPOT 端点未实测，不得发出任何请求"
    assert f"{BINANCE_HOST}/fapi/v1/klines" in seen[0]
    assert "interval=1h" in seen[0] and "limit=120" in seen[0]
    assert f"{BITGET_HOST}/api/v2/mix/market/candles" in seen[1]
    assert "granularity=1D" in seen[1] and "productType=USDT-FUTURES" in seen[1]


# ---------------------------------------------------------------- 服务 / 端点


async def test_get_candles_anonymous_readonly_contract():
    redis = fakeredis.aioredis.FakeRedis()
    async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler())) as client:
        service = ExchangeCandleService(client, redis, Settings())
        app = build_app(service)
        path = f"/api/v1/exchange-quotes/candles?symbol={BINANCE_SYMBOL}&interval=1m&limit=2"
        assert (await get_json(app, path, token=None)).status_code == 401
        response = await get_json(app, path)
    assert response.status_code == 200
    body = ExchangeCandlesResponse.model_validate(response.json())
    assert body.symbol == BINANCE_SYMBOL and body.interval == "1m"
    assert body.interval_parameter == "1m" and body.limit == 2
    assert len(body.bars) == 2 and body.bars[0].close == "141.79000"
    assert body.bars[0].confirmed is None
    assert body.market_status == "ALWAYS_OPEN" and body.delay_status == "UNKNOWN"
    assert body.timestamp_semantics == "VENDOR_RAW_UNVERIFIED"
    assert body.last_bar_status == "UNCONFIRMED_UNVERIFIED"
    assert body.observation_only is True and body.quality_status == "UNKNOWN"
    assert "最后一根" in "".join(body.warnings)
    assert "K 线为公开接口 REST 快照" in body.disclosure
    await redis.aclose()


async def test_bitget_endpoint_and_granularity_mapping():
    redis = fakeredis.aioredis.FakeRedis()
    seen: list[str] = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler(seen=seen))) as client:
        service = ExchangeCandleService(client, redis, Settings())
        path = f"/api/v1/exchange-quotes/candles?symbol={BITGET_SYMBOL}&interval=1d&limit=2"
        response = await get_json(build_app(service), path)
    assert response.status_code == 200
    body = ExchangeCandlesResponse.model_validate(response.json())
    assert body.interval_parameter == "1D" and body.source_time_field == "[0] ts"
    assert len(body.bars) == 2 and all(bar.close_time_raw is None for bar in body.bars)
    assert "granularity=1D" in seen[0]
    await redis.aclose()


async def test_invalid_parameters_return_422_without_upstream_request():
    redis = fakeredis.aioredis.FakeRedis()
    seen: list[str] = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler(seen=seen))) as client:
        app = build_app(ExchangeCandleService(client, redis, Settings()))
        cases = [
            "/api/v1/exchange-quotes/candles?symbol=CN:600519&interval=1m",
            f"/api/v1/exchange-quotes/candles?symbol={BINANCE_SYMBOL}&interval=3m",
            f"/api/v1/exchange-quotes/candles?symbol={BINANCE_SYMBOL}&interval=1m&limit=201",
        ]
        codes = [(await get_json(app, path)).status_code for path in cases]
    assert codes == [422, 422, 422]
    assert seen == [], "参数校验失败不得发出上游请求"
    await redis.aclose()


async def test_refresh_requires_token_and_bypasses_cache():
    redis = fakeredis.aioredis.FakeRedis()
    seen: list[str] = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler(seen=seen))) as client:
        app = build_app(ExchangeCandleService(client, redis, Settings()))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as caller:
            anonymous = await caller.post(
                "/api/v1/exchange-quotes/candles/refresh",
                json={"symbol": BINANCE_SYMBOL, "interval": "1m", "limit": 2},
            )
            authorized = await caller.post(
                "/api/v1/exchange-quotes/candles/refresh",
                json={"symbol": BINANCE_SYMBOL, "interval": "1m", "limit": 2},
                headers={"Authorization": "Bearer test-token"},
            )
    assert anonymous.status_code == 401
    assert authorized.status_code == 200
    assert len(authorized.json()["bars"]) == 2
    assert len(seen) == 1, "未鉴权请求不得触发上游取数"
    await redis.aclose()


async def test_cache_is_isolated_from_quote_keyspace_and_reused():
    redis = fakeredis.aioredis.FakeRedis()
    seen: list[str] = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler(seen=seen))) as client:
        app = build_app(ExchangeCandleService(client, redis, Settings()))
        path = f"/api/v1/exchange-quotes/candles?symbol={BINANCE_SYMBOL}&interval=1m&limit=2"
        first = await get_json(app, path)
        second = await get_json(app, path)
    assert first.status_code == second.status_code == 200
    assert len(seen) == 1, "30 秒内同参数应复用缓存，不重复打上游"
    keys = [key.decode() if isinstance(key, bytes) else key for key in await redis.keys("*")]
    assert any(key.startswith("exchange:candle:") for key in keys)
    assert any(CANDLE_BUDGET_KEY in key for key in keys)
    assert not any(key.startswith("exchange:quote:") for key in keys)
    assert not any(key.startswith("market:") for key in keys)
    await redis.aclose()


async def test_upstream_failure_returns_empty_bars_then_stale_snapshot():
    redis = fakeredis.aioredis.FakeRedis()
    async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler())) as client:
        service = ExchangeCandleService(client, redis, Settings())
        ok = await service.get_candles(BINANCE_SYMBOL, "1m", 2)
    assert len(ok.bars) == 2
    # 预置旧值后，用失败上游覆盖：旧 bars 保留但降 STALE。
    await redis.delete(f"exchange:candle:lease:{BINANCE_SYMBOL}:1m:2")
    async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler(status=500))) as client:
        service = ExchangeCandleService(client, redis, Settings())
        failed = await service.get_candles(BINANCE_SYMBOL, "1m", 2, refresh=True)
    assert failed.quality_status == "STALE" and failed.error is not None
    assert len(failed.bars) == 2 and failed.bars[0].close == ok.bars[0].close
    assert any("STALE" in warning for warning in failed.warnings)
    await redis.aclose()


async def test_refresh_right_after_get_is_not_blocked_by_lease():
    redis = fakeredis.aioredis.FakeRedis()
    seen: list[str] = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler(seen=seen))) as client:
        service = ExchangeCandleService(client, redis, Settings())
        first = await service.get_candles(BINANCE_SYMBOL, "1m", 2)
        second = await service.get_candles(BINANCE_SYMBOL, "1m", 2, refresh=True)
    assert first.error is None and second.error is None
    assert len(first.bars) == len(second.bars) == 2
    assert len(seen) == 2, "强制刷新应重新取数，而不是被上一次 GET 的租约挡住"
    assert await redis.get(f"exchange:candle:lease:{BINANCE_SYMBOL}:1m:2") is None
    await redis.aclose()


async def test_missing_old_snapshot_failure_has_no_fabricated_bars():
    redis = fakeredis.aioredis.FakeRedis()
    async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler(binance=[]))) as client:
        service = ExchangeCandleService(client, redis, Settings())
        result = await service.get_candles(BINANCE_SYMBOL, "1m", 2)
    assert result.bars == [] and result.error is not None
    assert result.error.code == "INVALID_PROVIDER_RECORD"
    assert result.quality_status == "INVALID"
    await redis.aclose()
