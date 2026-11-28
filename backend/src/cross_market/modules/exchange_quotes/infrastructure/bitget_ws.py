"""Bitget v2 公共 WebSocket 客户端（USDT-FUTURES ticker 频道，借鉴 TradeOrbit 实测协议）。

协议：
- 地址：`wss://ws.bitget.com/v2/ws/public`
- 订阅：`{"op":"subscribe","args":[{"instType":"USDT-FUTURES","channel":"ticker","instId":...}]}`
- 退订：`{"op":"unsubscribe","args":[...]}`
- 应用层心跳：客户端周期发纯文本 `"ping"`，服务端回 `"pong"`。
"""

from __future__ import annotations

import json

BITGET_PUBLIC_WS_URL = "wss://ws.bitget.com/v2/ws/public"


def bitget_subscribe_payload(venue_symbols: list[str]) -> str:
    return json.dumps(
        {
            "op": "subscribe",
            "args": [
                {"instType": "USDT-FUTURES", "channel": "ticker", "instId": item}
                for item in venue_symbols
            ],
        }
    )


def bitget_unsubscribe_payload(venue_symbols: list[str]) -> str:
    return json.dumps(
        {
            "op": "unsubscribe",
            "args": [
                {"instType": "USDT-FUTURES", "channel": "ticker", "instId": item}
                for item in venue_symbols
            ],
        }
    )


def extract_bitget_ticker_records(raw_message: str | bytes) -> list[dict]:
    """解析 Bitget WS 文本帧，仅返回 ticker 频道的 data 列表；忽略 pong/订阅回执。"""
    if isinstance(raw_message, bytes):
        try:
            text = raw_message.decode("utf-8")
        except UnicodeError:
            return []
    else:
        text = raw_message
    if text == "pong" or not text.startswith("{"):
        return []
    try:
        payload = json.loads(text)
    except ValueError:
        return []
    if not isinstance(payload, dict):
        return []
    arg = payload.get("arg")
    if not isinstance(arg, dict) or arg.get("channel") != "ticker":
        return []
    data = payload.get("data")
    if not isinstance(data, list):
        return []
    return [row for row in data if isinstance(row, dict)]


def connect_bitget_ws(*, proxy: str | None = None):
    """创建 Bitget 公共 WS 连接；关闭默认环境变量代理继承，仅走显式代理配置。"""
    import websockets

    return websockets.connect(
        BITGET_PUBLIC_WS_URL,
        proxy=proxy or None,
        open_timeout=15,
        ping_interval=None,  # Bitget 使用应用层文本 "ping"/"pong"
        close_timeout=5,
        max_size=256 * 1024,
    )
