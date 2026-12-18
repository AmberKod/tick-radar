"""Bitget 公开合约行情只读适配器（全量 ticker 与 1H K 线锚点）。

仅调用两个公开 GET 端点，不需要 API Key，也不包含任何交易/账户接口：
- `GET /api/v2/mix/market/tickers?productType=USDT-FUTURES`
- `GET /api/v2/mix/market/candles?symbol=...&productType=USDT-FUTURES&granularity=1H&limit=200`

全量 ticker 响应体明显大于单标的报价，因此独立设置 2 MiB 体积上限；超时与错误码
沿用加密观察域的稳定错误码语义，不向上层透出上游原文。
"""

import asyncio
import json
from datetime import UTC, datetime

import httpx

from cross_market.modules.exchange_trends.domain.trends import (
    TrendRecordError,
    parse_bitget_futures_tickers,
    parse_bitget_hourly_candles,
)

BITGET_HOST = "https://api.bitget.com"
TICKERS_PATH = "/api/v2/mix/market/tickers"
CANDLES_PATH = "/api/v2/mix/market/candles"
PRODUCT_TYPE = "USDT-FUTURES"
MAX_BODY = 2 * 1024 * 1024
REQUEST_TIMEOUT = 15
ANCHOR_CANDLE_LIMIT = "200"


class ExchangeTrendsFailure(RuntimeError):
    """公开接口请求失败；只保留稳定错误码，不携带上游原文。"""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class BitgetPublicTrendSource:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def _get(
        self, path: str, params: dict[str, str]
    ) -> tuple[object, datetime]:
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with self.client.stream(
                    "GET",
                    BITGET_HOST + path,
                    params=params,
                    timeout=httpx.Timeout(REQUEST_TIMEOUT, connect=10),
                    follow_redirects=False,
                ) as response:
                    if response.status_code == 429:
                        raise ExchangeTrendsFailure("PROVIDER_RATE_LIMIT")
                    if response.status_code == 451:
                        raise ExchangeTrendsFailure("LOCATION_RESTRICTED")
                    if response.status_code != 200:
                        raise ExchangeTrendsFailure("PROVIDER_HTTP_ERROR")
                    payload = bytearray()
                    async for chunk in response.aiter_bytes():
                        payload.extend(chunk)
                        if len(payload) > MAX_BODY:
                            raise ExchangeTrendsFailure("PROVIDER_BODY_TOO_LARGE")
                    received_at = datetime.now(UTC)
                text = bytes(payload).decode("utf-8")
        except ExchangeTrendsFailure:
            raise
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise ExchangeTrendsFailure("PROVIDER_TIMEOUT") from exc
        except (httpx.HTTPError, UnicodeError) as exc:
            raise ExchangeTrendsFailure("PROVIDER_UNAVAILABLE") from exc
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            raise ExchangeTrendsFailure("INVALID_PROVIDER_RECORD") from exc
        if not isinstance(parsed, (dict, list)):
            raise ExchangeTrendsFailure("INVALID_PROVIDER_RECORD")
        return parsed, received_at

    async def fetch_tickers(self) -> tuple[list[dict], datetime]:
        payload, received_at = await self._get(TICKERS_PATH, {"productType": PRODUCT_TYPE})
        try:
            return parse_bitget_futures_tickers(payload), received_at
        except TrendRecordError as exc:
            raise ExchangeTrendsFailure(exc.code) from exc

    async def fetch_hourly_candles(self, symbol: str) -> tuple[list[dict], datetime]:
        payload, received_at = await self._get(
            CANDLES_PATH,
            {
                "symbol": symbol,
                "productType": PRODUCT_TYPE,
                "granularity": "1H",
                "limit": ANCHOR_CANDLE_LIMIT,
            },
        )
        try:
            return parse_bitget_hourly_candles(payload), received_at
        except TrendRecordError as exc:
            raise ExchangeTrendsFailure(exc.code) from exc
