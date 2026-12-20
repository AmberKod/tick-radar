"""加密现货公开行情（Binance / Bitget），供标的池实时监控使用。

仅只读公开 ticker，不做交易；结果按标的短缓存 10 秒，避免 15 秒扫描反复打上游。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

BINANCE_SPOT_URL = "https://api.binance.com/api/v3/ticker/24hr"
BITGET_SPOT_URL = "https://api.bitget.com/api/v2/spot/market/tickers"
CACHE_PREFIX = "symbol_pools:spot:"
CACHE_TTL_SECONDS = 10
REQUEST_TIMEOUT = 8.0


@dataclass(slots=True)
class SpotQuote:
    price: Decimal | None = None
    change_24h: Decimal | None = None
    volume_24h: Decimal | None = None
    high_24h: Decimal | None = None
    low_24h: Decimal | None = None


def _dec(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _parse_cache(raw: str | None) -> SpotQuote | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    return SpotQuote(
        price=_dec(data.get("price")),
        change_24h=_dec(data.get("change_24h")),
        volume_24h=_dec(data.get("volume_24h")),
        high_24h=_dec(data.get("high_24h")),
        low_24h=_dec(data.get("low_24h")),
    )


def _dump_cache(quote: SpotQuote) -> str:
    return json.dumps(
        {
            "price": str(quote.price) if quote.price is not None else None,
            "change_24h": str(quote.change_24h) if quote.change_24h is not None else None,
            "volume_24h": str(quote.volume_24h) if quote.volume_24h is not None else None,
            "high_24h": str(quote.high_24h) if quote.high_24h is not None else None,
            "low_24h": str(quote.low_24h) if quote.low_24h is not None else None,
        }
    )


class CryptoSpotService:
    def __init__(self, client, redis=None):
        self.client = client
        self.redis = redis

    async def _read_cache(self, venue: str, symbol: str) -> SpotQuote | None:
        if self.redis is None:
            return None
        try:
            return _parse_cache(await self.redis.get(f"{CACHE_PREFIX}{venue}:{symbol}"))
        except Exception:  # noqa: BLE001 - 缓存故障直接回源
            return None

    async def _write_cache(self, venue: str, symbol: str, quote: SpotQuote) -> None:
        if self.redis is None:
            return
        try:
            await self.redis.set(
                f"{CACHE_PREFIX}{venue}:{symbol}",
                _dump_cache(quote),
                ex=CACHE_TTL_SECONDS,
            )
        except Exception:  # noqa: BLE001
            pass

    async def _fetch_binance(self, symbol: str) -> SpotQuote | None:
        response = await self.client.get(
            BINANCE_SPOT_URL,
            params={"symbol": symbol},
            timeout=REQUEST_TIMEOUT,
        )
        if response.status_code != 200:
            return None
        data = response.json()
        if not isinstance(data, dict) or data.get("code"):
            return None
        return SpotQuote(
            price=_dec(data.get("lastPrice")),
            change_24h=_dec(data.get("priceChangePercent")),
            volume_24h=_dec(data.get("quoteVolume")),
            high_24h=_dec(data.get("highPrice")),
            low_24h=_dec(data.get("lowPrice")),
        )

    async def _fetch_bitget(self, symbol: str) -> SpotQuote | None:
        response = await self.client.get(
            BITGET_SPOT_URL,
            params={"symbol": symbol},
            timeout=REQUEST_TIMEOUT,
        )
        if response.status_code != 200:
            return None
        data = response.json()
        rows = data.get("data") if isinstance(data, dict) else None
        if not isinstance(rows, list) or not rows:
            return None
        row = rows[0]
        ratio = _dec(row.get("change24h"))
        return SpotQuote(
            price=_dec(row.get("lastPr")),
            change_24h=ratio * 100 if ratio is not None else None,
            volume_24h=_dec(row.get("usdtVolume") or row.get("quoteVolume")),
            high_24h=_dec(row.get("high24h")),
            low_24h=_dec(row.get("low24h")),
        )

    async def _fetch_one(self, venue: str, symbol: str) -> SpotQuote | None:
        cached = await self._read_cache(venue, symbol)
        if cached is not None:
            return cached
        try:
            if venue == "BINANCE":
                quote = await self._fetch_binance(symbol)
            elif venue == "BITGET":
                quote = await self._fetch_bitget(symbol)
            else:
                return None
        except Exception:  # noqa: BLE001 - 单个标的失败不阻断整池
            return None
        if quote is not None and quote.price is not None:
            await self._write_cache(venue, symbol, quote)
        return quote

    async def snapshot(self, items: list[tuple[str, str]]) -> dict[str, SpotQuote]:
        """items 为 (venue, symbol) 列表；返回 item_key ``CRYPTO_SPOT:VENUE:SYMBOL`` 映射。"""
        unique = list(dict.fromkeys(items))
        if not unique:
            return {}
        semaphore = asyncio.Semaphore(6)

        async def one(venue: str, symbol: str):
            async with semaphore:
                quote = await self._fetch_one(venue, symbol)
            return f"CRYPTO_SPOT:{venue}:{symbol}", quote

        results = await asyncio.gather(*(one(venue, symbol) for venue, symbol in unique))
        return {key: quote for key, quote in results if quote is not None}
