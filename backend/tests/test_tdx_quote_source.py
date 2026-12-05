"""通达信备用源专项：代码映射、float32 量化、无源端时间戳的口径与降级链路。

不联网：客户端用假实现注入，只验证适配层语义。
"""

from datetime import UTC, datetime
from decimal import Decimal

import fakeredis.aioredis
import httpx
import pandas as pd
import pytest

from cross_market.modules.market_data.application.ports import ProviderFailure
from cross_market.modules.market_data.application.service import QuoteService
from cross_market.modules.market_data.domain.quotes import (
    parse_tdx_quote,
    tdx_symbol_key,
)
from cross_market.modules.market_data.infrastructure.tdx_quote import (
    TdxQuoteSource,
    tdx_price,
)
from cross_market.shared.config import Settings

TENCENT_HOST = "qt.gtimg.cn"


def tdx_frame(rows):
    """构造与上游一致的最小 DataFrame；列名与真实响应保持相同。"""
    return pd.DataFrame(rows, columns=["code", "name", "close", "pre_close"])


class FakeClient:
    """按市场返回预置行，并记录收到的请求，便于断言「不该发请求时没发」。"""

    def __init__(self, rows=None, error=None):
        self.rows = rows or []
        self.error = error
        self.calls = []
        self.closed = 0

    def get_stock_quotes(self, stocks, fields=None):
        self.calls.append(("cn", list(stocks)))
        if self.error:
            raise self.error
        return tdx_frame(self.rows)

    def goods_quotes(self, stocks, fields=None):
        self.calls.append(("ex", list(stocks)))
        if self.error:
            raise self.error
        return tdx_frame(self.rows)

    def close(self):
        self.closed += 1


def source_with(fake, **kwargs):
    """把 _connect 换掉，绕开真实 TCP；其余逻辑保持原样。"""
    source = TdxQuoteSource(**kwargs)
    source._connect = lambda kind: fake  # noqa: SLF001 - 测试注入点
    return source


# --- 代码映射：未验证覆盖的证券不猜测 ---------------------------------------


@pytest.mark.parametrize(
    "symbol,expected",
    [
        ("CN:600519", "1:600519"),  # 沪
        ("CN:000001", "0:000001"),  # 深
        ("CN:300750", "0:300750"),
        ("HK:00700", "31:00700"),  # 港股主板
        ("US:AAPL", "74:AAPL"),
        ("CN:430047", None),  # 北交所未验证
        ("CN:920001", None),
        ("CN:510300", None),  # 基金未验证
        ("HK:0070", None),  # 位数不足
        ("US:BRK.B", None),  # 带点代码
        ("US:aapl", None),
        ("XX:123", None),
    ],
)
def test_tdx_symbol_key(symbol, expected):
    assert tdx_symbol_key(symbol) == expected


# --- float32 量化 -----------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        (205.02000427246094, "205.02"),
        (1513.0, "1513"),
        (32.43000030517578, "32.43"),
        (0.00005, "0.0001"),  # 量化到 4 位后四舍五入
        ("12.345", "12.345"),
        (None, None),
        (0, None),
        (-1.5, None),
        (float("nan"), None),
        ("abc", None),
    ],
)
def test_tdx_price_quantizes_float32(raw, expected):
    assert tdx_price(raw) == expected


def test_tdx_price_never_returns_scientific_notation():
    """normalize() 单独用会把 1513 印成 1.513E+3，必须定点输出。"""
    for value in (1513.0, 10000.0, 205.02000427246094):
        rendered = tdx_price(value)
        assert rendered is not None and "E" not in rendered.upper()


# --- 解析：字段映射与「没有源端时间戳」的口径 -------------------------------


def test_parse_tdx_quote_maps_fields_and_refuses_to_fake_a_timestamp():
    fields = parse_tdx_quote(
        "CN:600519", '{"price": "1513", "prev_close": "1485", "name": "贵州茅台"}'
    )
    assert fields["price"] == "1513" and fields["prev_close"] == "1485"
    assert fields["change"] == "28" and fields["change_percent"] == "1.8855"
    assert fields["name"] == "贵州茅台"
    # 上游没有时间列，所以既没有原文也没有时间戳；不拿接收时刻冒充来源时刻。
    assert fields["source_time_raw"] is None
    assert fields["market_timestamp"] is None
    assert fields["timestamp_timezone_basis"] == "UNAVAILABLE"
    assert fields["provider_exchange"] is None


def test_parse_tdx_quote_computes_negative_change():
    fields = parse_tdx_quote(
        "HK:00700", '{"price": "334.4", "prev_close": "341.8", "name": "腾讯控股"}'
    )
    assert fields["change"] == "-7.4" and fields["change_percent"] == "-2.1650"


