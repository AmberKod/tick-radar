"""富途 OpenAPI 历史 K 线适配器。

端点 `GET /api/v1.0/quote/{symbol}/history-kline`，日 K 用 `ktype=2`，复权用
`autype`（0 不复权 / 1 前复权 / 2 后复权）。单次最多 370 根，要更多靠 `next_time`
游标往前翻页——**翻页不额外占用历史额度**，额度按标的 7 天去重，所以「一个标的翻
五页补五年」只算 1 个额度，比反复拉最新划算得多。

两个与腾讯源不同的口径：

1. 富途按**升序**返回且带 `volume_precision`，成交量可能被放大 `10^n` 倍，必须还原；
2. 分钟 K 的 `end` 是「该日 00:00，不含该日」，日 K 的 `end` 含结束日。本适配器只做
   日 K（`ktype=2`），因此沿用「含结束日」语义，与 `TencentHistorySource` 一致。
"""

import asyncio
import json
import re
from datetime import date
from decimal import Decimal

import httpx

from cross_market.modules.market_data.application.history_schemas import HistoryBar
from cross_market.modules.market_data.domain.quotes import positive_json_decimal
from cross_market.modules.market_data.infrastructure.futu_token import FutuTokenStore

BASE_URL = "https://webapi.futunn.com/api/v1.0/quote"
KTYPE_DAY = 2
MAX_BARS_PER_PAGE = 370
MAX_BODY = 512 * 1024
REQUEST_TIMEOUT = 10
AUTYPE = {"raw": 0, "qfq": 1, "hfq": 2}


class FutuHistoryFailure(Exception):
    """历史数据不可用；带稳定错误码，便于上层区分降级原因。"""

    def __init__(self, code: str = "FUTU_HISTORY_UNAVAILABLE"):
        super().__init__(code)
        self.code = code


def futu_code_from_provider(provider: str) -> str | None:
    """把腾讯风格的 provider（`sh600519`）转成富途代码（`SH.600519`）。

    刻意**不剥美股交易所后缀**（`.OQ`/`.N`/`.A`）：`BRK.A` 这类合法代码与 AMEX 后缀
    `.A` 无法从字符串区分，猜错会把伯克希尔查成别的东西。`HistoryService` 传入的是
    无后缀 provider，所以正常路径不受影响；真收到带后缀的形式，就让它返回一个富途会
    拒绝的代码，由上层降级到腾讯，而不是映射到一个可能错误的标的。
    """
    if len(provider) < 3:
        return None
    head, ticker = provider[:2], provider[2:]
    if head in {"sh", "sz", "bj"}:
        return f"{head.upper()}.{ticker}"
    if head == "hk":
        return f"HK.{ticker}"
    if head == "us":
        return f"US.{ticker}"
    return None


def _bar_date(value) -> date:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError("历史日期格式无效")
    text = str(value)
    if not re.fullmatch(r"[0-9]{8}", text):
        raise ValueError("历史日期格式无效")
    return date(int(text[:4]), int(text[4:6]), int(text[6:8]))


def _volume_text(value, precision: int) -> str:
    """富途的 volume 已放大 `10^precision` 倍，需还原成真实成交量。"""
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError("历史成交量无效")
    if precision <= 0:
        return str(value)
    return format(Decimal(value).scaleb(-precision).normalize(), "f")


def parse_futu_bars(
    rows, limit: int, *, end: date | None = None, volume_precision: int = 0
) -> list[HistoryBar]:
    """校验并转换 K 线；任何一条不合格就整批失败，不返回半截数据。"""
    if not isinstance(rows, list) or len(rows) > limit:
        raise FutuHistoryFailure("FUTU_HISTORY_INVALID")
    bars: list[HistoryBar] = []
    previous: date | None = None
    try:
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("历史记录结构无效")
            day = _bar_date(row.get("date"))
            if previous is not None and day <= previous:
                raise ValueError("历史日期顺序无效")
            if end is not None and day > end:
                raise ValueError("供应商未遵循历史截止日期")
            opening, open_text = positive_json_decimal(row.get("open"))
            closing, close_text = positive_json_decimal(row.get("close"))
            high, high_text = positive_json_decimal(row.get("high"))
            low, low_text = positive_json_decimal(row.get("low"))
            if low > min(opening, closing) or high < max(opening, closing):
                raise ValueError("历史高低价无效")
            bars.append(
                HistoryBar(
                    date=day,
                    open=open_text,
                    high=high_text,
                    low=low_text,
                    close=close_text,
                    volume=_volume_text(row.get("volume"), volume_precision),
                )
            )
            previous = day
    except ValueError as exc:
        raise FutuHistoryFailure("FUTU_HISTORY_INVALID") from exc
    return bars


