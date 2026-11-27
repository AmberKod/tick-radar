"""Finnhub 美股 WebSocket 实时推流客户端。

协议（https://finnhub.io/docs/api/websocket-trades）：
- 连接：`wss://ws.finnhub.io?token=<API_KEY>`（不记录任何含 token 的 URL）
- 订阅：`{"type":"subscribe","symbol":"AAPL"}`
- 退订：`{"type":"unsubscribe","symbol":"AAPL"}`
- 推送：`{"type":"trade","data":[{"p":229.5,"s":"AAPL","t":1732700000000,"v":100}, ...]}`
- 心跳：`{"type":"ping"}`

注意：单个免费 API Key 仅允许 1 条并发连接、最多 50 个订阅标的。
"""

from __future__ import annotations

import json
from dataclasses import dataclass

FINNHUB_WS_BASE_URL = "wss://ws.finnhub.io"
MAX_WS_SYMBOLS = 50


@dataclass(frozen=True, slots=True)
class FinnhubTradeTick:
    ticker: str
    price: float | int | str
    trade_ms: int | float


def build_ws_url(api_key: str) -> str:
    cleaned = api_key.strip()
    if not cleaned:
        raise ValueError("Finnhub API Key 不能为空")
    return f"{FINNHUB_WS_BASE_URL}?token={cleaned}"


def subscribe_payload(ticker: str) -> str:
    return json.dumps({"type": "subscribe", "symbol": ticker})


def unsubscribe_payload(ticker: str) -> str:
    return json.dumps({"type": "unsubscribe", "symbol": ticker})


def extract_latest_trades(raw_message: str | bytes) -> list[FinnhubTradeTick]:
    """解析 Finnhub WS 帧，按 ticker 合并同一帧内多笔成交，只保留最新价。"""
    if isinstance(raw_message, bytes):
        try:
            text = raw_message.decode("utf-8")
        except UnicodeError:
            return []
    else:
        text = raw_message
    try:
        payload = json.loads(text)
    except ValueError:
        return []
    if not isinstance(payload, dict) or payload.get("type") != "trade":
        return []
    items = payload.get("data")
    if not isinstance(items, list):
        return []
    latest: dict[str, FinnhubTradeTick] = {}
    for entry in items:
        if not isinstance(entry, dict):
            continue
        ticker = entry.get("s")
        price = entry.get("p")
        trade_ms = entry.get("t")
        if (
            not isinstance(ticker, str)
            or not ticker
            or isinstance(price, bool)
            or not isinstance(price, (int, float, str))
            or isinstance(trade_ms, bool)
            or not isinstance(trade_ms, (int, float))
        ):
            continue
        prev = latest.get(ticker)
        if prev is None or float(trade_ms) >= float(prev.trade_ms):
            latest[ticker] = FinnhubTradeTick(ticker=ticker, price=price, trade_ms=trade_ms)
    return list(latest.values())


def connect_finnhub_ws(api_key: str, *, proxy: str | None = None):
    """创建 websockets 异步上下文连接；默认关闭环境变量代理继承以避免意外走错出口。"""
    import websockets

    return websockets.connect(
        build_ws_url(api_key),
        proxy=proxy or None,
        open_timeout=15,
        ping_interval=20,
        ping_timeout=20,
        close_timeout=5,
        max_size=256 * 1024,
    )