@pytest.mark.parametrize(
    "raw",
    [
        "not-json",
        "[]",
        '{"price": "0", "prev_close": "10"}',
        '{"price": "12", "prev_close": "0"}',
        '{"price": "", "prev_close": "10"}',
        '{"prev_close": "10"}',
    ],
)
def test_parse_tdx_quote_rejects_invalid(raw):
    with pytest.raises(ValueError):
        parse_tdx_quote("CN:600519", raw)


def test_parse_tdx_quote_rejects_unknown_market():
    with pytest.raises(ValueError):
        parse_tdx_quote("XX:123", '{"price": "1", "prev_close": "1"}')


# --- 抓取：只请求支持覆盖的标的 ---------------------------------------------


async def test_fetch_returns_records_keyed_by_provider_code():
    fake = FakeClient(
        [{"code": "600519", "name": "贵州茅台", "close": 1513.0, "pre_close": 1485.0}]
    )
    records, received_at = await source_with(fake).fetch(["CN:600519"])
    assert list(records) == ["1:600519"]
    assert received_at.tzinfo is not None
    assert '"price": "1513"' in records["1:600519"]
    assert fake.calls == [("cn", [(1, "600519")])]


async def test_fetch_skips_unsupported_symbols_without_requesting():
    fake = FakeClient([])
    records, _ = await source_with(fake).fetch(["CN:430047", "US:BRK.B"])
    assert records == {}
    assert fake.calls == []


async def test_fetch_rejects_more_than_fifty_symbols():
    fake = FakeClient([])
    with pytest.raises(ProviderFailure) as excinfo:
        await source_with(fake).fetch([f"US:A{index}" for index in range(51)])
    assert excinfo.value.code == "PROVIDER_SYMBOL_LIMIT"


async def test_fetch_drops_rows_the_upstream_returns_extra():
    """上游可能多给行；不属于本次请求的标的一律不进结果。"""
    fake = FakeClient(
        [
            {"code": "AAPL", "name": "苹果", "close": 347.0, "pre_close": 346.0},
            {"code": "MSFT", "name": "微软", "close": 452.0, "pre_close": 467.0},
        ]
    )
    records, _ = await source_with(fake).fetch(["US:AAPL"])
    assert list(records) == ["74:AAPL"]


async def test_fetch_skips_rows_with_unusable_price():
    fake = FakeClient([{"code": "AAPL", "name": "苹果", "close": 0, "pre_close": 346.0}])
    records, _ = await source_with(fake).fetch(["US:AAPL"])
    assert records == {}


async def test_fetch_maps_market_ids_for_cn_hk_us():
    fake = FakeClient([])
    await source_with(fake).fetch(["CN:600519", "CN:000001", "HK:00700", "US:AAPL"])
    assert fake.calls == [
        ("cn", [(1, "600519"), (0, "000001")]),
        ("ex", [(31, "00700")]),
        ("ex", [(74, "AAPL")]),
    ]


async def test_fetch_converts_upstream_failure_to_stable_code_and_resets():
    fake = FakeClient(error=ConnectionResetError("boom"))
    source = source_with(fake)
    source._clients["cn"] = fake  # noqa: SLF001 - 模拟已建连后连接坏掉
    with pytest.raises(ProviderFailure) as excinfo:
        await source.fetch(["CN:600519"])
    assert excinfo.value.code == "PROVIDER_UNAVAILABLE:ConnectionResetError"
    # 连接态坏了必须丢弃，否则一次握手失败会拖死后续每一轮。
    assert source._clients == {}  # noqa: SLF001
    assert fake.closed == 1


# --- 服务层：配置切换与降级链路 ---------------------------------------------


def tencent_record(key="sh600519", ticker="600519", price="12.345"):
    parts = [""] * 31
    parts[0:5] = ["1", "测试证券", ticker, price, "10.001"]
    parts[30] = "20261120150000"
    return f'v_{key}="{"~".join(parts)}";'


def tdx_service(client, **settings):
    service = QuoteService(
        client, fakeredis.aioredis.FakeRedis(), Settings(quote_fallback_source="tdx", **settings)
    )
    return service


