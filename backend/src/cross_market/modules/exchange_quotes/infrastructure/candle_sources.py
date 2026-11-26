"""加密平台公开 K 线 REST 适配器（只读、按需快照）。

端点与周期参数均来自 2026-11-25 7890 出口一手实测：
- 币安 USDⓈ-M `fapi/v1/klines`（返回数组），`1m/5m/15m/1h/1d` 全 200；
- Bitget USDT-FUTURES `v2/mix/market/candles`（返回对象），
  `1m/5m/15m/1H/1D` 成功，小写 `1h/1d` 返回 400171，故按场所映射。

与报价适配器共用超时/体积预算与错误码，但响应体可能是数组，故单独解析；
SPOT 挂牌端点未实测，直接拒绝且不发出请求。
"""

import asyncio
import json
from datetime import UTC, datetime

import httpx

from cross_market.modules.exchange_quotes.domain.candles import (
    interval_parameter,
    parse_binance_klines,
    parse_bitget_candles,
)
from cross_market.modules.exchange_quotes.domain.quotes import ExchangeRecordError
from cross_market.modules.exchange_quotes.infrastructure.sources import (
    BINANCE_HOST,
    BITGET_HOST,
    MAX_BODY,
    REQUEST_TIMEOUT,
    ExchangeSourceFailure,
)


async def _get_payload(
    client: httpx.AsyncClient, url: str, params: dict[str, str]
) -> tuple[object, datetime]:
    """只读 GET；允许数组或对象响应，错误码与报价适配器一致。"""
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
                    # 法律/地域限制：只明确披露，不重试或改用其他场所数据补数。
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
    if not isinstance(parsed, (dict, list)):
        raise ExchangeSourceFailure("INVALID_PROVIDER_RECORD")
    return parsed, received_at


class BinanceKlineSource:
    venue = "BINANCE"

    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def fetch(
        self, product: str, venue_symbol: str, interval: str, limit: int
    ) -> tuple[list[dict], datetime]:
        if product != "PERP":
            raise ExchangeSourceFailure("ENDPOINT_UNVERIFIED")
        payload, received_at = await _get_payload(
            self.client,
            BINANCE_HOST + "/fapi/v1/klines",
            {
                "symbol": venue_symbol,
                "interval": interval_parameter(self.venue, interval),
                "limit": str(limit),
            },
        )
        try:
            return parse_binance_klines(payload, limit), received_at
        except ExchangeRecordError as exc:
            raise ExchangeSourceFailure(exc.code) from exc


class BitgetCandleSource:
    venue = "BITGET"

    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def fetch(
        self, product: str, venue_symbol: str, interval: str, limit: int
    ) -> tuple[list[dict], datetime]:
        if product != "PERP":
            raise ExchangeSourceFailure("ENDPOINT_UNVERIFIED")
        payload, received_at = await _get_payload(
            self.client,
            BITGET_HOST + "/api/v2/mix/market/candles",
            {
                "symbol": venue_symbol,
                "productType": "USDT-FUTURES",
                "granularity": interval_parameter(self.venue, interval),
                "limit": str(limit),
            },
        )
        try:
            return parse_bitget_candles(payload, limit), received_at
        except ExchangeRecordError as exc:
            raise ExchangeSourceFailure(exc.code) from exc
