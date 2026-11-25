"""新浪备用源与主备降级专项：验证链路，不代表实时性或授权通过。"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import fakeredis.aioredis
import httpx
import pytest

from cross_market.modules.market_data.application.schemas import QuoteDTO
from cross_market.modules.market_data.application.service import QuoteService
from cross_market.modules.market_data.domain.quotes import (
    parse_sina_record,
    sina_symbol_key,
)
from cross_market.modules.market_data.infrastructure.sina import SinaSource
from cross_market.modules.market_data.infrastructure.tencent import ProviderFailure, TencentSource
from cross_market.shared.config import Settings

TENCENT_HOST = "qt.gtimg.cn"
SINA_HOST = "hq.sinajs.cn"


def tencent_record(key="sh600519", ticker="600519", price="12.345"):
    parts = [""] * 31
    parts[0:5] = ["1", "测试证券", ticker, price, "10.001"]
    parts[30] = "20261120150000"
    return f'v_{key}="{"~".join(parts)}";'


def sina_cn(price="12.345", previous="10.001", date="2026-11-20", clock="15:00:00"):
    parts = [""] * 34
    parts[0], parts[1], parts[2], parts[3] = "测试证券", "10.000", previous, price
    parts[30], parts[31] = date, clock
    return f'var hq_str_sh600519="{",".join(parts)}";'


def sina_hk(price="12.345", previous="10.001", date="2026/11/20", clock="15:00:00"):
    parts = [""] * 25
    parts[0], parts[1] = "TEST", "测试港股"
    parts[2], parts[3], parts[6] = "10.000", previous, price
    parts[17], parts[18] = date, clock
    return f'var hq_str_rt_hk00700="{",".join(parts)}";'


def sina_us(price="12.3450", previous="10.0010"):
    parts = [""] * 38
    parts[0], parts[1], parts[3], parts[26] = "测试美股", price, "2026-11-25 09:16:07", previous
    return f'var hq_str_gb_aapl="{",".join(parts)}";'


def service(client, **settings):
    return QuoteService(client, fakeredis.aioredis.FakeRedis(), Settings(**settings))


# --- 供应商代码映射：未验证覆盖的代码不猜测 ---------------------------------


@pytest.mark.parametrize(
    "symbol,expected",
    [
        ("CN:600519", "sh600519"),
        ("CN:000001", "sz000001"),
        ("CN:159915", "sz159915"),
        ("CN:510300", "sh510300"),
        ("HK:00700", "rt_hk00700"),
        ("US:AAPL", "gb_aapl"),
        ("CN:430047", None),  # 北交所
        ("CN:920001", None),
        ("US:BRK.B", None),  # 带点代码
        ("US:aapl", None),
        ("XX:123", None),
    ],
)
def test_sina_symbol_key(symbol, expected):
    assert sina_symbol_key(symbol) == expected


async def test_tencent_source_exposes_same_contract():
    async with httpx.AsyncClient() as client:
        source = TencentSource(client)
        assert source.name == "tencent_public"
        assert source.symbol_key("CN:600519") == "sh600519"


# --- 新浪记录解析：金额、时区与美股时间语义 ---------------------------------


@pytest.mark.parametrize(
    "symbol,payload,exchange,timestamp",
    [
        ("CN:600519", sina_cn(), "SSE", datetime(2026, 11, 20, 7, tzinfo=UTC)),
        ("HK:00700", sina_hk(), "HKEX", datetime(2026, 11, 20, 7, tzinfo=UTC)),
        ("US:AAPL", sina_us(), None, None),
    ],
)
def test_parse_sina_record(symbol, payload, exchange, timestamp):
    raw = payload.split('"')[1]
    fields = parse_sina_record(symbol, raw)
    assert fields["price"] in {"12.345", "12.3450"}
    assert fields["change_percent"] == "23.4377"
    assert fields["provider_exchange"] == exchange
    assert fields["market_timestamp"] == timestamp
    assert fields["timestamp_timezone_basis"] == ("MARKET_INFERRED" if timestamp else "UNVERIFIED")
    if symbol.startswith("US:"):
        assert fields["source_time_raw"] == "2026-11-25 09:16:07"  # 只留原文，不当行情时点


@pytest.mark.parametrize(
    "symbol,payload",
    [
        ("CN:600519", sina_cn(price="0.000")),  # 停牌零价不编造
        ("CN:600519", sina_cn(previous="0.000")),
        ("HK:00700", sina_hk()[:40]),  # 字段不足
        ("CN:430047", sina_cn()),  # 未覆盖代码
    ],
)
def test_parse_sina_record_rejects_invalid(symbol, payload):
    with pytest.raises(ValueError):
        parse_sina_record(symbol, payload.split('"')[1] if '"' in payload else payload)


def test_parse_sina_record_rejects_cross_market_layout():
    # 新浪记录无证券代码字段，用日期布局指纹阻止 CN 记录被当成 HK 解析。
    raw = sina_cn().split('"')[1]
    with pytest.raises(ValueError):
        parse_sina_record("HK:00700", raw)


# --- SinaSource 抓取：固定 host、Referer、编码与稳定错误码 -------------------


async def test_sina_fetch_normalizes_keys_and_requires_referer():
    seen = []

    def handler(request):
        seen.append(request)
        assert "finance.sina.com.cn" in request.headers.get("referer", "")
        return httpx.Response(200, content=(sina_cn() + sina_hk() + sina_us()).encode("gb18030"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        records, received_at = await SinaSource(client).fetch(
            ["CN:600519", "HK:00700", "US:AAPL", "CN:430047"]
        )
    assert set(records) == {"sh600519", "rt_hk00700", "gb_aapl"}
    assert received_at.tzinfo is not None
    assert SINA_HOST in str(seen[0].url)
    assert "430047" not in str(seen[0].url)  # 未覆盖代码不发出请求


async def test_sina_fetch_ignores_duplicates_and_empty_payload():
    payload = sina_cn() + sina_cn(price="99.9") + 'var hq_str_rt_hk00700="";'
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=payload.encode("gb18030"))
        )
    ) as client:
        records, _ = await SinaSource(client).fetch(["CN:600519", "HK:00700"])
    assert set(records) == set()  # 重复键与空记录都不采用


async def test_sina_fetch_treats_empty_plus_valid_as_duplicate():
    # 与腾讯口径一致：同键的空记录 + 有效记录也算重复，不能采用有效记录。
    payload = 'var hq_str_sh600519="";' + sina_cn()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=payload.encode("gb18030"))
        )
    ) as client:
        records, _ = await SinaSource(client).fetch(["CN:600519"])
    assert records == {}


@pytest.mark.parametrize(
    "response,expected",
    [
        (httpx.Response(429), "PROVIDER_RATE_LIMIT"),
        (httpx.Response(503), "PROVIDER_HTTP_ERROR"),
    ],
)
async def test_sina_fetch_stable_error_codes(response, expected):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as client:
        with pytest.raises(ProviderFailure) as raised:
            await SinaSource(client).fetch(["CN:600519"])
    assert raised.value.code == expected


async def test_sina_fetch_rejects_oversized_body():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=b"x" * (256 * 1024 + 1))
        )
    ) as client:
        with pytest.raises(ProviderFailure) as raised:
            await SinaSource(client).fetch(["CN:600519"])
    assert raised.value.code == "PROVIDER_BODY_TOO_LARGE"


# --- 主备降级：只在主源技术失败时补位 ---------------------------------------


async def test_primary_failure_falls_back_and_marks_source():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if TENCENT_HOST in str(request.url):
            return httpx.Response(503)
        return httpx.Response(200, content=sina_cn().encode("gb18030"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        quote = (await service(client).get_quotes(["CN:600519"])).quotes[0]
    assert quote.source == "sina_public"
    assert quote.fallback_used is True
    assert quote.price == "12.345"
    assert quote.provider_symbol == "sh600519"
    assert quote.error is None
    assert any("已降级到新浪公开候选源" in warning for warning in quote.warnings)
    assert quote.delay_status == "UNKNOWN" and quote.observation_only is True
    assert len(seen) == 2


async def test_primary_success_does_not_request_fallback():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, content=tencent_record().encode("gb18030"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        quote = (await service(client).get_quotes(["CN:600519"])).quotes[0]
    assert quote.source == "tencent_public" and quote.fallback_used is False
    assert len(seen) == 1 and SINA_HOST not in seen[0]


async def test_fallback_only_for_missing_symbol():
    def handler(request):
        if TENCENT_HOST in str(request.url):
            return httpx.Response(200, content=tencent_record().encode("gb18030"))
        return httpx.Response(200, content=sina_hk().encode("gb18030"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        quotes = (await service(client).get_quotes(["CN:600519", "HK:00700"])).quotes
    assert quotes[0].source == "tencent_public" and quotes[0].fallback_used is False
    assert quotes[1].source == "sina_public" and quotes[1].fallback_used is True
    assert quotes[1].price == "12.345"


async def test_both_sources_fail_keeps_primary_error_code():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(503))
    ) as client:
        quote = (await service(client).get_quotes(["CN:600519"])).quotes[0]
    assert quote.error is not None and quote.error.code == "PROVIDER_HTTP_ERROR"
    assert quote.price is None and quote.fallback_used is False


async def test_fallback_disabled_keeps_single_source_behavior():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(503)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        configured = service(client, quote_fallback_enabled=False)
        quote = (await configured.get_quotes(["CN:600519"])).quotes[0]
    assert len(seen) == 1
    assert quote.error.code == "PROVIDER_HTTP_ERROR"


async def test_fallback_does_not_bypass_budget_gate():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(503)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        quote_service = service(client)
        quote_service.cache.take_budget = AsyncMock(side_effect=[True, False])
        quote = (await quote_service.get_quotes(["CN:600519"])).quotes[0]
    assert len(seen) == 1 and SINA_HOST not in seen[0]
    assert quote.error.code == "PROVIDER_HTTP_ERROR"
    assert quote.fallback_used is False and quote.source == "tencent_public"


async def test_no_supported_symbol_does_not_consume_fallback_budget():
    """全部标的都不被备用源覆盖时，不应空转扣费或发出备用请求。"""
    seen, budgets = [], []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(503)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        quote_service = service(client)
        original = quote_service.cache.take_budget

        async def counted():
            value = await original()
            budgets.append(value)
            return value

        quote_service.cache.take_budget = counted
        quotes = (await quote_service.get_quotes(["CN:430047", "US:BRK.B"])).quotes
    assert len(budgets) == 1, "无可降级标的时不得扣第二次预算"
    assert len(seen) == 1 and SINA_HOST not in seen[0]
    assert all(quote.error is not None for quote in quotes)


async def test_stale_old_price_does_not_inherit_fallback_marker():
    """双源都失败保留旧价时，不能继续呈现为本轮降级成功。"""
    state = {"sina_up": True}

    def handler(request):
        if TENCENT_HOST in str(request.url):
            return httpx.Response(503)
        if state["sina_up"]:
            return httpx.Response(200, content=sina_cn().encode("gb18030"))
        return httpx.Response(503)

    redis = fakeredis.aioredis.FakeRedis()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        quote_service = QuoteService(client, redis, Settings())
        first = (await quote_service.get_quotes(["CN:600519"])).quotes[0]
        assert first.fallback_used is True and first.error is None
        state["sina_up"] = False
        await redis.delete("market:refresh:CN:600519")
        quote_service._attempts.clear()
        second = (await quote_service.get_quotes(["CN:600519"], refresh=True)).quotes[0]
    assert second.price == first.price and second.quality_status == "STALE"
    assert second.error is not None and second.error.code == "PROVIDER_HTTP_ERROR"
    assert second.fallback_used is False
    assert second.source == "sina_public"  # 旧价来源仍如实标注
    assert not any("已降级到新浪公开候选源" in w for w in second.warnings)


async def test_invalid_fallback_record_keeps_primary_error():
    def handler(request):
        if TENCENT_HOST in str(request.url):
            return httpx.Response(503)
        return httpx.Response(200, content=sina_cn(price="0.000").encode("gb18030"))

    redis = fakeredis.aioredis.FakeRedis()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        quote = (await QuoteService(client, redis, Settings()).get_quotes(["CN:600519"])).quotes[0]
        cached = await redis.get("market:quote:CN:600519")
    assert quote.price is None and quote.error.code == "PROVIDER_HTTP_ERROR"
    assert quote.fallback_used is False
    if cached:
        assert QuoteDTO.model_validate_json(cached).price is None


async def test_fallback_quote_survives_cache_roundtrip():
    """走 snapshot() 的生产读取路径（含 _read 身份校验与 present）。"""

    def handler(request):
        if TENCENT_HOST in str(request.url):
            return httpx.Response(503)
        return httpx.Response(200, content=sina_cn().encode("gb18030"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        quote_service = service(client)
        first = (await quote_service.get_quotes(["CN:600519"])).quotes[0]
        restored = (await quote_service.snapshot(["CN:600519"])).quotes[0]
    assert restored.source == "sina_public" and restored.fallback_used is True
    assert restored.price == first.price
    assert any("已降级到新浪公开候选源" in w for w in restored.warnings)
