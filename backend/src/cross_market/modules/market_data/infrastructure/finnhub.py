"""Finnhub 美股 REST 实时报价适配器。

仅服务于 `US:*` 标的，使用 `X-Finnhub-Token` 请求头传递凭据（避免 Key 进入 URL 与日志）。
响应格式为 `{"c": 现价, "pc": 昨收, "t": UTC秒时间戳, ...}`；无记录/未覆盖标的返回 `c=0, t=0`，
交由领域解析层判无效，由 QuoteService 自动按标的降级到腾讯→新浪。
"""

import asyncio
from datetime import UTC, datetime

import httpx

from cross_market.modules.market_data.application.ports import ProviderFailure
from cross_market.modules.market_data.domain.quotes import (
    finnhub_symbol_key,
    parse_finnhub_quote,
)

FINNHUB_QUOTE_URL = "https://finnhub.io/api/v1/quote"
MAX_BODY = 32 * 1024
# 经代理访问海外源时给予适度并发与超时上限，同时避免触发 Finnhub 30 req/s 瞬时限流。
MAX_CONCURRENCY = 5
REQUEST_TIMEOUT = 8


class FinnhubRestSource:
    """Finnhub REST `/api/v1/quote` 适配器；实现与 TencentSource/SinaSource 相同的源契约。"""

    name = "finnhub_rest"

    def __init__(self, client: httpx.AsyncClient, api_key: str):
        self.client = client
        self._api_key = api_key.strip()

    def symbol_key(self, symbol: str) -> str | None:
        return finnhub_symbol_key(symbol)

    def parse(self, symbol: str, raw: str) -> dict:
        return parse_finnhub_quote(symbol, raw)

    async def _fetch_one(self, ticker: str, semaphore: asyncio.Semaphore) -> tuple[str, str]:
        async with semaphore:
            try:
                async with asyncio.timeout(REQUEST_TIMEOUT):
                    async with self.client.stream(
                        "GET",
                        FINNHUB_QUOTE_URL,
                        params={"symbol": ticker},
                        headers={"X-Finnhub-Token": self._api_key},
                        timeout=httpx.Timeout(REQUEST_TIMEOUT, connect=4),
                        follow_redirects=False,
                    ) as response:
                        if response.status_code == 429:
                            raise ProviderFailure("PROVIDER_RATE_LIMIT")
                        if response.status_code in {401, 403}:
                            raise ProviderFailure("PROVIDER_AUTH_FAILED")
                        if response.status_code != 200:
                            raise ProviderFailure("PROVIDER_HTTP_ERROR")
                        payload = bytearray()
                        async for chunk in response.aiter_bytes():
                            payload.extend(chunk)
                            if len(payload) > MAX_BODY:
                                raise ProviderFailure("PROVIDER_BODY_TOO_LARGE")
                text = bytes(payload).decode("utf-8")
                return ticker, text
            except ProviderFailure:
                raise
            except (TimeoutError, httpx.TimeoutException) as exc:
                raise ProviderFailure("PROVIDER_TIMEOUT") from exc
            except (httpx.HTTPError, UnicodeError) as exc:
                raise ProviderFailure("PROVIDER_UNAVAILABLE") from exc

    async def fetch(self, symbols: list[str]) -> tuple[dict[str, str], datetime]:
        if not 1 <= len(symbols) <= 50:
            raise ValueError("单次请求必须包含1至50个代码")
        if not self._api_key:
            raise ProviderFailure("PROVIDER_AUTH_FAILED")
        tickers = list(
            dict.fromkeys(k for s in symbols if (k := finnhub_symbol_key(s)) is not None)
        )
        if not tickers:
            return {}, datetime.now(UTC)

        semaphore = asyncio.Semaphore(MAX_CONCURRENCY)
        results = await asyncio.gather(
            *(self._fetch_one(ticker, semaphore) for ticker in tickers),
            return_exceptions=True,
        )
        received_at = datetime.now(UTC)
        records: dict[str, str] = {}
        first_failure: ProviderFailure | None = None
        for item in results:
            if isinstance(item, ProviderFailure):
                if first_failure is None:
                    first_failure = item
                continue
            if isinstance(item, BaseException):
                if first_failure is None:
                    first_failure = ProviderFailure("PROVIDER_UNAVAILABLE")
                continue
            ticker, raw = item
            records[ticker] = raw

        # 若全部失败，抛出首个错误码以便上层记录原因并触发整体降级；
        # 若部分成功，返回已取到的记录，缺失标的由 QuoteService 按标的降级。
        if not records and first_failure is not None:
            raise first_failure
        return records, received_at
