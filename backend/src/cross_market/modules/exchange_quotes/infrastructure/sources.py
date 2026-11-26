"""加密平台公开行情 REST 适配器（只读，首期 REST 优先）。

只依据 2026-11-25 一手响应（见 ADR-023「接口实测」）确定端点与字段：
- 币安 USDⓈ-M `fapi/v1/ticker/price`：单标的最新价 + 服务器毫秒时点。
- Bitget USDT-FUTURES `v2/mix/market/ticker`：完整 ticker。
- 代币化现货（SPOT）挂牌位置与符号形态未实测，禁止猜测端点，直接返回
  `ENDPOINT_UNVERIFIED`，不发出任何请求。

已知地域限制：币安 `24hr` / `fundingRate` / `premiumIndex` 在当前出口被
Eligibility 拒绝，因此本适配器不请求这些端点，也不绕过限制；字段缺口由
`field_availability` 矩阵披露，绝不补零或跨场所拼接。

本机 httpx 采集链路尚未验收，本模块不得据此推断真实链路可用性。
"""

import asyncio
import json
from datetime import UTC, datetime

import httpx

from cross_market.modules.exchange_quotes.domain.quotes import (
    ExchangeRecordError,
    parse_binance_ticker_price,
    parse_bitget_ticker,
)

BINANCE_HOST = "https://fapi.binance.com"
BITGET_HOST = "https://api.bitget.com"
MAX_BODY = 64 * 1024
# 经代理出口实测响应 5-7 秒、connect 偶发 >6 秒，总超时放宽到 15 / connect 10；
# 租约 TTL 必须大于本值，防同一标的并发双刷新（见 cache.LEASE_SECONDS）。
REQUEST_TIMEOUT = 15


class ExchangeSourceFailure(Exception):
    """供应商请求失败；只保留稳定错误码，不携带上游原文或凭据。"""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


async def _get_json(
    client: httpx.AsyncClient, url: str, params: dict[str, str]
) -> tuple[dict, datetime]:
    """发起只读 GET 并解析 JSON 对象；限流/超时/体积/编码各自映射稳定错误码。"""
    try:
        async with asyncio.timeout(REQUEST_TIMEOUT):
            async with client.stream(
                "GET",
                url,
                params=params,
                timeout=httpx.Timeout(REQUEST_TIMEOUT, connect=10),
                follow_redirects=False,
            ) as response:
                if response.status_code == 429:
                    raise ExchangeSourceFailure("PROVIDER_RATE_LIMIT")
                if response.status_code == 451:
                    # 法律/地域限制不是瞬时网络错误；终止本次请求，不试其他出口。
                    raise ExchangeSourceFailure("LOCATION_RESTRICTED")
                if response.status_code != 200:
                    raise ExchangeSourceFailure("PROVIDER_HTTP_ERROR")
                payload = bytearray()
                async for chunk in response.aiter_bytes():
                    payload.extend(chunk)
                    if len(payload) > MAX_BODY:
                        raise ExchangeSourceFailure("PROVIDER_BODY_TOO_LARGE")
                received_at = datetime.now(UTC)
            text = bytes(payload).decode("utf-8")
    except ExchangeSourceFailure:
        raise
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise ExchangeSourceFailure("PROVIDER_TIMEOUT") from exc
    except (httpx.HTTPError, UnicodeError) as exc:
        raise ExchangeSourceFailure("PROVIDER_UNAVAILABLE") from exc
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise ExchangeSourceFailure("INVALID_PROVIDER_RECORD") from exc
    if not isinstance(parsed, dict):
        raise ExchangeSourceFailure("INVALID_PROVIDER_RECORD")
    return parsed, received_at


class BinanceTickerPriceSource:
    """币安 USDⓈ-M 永续最新价；只使用实测可用端点。"""

    venue = "BINANCE"

    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def fetch(self, product: str, venue_symbol: str) -> tuple[dict, datetime]:
        if product != "PERP":
            raise ExchangeSourceFailure("ENDPOINT_UNVERIFIED")
        payload, received_at = await _get_json(
            self.client,
            BINANCE_HOST + "/fapi/v1/ticker/price",
            {"symbol": venue_symbol},
        )
        try:
            return parse_binance_ticker_price(venue_symbol, payload), received_at
        except ExchangeRecordError as exc:
            raise ExchangeSourceFailure(exc.code) from exc


class BitgetTickerSource:
    """Bitget USDT-FUTURES 永续 ticker；实测字段齐全且不受当前地域限制。"""

    venue = "BITGET"

    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def fetch(self, product: str, venue_symbol: str) -> tuple[dict, datetime]:
        if product != "PERP":
            raise ExchangeSourceFailure("ENDPOINT_UNVERIFIED")
        payload, received_at = await _get_json(
            self.client,
            BITGET_HOST + "/api/v2/mix/market/ticker",
            {"symbol": venue_symbol, "productType": "USDT-FUTURES"},
        )
        try:
            return parse_bitget_ticker(venue_symbol, payload), received_at
        except ExchangeRecordError as exc:
            raise ExchangeSourceFailure(exc.code) from exc
