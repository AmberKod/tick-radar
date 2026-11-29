"""Alpaca Market Data v2 美股 15 分钟历史 K 线适配器。

接口：
- `GET https://data.alpaca.markets/v2/stocks/{symbol}/bars`
- 认证：`APCA-API-KEY-ID` / `APCA-API-SECRET-KEY` 请求头（凭据不进入 URL 与日志）
- 免费档支持 `feed=iex`、`timeframe=15Min`、`adjustment=raw`，可回溯多月盘中 15m 数据。
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from time import monotonic

import httpx

from cross_market.modules.market_data.application.minute_schemas import MinuteBar
from cross_market.modules.market_data.infrastructure.tencent_minute import MinuteSourceFailure

ALPACA_BARS_URL = "https://data.alpaca.markets/v2/stocks/{ticker}/bars"
MAX_BODY = 1024 * 1024
REQUEST_TIMEOUT = 10


def _decimal_text(value: object, *, positive: bool) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("分钟数值格式无效")
    raw = str(value).strip()
    try:
        number = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError("分钟数值格式无效") from exc
    if not number.is_finite():
        raise ValueError("分钟数值非有限数")
    if positive and number <= 0:
        raise ValueError("分钟价格必须大于零")
    if not positive and number < 0:
        raise ValueError("分钟成交量不能为负")
    formatted = format(number.normalize(), "f")
    if "." in formatted:
        formatted = formatted.rstrip("0").rstrip(".")
    return formatted or "0"


def parse_alpaca_bars(payload: bytes) -> list[MinuteBar]:
    """解析 Alpaca v2 `/stocks/{ticker}/bars` 响应并严格校验升序与 OHLC 包络。"""
    try:
        def reject_constant(_value):
            raise ValueError("非标准JSON常量")

        document = json.loads(payload.decode("utf-8"), parse_constant=reject_constant)
        if not isinstance(document, dict):
            raise ValueError("Alpaca 分钟响应结构无效")
        rows = document.get("bars")
        if rows is None:
            return []
        if not isinstance(rows, list) or len(rows) > 1000:
            raise ValueError("Alpaca 分钟条数无效")
        bars: list[MinuteBar] = []
        previous: datetime | None = None
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("Alpaca 分钟项无效")
            raw_ts = row.get("t")
            if not isinstance(raw_ts, str) or not raw_ts:
                raise ValueError("Alpaca 分钟时间缺失")
            ts = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
            if ts.tzinfo is None or ts.utcoffset() is None:
                raise ValueError("Alpaca 分钟时间缺少时区")
            ts_utc = ts.astimezone(UTC)
            if previous is not None and ts_utc <= previous:
                raise ValueError("Alpaca 分钟时间必须严格升序")
            o_text = _decimal_text(row.get("o"), positive=True)
            h_text = _decimal_text(row.get("h"), positive=True)
            l_text = _decimal_text(row.get("l"), positive=True)
            c_text = _decimal_text(row.get("c"), positive=True)
            v_text = _decimal_text(row.get("v"), positive=False)
            o_val, h_val = Decimal(o_text), Decimal(h_text)
            l_val, c_val = Decimal(l_text), Decimal(c_text)
            if not l_val <= min(o_val, c_val) <= max(o_val, c_val) <= h_val:
                raise ValueError("Alpaca 分钟价格包络无效")
            bars.append(
                MinuteBar(
                    timestamp=ts_utc,
                    source_time_raw=raw_ts[:64],
                    open=o_text,
                    high=h_text,
                    low=l_text,
                    close=c_text,
                    volume=v_text,
                )
            )
            previous = ts_utc
        return bars
    except (ValueError, KeyError, TypeError, AttributeError, UnicodeError) as exc:
        raise MinuteSourceFailure from exc


class AlpacaMinuteSource:
    """Alpaca v2 美股 15 分钟历史 K 线数据源。"""

    name = "alpaca_minute_iex"

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        api_key: str,
        api_secret: str,
        feed: str = "iex",
    ):
        self.client = client
        self._api_key = api_key.strip()
        self._api_secret = api_secret.strip()
        self.feed = feed
        self._budget_window = -1
        self._budget_count = 0

    async def fetch(self, ticker: str, *, limit: int = 320) -> list[MinuteBar]:
        if not self._api_key or not self._api_secret:
            raise MinuteSourceFailure
        window = int(monotonic() // 60)
        if self._budget_window != window:
            self._budget_window, self._budget_count = window, 0
        if self._budget_count >= 60:
            raise MinuteSourceFailure
        self._budget_count += 1

        now = datetime.now(UTC)
        # 320 根 15 分钟线约覆盖 12~15 个常规交易日；回溯 45 个自然日足够跨过长假。
        start = (now - timedelta(days=45)).isoformat().replace("+00:00", "Z")
        end = now.isoformat().replace("+00:00", "Z")
        url = ALPACA_BARS_URL.format(ticker=ticker)
        headers = {
            "APCA-API-KEY-ID": self._api_key,
            "APCA-API-SECRET-KEY": self._api_secret,
        }
        params = {
            "timeframe": "15Min",
            "start": start,
            "end": end,
            "limit": str(min(max(limit, 1), 320)),
            "adjustment": "raw",
            "feed": self.feed,
            "sort": "desc",
        }
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with self.client.stream(
                    "GET",
                    url,
                    params=params,
                    headers=headers,
                    timeout=httpx.Timeout(REQUEST_TIMEOUT, connect=4),
                    follow_redirects=False,
                ) as response:
                    if response.status_code != 200:
                        raise MinuteSourceFailure
                    payload = bytearray()
                    async for chunk in response.aiter_bytes():
                        payload.extend(chunk)
                        if len(payload) > MAX_BODY:
                            raise MinuteSourceFailure
        except MinuteSourceFailure:
            raise
        except (TimeoutError, httpx.HTTPError) as exc:
            raise MinuteSourceFailure from exc

        # sort=desc 确保取到最新 N 根，解析前按时间反转为升序。
        try:
            doc = json.loads(bytes(payload).decode("utf-8"))
            if isinstance(doc, dict) and isinstance(doc.get("bars"), list):
                doc["bars"] = list(reversed(doc["bars"]))
                normalized = json.dumps(doc).encode("utf-8")
            else:
                normalized = bytes(payload)
        except (ValueError, UnicodeError) as exc:
            raise MinuteSourceFailure from exc
        return parse_alpaca_bars(normalized)