class FutuHistorySource:
    """日 K 适配器；接口与 `TencentHistorySource.fetch` 保持一致，便于上层替换。"""

    def __init__(self, client: httpx.AsyncClient, tokens: FutuTokenStore):
        self.client = client
        self.tokens = tokens

    async def _get_page(self, token: str, code: str, params: dict) -> tuple[int, bytes]:
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with self.client.stream(
                    "GET",
                    f"{BASE_URL}/{code}/history-kline",
                    params=params,
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=httpx.Timeout(REQUEST_TIMEOUT, connect=4),
                    follow_redirects=False,
                ) as response:
                    if response.status_code != 200:
                        return response.status_code, b""
                    payload = bytearray()
                    async for chunk in response.aiter_bytes():
                        payload.extend(chunk)
                        if len(payload) > MAX_BODY:
                            raise FutuHistoryFailure("FUTU_HISTORY_TOO_LARGE")
                    return 200, bytes(payload)
        except FutuHistoryFailure:
            raise
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise FutuHistoryFailure("FUTU_HISTORY_TIMEOUT") from exc
        except httpx.HTTPError as exc:
            raise FutuHistoryFailure("FUTU_HISTORY_UNAVAILABLE") from exc

    async def _request(self, code: str, params: dict) -> dict:
        token = await self.tokens.token()
        if not token:
            raise FutuHistoryFailure("FUTU_HISTORY_AUTH")
        status, body = await self._get_page(token, code, params)
        if status in {401, 403}:
            refreshed = await self.tokens.refresh()
            if refreshed and refreshed != token:
                status, body = await self._get_page(refreshed, code, params)
        if status == 429:
            raise FutuHistoryFailure("FUTU_HISTORY_RATE_LIMIT")
        if status != 200:
            code = "FUTU_HISTORY_AUTH" if status in {401, 403} else "FUTU_HISTORY_HTTP"
            raise FutuHistoryFailure(code)
        try:
            envelope = json.loads(body)
        except ValueError as exc:
            raise FutuHistoryFailure("FUTU_HISTORY_INVALID") from exc
        if not isinstance(envelope, dict):
            raise FutuHistoryFailure("FUTU_HISTORY_INVALID")
        ret_code = envelope.get("ret_code")
        if str(ret_code) != "0":
            # -12 是历史额度用尽，-9 是权限不足：都降级，但错误码要能区分。
            if ret_code == -12:
                raise FutuHistoryFailure("FUTU_HISTORY_QUOTA_EXCEEDED")
            if ret_code == -9:
                raise FutuHistoryFailure("FUTU_HISTORY_PERMISSION_DENIED")
            raise FutuHistoryFailure("FUTU_HISTORY_BUSINESS_ERROR")
        data = envelope.get("data")
        if not isinstance(data, dict):
            raise FutuHistoryFailure("FUTU_HISTORY_INVALID")
        return data

    async def fetch(
        self, provider: str, adjustment: str, limit: int, *, end: date
    ) -> list[HistoryBar]:
        code = futu_code_from_provider(provider)
        autype = AUTYPE.get(adjustment)
        if code is None or autype is None:
            raise FutuHistoryFailure("FUTU_HISTORY_UNSUPPORTED")
        collected: list[dict] = []
        seen: set[int] = set()
        next_time = 0
        volume_precision = 0
        while len(collected) < limit:
            want = min(limit - len(collected), MAX_BARS_PER_PAGE)
            params = {"ktype": KTYPE_DAY, "autype": autype, "num": want}
            if next_time:
                params["next_time"] = next_time
            else:
                params["end"] = end.isoformat()
            data = await self._request(code, params)
            rows = data.get("kline_list")
            if not isinstance(rows, list) or not rows:
                break
            precision = data.get("volume_precision")
            if isinstance(precision, int) and not isinstance(precision, bool) and precision > 0:
                volume_precision = precision
            fresh = [row for row in rows if isinstance(row, dict) and row.get("date") not in seen]
            # 翻页游标是「本页最早时间减 1 秒」，正常不会重叠；万一重叠就停下，
            # 避免用同一批数据把循环撑满。
            if not fresh:
                break
            for row in fresh:
                seen.add(row.get("date"))
            collected = fresh + collected
            if len(collected) >= limit:
                break
            cursor = data.get("next_time")
            if not isinstance(cursor, int) or isinstance(cursor, bool) or cursor <= 0:
                break
            next_time = cursor
        if not collected:
            raise FutuHistoryFailure("FUTU_HISTORY_EMPTY")
        return parse_futu_bars(
            collected[-limit:], limit, end=end, volume_precision=volume_precision
        )