async def test_service_uses_tdx_as_configured_fallback():
    def handler(request):
        if TENCENT_HOST in str(request.url):
            return httpx.Response(503)
        raise AssertionError("配置成通达信时不应再请求新浪")

    fake = FakeClient(
        [{"code": "600519", "name": "贵州茅台", "close": 12.345, "pre_close": 10.001}]
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = tdx_service(client)
        service.fallback_source = source_with(fake)
        quote = (await service.get_quotes(["CN:600519"])).quotes[0]
    assert quote.source == "tdx" and quote.fallback_used is True
    assert quote.price == "12.345" and quote.error is None
    # provider_symbol 必须是供应商代码，不能拿统一 symbol 冒充。
    assert quote.provider_symbol == "1:600519"
    # 没有源端时间戳就必须说出来，不能让「降级成功」被读成「时效已验证」。
    assert any("不提供源端时间戳" in warning for warning in quote.warnings)
    assert quote.timestamp_timezone_basis == "UNAVAILABLE"
    assert quote.source_time_status == "UNKNOWN"


async def test_service_rejects_unknown_fallback_source():
    with pytest.raises(ValueError):
        Settings(quote_fallback_source="eastmoney")


async def test_service_keeps_sina_as_default_fallback():
    """默认值不动：不让已有部署在无提示的情况下换源。"""
    async with httpx.AsyncClient() as client:
        service = QuoteService(client, fakeredis.aioredis.FakeRedis(), Settings())
    assert service.fallback_source.name == "sina_public"


# --- 美股 15 分钟延迟：实测值必须参与时效判定 ---------------------------------


def test_declared_delay_is_reported_only_where_it_was_measured():
    """美股有实测值（900 秒）；A 股/港股未在开盘时段测过，返回 None 而不是 0。"""
    source = TdxQuoteSource()
    assert source.declared_delay_seconds("US") == 900
    assert source.declared_delay_seconds("CN") is None
    assert source.declared_delay_seconds("HK") is None
    # 确认该源已改为实时行情时才允许关掉折算。
    assert TdxQuoteSource(us_delay_seconds=0).declared_delay_seconds("US") is None


async def test_us_fallback_shifts_source_time_by_the_measured_delay():
    """降级到通达信后，美股来源时间必须是「接收时刻 − 900」，否则 15 分钟前的价格
    会被当成实时价——接收时刻就是当前时刻，看起来和实时价一样新。"""
    def handler(request):
        if TENCENT_HOST in str(request.url):
            return httpx.Response(503)
        raise AssertionError("配置成通达信时不应再请求新浪")

    fake = FakeClient(
        [{"code": "AAPL", "name": "苹果", "close": 347.0, "pre_close": 346.0}]
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = tdx_service(client)
        service.fallback_source = source_with(fake)
        quote = (await service.get_quotes(["US:AAPL"])).quotes[0]
    assert quote.source == "tdx" and quote.fallback_used is True
    assert quote.provider_symbol == "74:AAPL"
    assert quote.timestamp_timezone_basis == "SOURCE_DECLARED_DELAY"
    assert quote.source_age_seconds == pytest.approx(900, abs=5)
    assert quote.source_time_status == "STALE"
    # 告警只接受 quality_status=UNKNOWN；15 分钟旧价必须是 STALE，否则会驱动告警。
    # 美股推断不出交易所、market_state 恒为 UNKNOWN，所以这里不能靠市场状态判定。
    assert quote.quality_status == "STALE"
    # 说明必须点名「15 分钟延迟」，不能只说「时效未核验」——后者听起来像可能是实时的。
    assert any("15 分钟延迟" in warning for warning in quote.warnings)


async def test_cn_fallback_keeps_the_delay_undeclared():
    """A 股延迟未实测，就不能顺手折算成「0 延迟」或伪造一个来源时间。"""
    def handler(request):
        if TENCENT_HOST in str(request.url):
            return httpx.Response(503)
        raise AssertionError("配置成通达信时不应再请求新浪")

    fake = FakeClient(
        [{"code": "600519", "name": "贵州茅台", "close": 12.345, "pre_close": 10.001}]
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = tdx_service(client)
        service.fallback_source = source_with(fake)
        quote = (await service.get_quotes(["CN:600519"])).quotes[0]
    assert quote.timestamp_timezone_basis == "UNAVAILABLE"
    assert quote.market_timestamp is None
    assert quote.source_time_status == "UNKNOWN"
    assert any("尚未实测" in warning for warning in quote.warnings)


async def test_stale_quote_drops_the_tdx_fallback_warning():
    """呈现时按本轮标记重建降级说明，不能每呈现一次就多挂一句。"""
    service = tdx_service(httpx.AsyncClient())
    old = service.empty("CN:600519", "PROVIDER_HTTP_ERROR", "旧价")
    old.fallback_used = True
    old.source = "tdx"
    old.received_at = datetime.now(UTC)
    old.warnings = [
        "主源未返回可用报价，已降级到通达信源；该源不提供源端时间戳，时效只能按接收时间判断，授权仍未核验"
    ]
    presented = service.present(old, datetime.now(UTC))
    assert presented.fallback_used is True
    assert sum("已降级到通达信源" in warning for warning in presented.warnings) == 1
    # 再来一次也不会翻倍——缓存里的 DTO 会反复经过 present()。
    again = service.present(presented, datetime.now(UTC))
    assert sum("已降级到通达信源" in warning for warning in again.warnings) == 1


def test_decimal_rounding_is_half_up_not_bankers():
    """量化口径写死 HALF_UP：0.00005 必须进到 0.0001，不能按银行家舍入归零。"""
    assert tdx_price(Decimal("0.00005")) == "0.0001"
