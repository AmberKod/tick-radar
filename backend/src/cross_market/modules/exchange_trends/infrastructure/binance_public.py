"""币安 USDⓈ-M 公开合约行情只读适配器（全量 ticker、资金费率与 1H K 线锚点）。

仅调用公开 GET 端点，不需要 API Key，也不包含任何交易/账户接口：
- `GET /fapi/v1/exchangeInfo`（目录，筛选 USDT 保证金、交易中的 PERPETUAL 与 TRADIFI_PERPETUAL）
- `GET /fapi/v1/ticker/24hr`（全量 24 小时行情，按目录过滤）
- `GET /fapi/v1/premiumIndex`（全量标记价、指数价与最新资金费率）
- `GET /fapi/v1/klines`（仅后台建立 1 小时/7 天锚点，interval=1h）

币安公开接口不提供全量持仓量 OI 端点（仅单标的），因此 OI 字段保持 None，不逐标的请求、不补数。
错误码语义与 Bitget 适配器保持一致，不向上层透出上游原文。
"""

import asyncio
import json
from datetime import UTC, datetime

import httpx

from cross_market.modules.exchange_trends.domain.trends import (
    TrendRecordError,
    parse_binance_exchange_symbols,
    parse_binance_hourly_candles,
    parse_binance_premium_index,
    parse_binance_tickers,
)
from cross_market.modules.exchange_trends.infrastructure.bitget_public import (
    ExchangeTrendsFailure,
)

BINANCE_HOST = "https://fapi.binance.com"
EXCHANGE_INFO_PATH = "/fapi/v1/exchangeInfo"
TICKERS_PATH = "/fapi/v1/ticker/24hr"
PREMIUM_PATH = "/fapi/v1/premiumIndex"
KLINES_PATH = "/fapi/v1/klines"
# exchangeInfo 约 1.2 MiB，全量 ticker 约 300 KiB，统一放宽到 4 MiB。
MAX_BODY = 4 * 1024 * 1024
REQUEST_TIMEOUT = 15
ANCHOR_CANDLE_LIMIT = "200"


class BinancePublicTrendSource:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def _get(
        self, path: str, params: dict[str, str] | None = None
    ) -> tuple[object, datetime]:
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with self.client.stream(
                    "GET",
                    BINANCE_HOST + path,
                    params=params or None,
                    timeout=httpx.Timeout(REQUEST_TIMEOUT, connect=10),
                    follow_redirects=False,
                ) as response:
                    if response.status_code in (418, 429):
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

    async def fetch_symbols(self) -> tuple[dict[str, str], datetime]:
        payload, received_at = await self._get(EXCHANGE_INFO_PATH)
        try:
            return parse_binance_exchange_symbols(payload), received_at
        except TrendRecordError as exc:
            raise ExchangeTrendsFailure(exc.code) from exc

    async def fetch_tickers(
        self, symbols: dict[str, str]
    ) -> tuple[list[dict], datetime]:
        (tickers_payload, tickers_at), (premium_payload, premium_at) = await asyncio.gather(
            self._get(TICKERS_PATH), self._get(PREMIUM_PATH)
        )
        try:
            premium = parse_binance_premium_index(premium_payload, symbols=symbols)
            tickers = parse_binance_tickers(tickers_payload, symbols, premium)
        except TrendRecordError as exc:
            raise ExchangeTrendsFailure(exc.code) from exc
        return tickers, max(tickers_at, premium_at)

    async def fetch_hourly_candles(self, symbol: str) -> tuple[list[dict], datetime]:
        payload, received_at = await self._get(
            KLINES_PATH,
            {"symbol": symbol, "interval": "1h", "limit": ANCHOR_CANDLE_LIMIT},
        )
        try:
            return parse_binance_hourly_candles(payload), received_at
        except TrendRecordError as exc:
            raise ExchangeTrendsFailure(exc.code) from exc
