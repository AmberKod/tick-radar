"""Worker 侧 Bitget 币股永续 WebSocket 实时推流任务（借鉴 TradeOrbit 实测协议与静默重连）。

职责：
1. 仅在 `TR_EXCHANGE_QUOTE_ENABLED=true` 且 `TR_EXCHANGE_QUOTE_WS_ENABLED=true` 时运行。
2. 定期从 `list_exchange_targets` 中筛选 `CX:BITGET:PERP:*` 活跃标的，动态增删订阅。
3. 使用独立 `TR_EXCHANGE_QUOTE_PROXY_URL` 代理连接 `wss://ws.bitget.com/v2/ws/public`；
   每 25s 发送应用层 `"ping"`，超过 45s 无任何消息判 `WS_STALE` 自动重连；
   期间 `exchange_quote_collector`（60s REST）继续作为兜底。
4. 受 Worker 单实例进程锁保护，失锁立即退出；状态写入 `health:worker:task:exchange_ws_collector`。
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from time import monotonic

from cross_market.apps.worker.quote_collector import WRITE_STATUS
from cross_market.modules.exchange_quotes.domain.quotes import parse_cx_symbol
from cross_market.modules.exchange_quotes.infrastructure.bitget_ws import (
    bitget_subscribe_payload,
    bitget_unsubscribe_payload,
    connect_bitget_ws,
    extract_bitget_ticker_records,
)

TASK_KEY = "health:worker:task:exchange_ws_collector"
TARGET_SYNC_SECONDS = 30.0
PING_INTERVAL_SECONDS = 25.0
STALE_SILENCE_SECONDS = 45.0
MIN_PUBLISH_INTERVAL_SECONDS = 0.5
BACKOFF_SECONDS = (2.0, 5.0, 15.0, 30.0, 60.0)


async def _write_status(
    runtime,
    *,
    state: str,
    symbol_count: int,
    error_count: int,
    detail: str,
    started_monotonic: float,
) -> None:
    checked_at = datetime.now(UTC).isoformat()
    payload = {
        "task_name": "exchange_ws_collector",
        "state": state,
        "last_success_at": checked_at if state == "success" else None,
        "checked_at": checked_at,
        "error_count": error_count,
        "symbol_count": symbol_count,
        "duration_ms": round((monotonic() - started_monotonic) * 1000),
        "last_error": detail if state in {"error", "partial"} else None,
        "detail": detail,
    }
    written = await runtime.redis.eval(
        WRITE_STATUS,
        2,
        runtime.settings.worker_lock_key,
        TASK_KEY,
        runtime.owner,
        json.dumps(payload),
        180,
    )
    if not written:
        raise RuntimeError("任务所有权已失效")


async def _list_bitget_targets(session_factory, list_targets, limit: int) -> dict[str, str]:
    """返回 {venue_symbol: CX:BITGET:PERP:venue_symbol}。"""
    async with asyncio.timeout(3):
        async with session_factory() as session:
            symbols = await list_targets(session, limit=limit)
    mapping: dict[str, str] = {}
    for symbol in symbols:
        try:
            venue, product, venue_symbol = parse_cx_symbol(symbol)
        except ValueError:
            continue
        if venue == "BITGET" and product == "PERP" and venue_symbol not in mapping:
            mapping[venue_symbol] = symbol
    return mapping


async def _sync_subscriptions(
    ws,
    desired: dict[str, str],
    subscribed: set[str],
    last_published: dict[str, float],
) -> None:
    desired_keys = set(desired)
    removed = sorted(subscribed - desired_keys)
    if removed:
        await ws.send(bitget_unsubscribe_payload(removed))
        for item in removed:
            subscribed.discard(item)
            last_published.pop(item, None)
    added = sorted(desired_keys - subscribed)
    if added:
        await ws.send(bitget_subscribe_payload(added))
        for item in added:
            subscribed.add(item)


async def exchange_ws_collector(
    runtime,
    *,
    session_factory,
    list_targets,
    exchange_quote_service,
    connector=connect_bitget_ws,
    target_sync_seconds: float = TARGET_SYNC_SECONDS,
    ping_interval_seconds: float = PING_INTERVAL_SECONDS,
    stale_silence_seconds: float = STALE_SILENCE_SECONDS,
    min_publish_interval: float = MIN_PUBLISH_INTERVAL_SECONDS,
):
    settings = runtime.settings
    if not getattr(settings, "exchange_quote_enabled", True) or not getattr(
        settings, "exchange_quote_ws_enabled", True
    ):
        return
    proxy = settings.exchange_quote_proxy_url.get_secret_value().strip() or None
    limit = min(settings.exchange_quote_max_symbols, 50)
    guard = (settings.worker_lock_key, runtime.owner)
    logger = logging.getLogger(__name__)
    backoff_index = 0

    while not runtime.stop_event.is_set():
        started = monotonic()
        try:
            targets = await _list_bitget_targets(session_factory, list_targets, limit)
        except Exception:
            await _write_status(
                runtime,
                state="error",
                symbol_count=0,
                error_count=1,
                detail="TARGET_LOAD_FAILED",
                started_monotonic=started,
            )
            delay = BACKOFF_SECONDS[min(backoff_index, len(BACKOFF_SECONDS) - 1)]
            backoff_index += 1
            try:
                await asyncio.wait_for(runtime.stop_event.wait(), delay)
            except TimeoutError:
                pass
            continue

        if not targets:
            backoff_index = 0
            await _write_status(
                runtime,
                state="idle",
                symbol_count=0,
                error_count=0,
                detail="NO_BITGET_CX_SYMBOLS",
                started_monotonic=started,
            )
            try:
                await asyncio.wait_for(runtime.stop_event.wait(), target_sync_seconds)
            except TimeoutError:
                pass
            continue

        try:
            async with connector(proxy=proxy) as ws:
                backoff_index = 0
                subscribed: set[str] = set()
                last_published: dict[str, float] = {}
                await _sync_subscriptions(ws, targets, subscribed, last_published)
                await _write_status(
                    runtime,
                    state="success",
                    symbol_count=len(subscribed),
                    error_count=0,
                    detail="WS_CONNECTED",
                    started_monotonic=started,
                )
                last_sync = monotonic()
                last_ping = last_sync
                last_activity = last_sync

                while not runtime.stop_event.is_set():
                    now_mono = monotonic()
                    if now_mono - last_activity >= stale_silence_seconds:
                        raise TimeoutError("BITGET_WS_STALE")
                    if now_mono - last_ping >= ping_interval_seconds:
                        await ws.send("ping")
                        last_ping = now_mono

                    wait_budget = max(
                        0.2,
                        min(
                            target_sync_seconds - (now_mono - last_sync),
                            ping_interval_seconds - (now_mono - last_ping),
                            10.0,
                        ),
                    )
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=wait_budget)
                    except TimeoutError:
                        raw = None

                    if raw is not None:
                        last_activity = monotonic()
                        records = extract_bitget_ticker_records(raw)
                        received_at = datetime.now(UTC)
                        now_tick = monotonic()
                        for record in records:
                            inst_id = record.get("instId") or record.get("symbol")
                            if not isinstance(inst_id, str):
                                continue
                            symbol = targets.get(inst_id)
                            if symbol is None:
                                continue
                            if (
                                now_tick - last_published.get(inst_id, -float("inf"))
                                < min_publish_interval
                            ):
                                continue
                            written = await exchange_quote_service.publish_bitget_ws_ticker(
                                symbol,
                                record,
                                received_at=received_at,
                                publication_guard=guard,
                            )
                            if written is not None:
                                last_published[inst_id] = now_tick

                    if monotonic() - last_sync >= target_sync_seconds:
                        loop_started = monotonic()
                        targets = await _list_bitget_targets(session_factory, list_targets, limit)
                        if not targets:
                            await _sync_subscriptions(ws, {}, subscribed, last_published)
                            break
                        await _sync_subscriptions(ws, targets, subscribed, last_published)
                        await _write_status(
                            runtime,
                            state="success",
                            symbol_count=len(subscribed),
                            error_count=0,
                            detail="WS_STREAMING",
                            started_monotonic=loop_started,
                        )
                        last_sync = monotonic()
        except asyncio.CancelledError:
            raise
        except RuntimeError:
            raise
        except Exception:
            logger.warning("", extra={"event": "exchange_ws_disconnected"})
            await _write_status(
                runtime,
                state="error",
                symbol_count=len(targets),
                error_count=1,
                detail="WS_DISCONNECTED",
                started_monotonic=started,
            )
            delay = BACKOFF_SECONDS[min(backoff_index, len(BACKOFF_SECONDS) - 1)]
            backoff_index += 1
            try:
                await asyncio.wait_for(runtime.stop_event.wait(), delay)
            except TimeoutError:
                pass
