import asyncio
import re
from datetime import UTC, datetime

import httpx

from cross_market.modules.market_data.application.ports import ProviderFailure
from cross_market.modules.market_data.domain.quotes import parse_sina_record, sina_symbol_key

# 新浪要求 Referer；固定官方公开接口，不读取凭据、不跟随跳转。
SINA_HOST = "https://hq.sinajs.cn/"
SINA_REFERER = "https://finance.sina.com.cn/"
MAX_BODY = 256 * 1024


class SinaSource:
    """新浪公开行情备用源；逗号分隔记录，字段布局见 domain.quotes.parse_sina_record。"""

    name = "sina_public"

    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    def symbol_key(self, symbol: str) -> str | None:
        return sina_symbol_key(symbol)

    def parse(self, symbol: str, raw: str) -> dict:
        return parse_sina_record(symbol, raw)

    async def fetch(self, symbols: list[str]) -> tuple[dict[str, str], datetime]:
        if not 1 <= len(symbols) <= 50:
            raise ValueError("单次请求必须包含1至50个代码")
        keys = {}
        for symbol in symbols:
            key = sina_symbol_key(symbol)
            if key is not None:
                keys[key] = key
        # 未验证覆盖的证券不猜测代码，也不为它们发出请求。
        if not keys:
            return {}, datetime.now(UTC)
        url = SINA_HOST + "list=" + ",".join(sorted(keys))
        try:
            async with asyncio.timeout(6):
                async with self.client.stream(
                    "GET",
                    url,
                    headers={"Referer": SINA_REFERER},
                    timeout=httpx.Timeout(6, connect=2),
                    follow_redirects=False,
                ) as response:
                    if response.status_code != 200:
                        raise ProviderFailure(
                            "PROVIDER_RATE_LIMIT"
                            if response.status_code == 429
                            else "PROVIDER_HTTP_ERROR"
                        )
                    payload = bytearray()
                    async for chunk in response.aiter_bytes():
                        payload.extend(chunk)
                        if len(payload) > MAX_BODY:
                            raise ProviderFailure("PROVIDER_BODY_TOO_LARGE")
                    received_at = datetime.now(UTC)
                text = payload.decode("gb18030")
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise ProviderFailure("PROVIDER_TIMEOUT") from exc
        except (httpx.HTTPError, UnicodeError) as exc:
            raise ProviderFailure("PROVIDER_UNAVAILABLE") from exc
        records = {}
        duplicates = set()
        for match in re.finditer(r'var\s+hq_str_([A-Za-z0-9_.]+)="([^"\r\n]*)"\s*;', text):
            key, raw = match.groups()
            if key not in keys:
                continue
            # 与腾讯一致：空记录也参与重复键判定，避免「空 + 有效」被当成单条有效记录。
            if key in records:
                duplicates.add(key)
            records[key] = raw
        for key in duplicates:
            records.pop(key, None)
        return {key: raw for key, raw in records.items() if raw}, received_at
