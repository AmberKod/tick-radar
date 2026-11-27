"""Worker 侧 Finnhub 美股 WebSocket 实时推流任务。

职责：
1. 仅在配置了 `TR_FINNHUB_API_KEY` 且 `TR_FINNHUB_WS_ENABLED=true` 时注册运行。
2. 定期从统一目标清单中筛选 `US:*` 标的（上限 50，受 Finnhub 免费版单连接上限约束）。
3. 维护单条 WebSocket 长连接，动态增量 subscribe / unsubscribe，将每笔最新成交价节流合并
   写入共享 Redis 报价缓存并发布 `market:quote.updated`（前端 SSE 秒级收到）。
4. 受 Worker 实例所有权保护（失锁立即退出），状态写入 `health:worker:task:finnhub_ws_collector`。
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from time import monotonic

from cross_market.apps.worker.quote_collector import WRITE_STATUS
from cross_market.modules.market_data.domain.quotes import finnhub_symbol_key
from cross_market.modules.market_data.infrastructure.finnhub_ws import (
    MAX_WS_SYMBOLS,
    connect_finnhub_ws,
    extract_latest_trades,
    subscribe_payload,
    unsubscribe_payload,
)

TASK_KEY = "health:worker:task:finnhub_ws_collector"
TARGET_SYNC_SECONDS = 30.0
# 单标的写入 Redis/SSE 最小节流间隔，避免高流动性美股逐笔轰炸 Redis 与前端重绘。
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
        "task_name": "finnhub_ws_collector",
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


async def _list_us_targets(session_factory, list_targets, limit: int) -> dict[str, str]:
    """返回 {Finnhub ticker: 内部 symbol}，最多 MAX_WS_SYMBOLS 条。"""
    cap = min(limit, MAX_WS_SYMBOLS)
    async with asyncio.timeout(3):
        async with session_factory() as session:
            symbols = await list_targets(session, limit=cap)
    mapping: dict[str, str] = {}
    for symbol in symbols:
        ticker = finnhub_symbol_key(symbol)
        if ticker is not None and ticker not in mapping:
            mapping[ticker] = symbol
            if len(mapping) >= cap:
                break
    return mapping


async def _sync_subscriptions(
    ws,
    desired: dict[str, str],
    subscribed: set[str],
    last_published: dict[str, float],
) -> None:
    desired_tickers = set(desired)
    for removed in sorted(subscribed - desired_tickers):
        await ws.send(unsubscribe_payload(removed))
        subscribed.discard(removed)
        last_published.pop(removed, None)
    for added in sorted(desired_tickers - subscribed):
        await ws.send(subscribe_payload(added))
        subscribed.add(added)


async def finnhub_ws_collector(
    runtime,
    *,
    session_factory,
    list_targets,
    quote_service,
    connector=connect_finnhub_ws,
    target_sync_seconds: float = TARGET_SYNC_SECONDS,
    min_publish_interval: float = MIN_PUBLISH_INTERVAL_SECONDS,
):
    settings = runtime.settings
    api_key = settings.finnhub_api_key.get_secret_value().strip()
    if not api_key or not settings.finnhub_ws_enabled:
        return
    proxy = settings.finnhub_proxy_url.get_secret_value().strip() or None
    limit = min(settings.quote_max_symbols, MAX_WS_SYMBOLS)
    guard = (settings.worker_lock_key, runtime.owner)
    logger = logging.getLogger(__name__)
    backoff_index = 0

    while not runtime.stop_event.is_set():
        started = monotonic()
        try:
            targets = await _list_us_targets(session_factory, list_targets, limit)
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
            try:
                await asyncio.wait_for(runtime.stop_event.wait(), delay)
            except TimeoutError:
                pass
            backoff_index += 1
            continue

        if not targets:
            backoff_index = 0
            await _write_status(
                runtime,
                state="idle",
                symbol_count=0,
                error_count=0,
                detail="NO_US_SYMBOLS",
                started_monotonic=started,
            )
            try:
                await asyncio.wait_for(runtime.stop_event.wait(), target_sync_seconds)
            except TimeoutError:
                pass
            continue

        try:
            async with connector(api_key, proxy=proxy) as ws:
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

                while not runtime.stop_event.is_set():
                    now_mono = monotonic()
                    wait_budget = max(0.2, target_sync_seconds - (now_mono - last_sync))
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=min(wait_budget, 10.0))
                    except TimeoutError:
                        raw = None

                    if raw is not None:
                        ticks = extract_latest_trades(raw)
                        received_at = datetime.now(UTC)
                        now_tick = monotonic()
                        for tick in ticks:
                            symbol = targets.get(tick.ticker)
                            if symbol is None:
                                continue
                            if (
                                now_tick - last_published.get(tick.ticker, -float("inf"))
                                < min_publish_interval
                            ):
                                continue
                            try:
                                published = await quote_service.publish_finnhub_trade(
                                    symbol,
                                    tick.price,
                                    tick.trade_ms,
                                    received_at=received_at,
                                    publication_guard=guard,
                                )
                            except ValueError:
                                continue
                            if published is not None:
                                last_published[tick.ticker] = now_tick

                    if monotonic() - last_sync >= target_sync_seconds:
                        loop_started = monotonic()
                        targets = await _list_us_targets(session_factory, list_targets, limit)
                        if not targets:
                            # 所有美股标的均已移除，主动关闭连接回到 idle。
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
            # 失锁必须向上传播以触发 Worker 停止。
            raise
        except Exception:
            # 不记录异常原文，避免 ws URL 中的 token 泄漏到日志或 Redis。
            logger.warning("", extra={"event": "finnhub_ws_disconnected"})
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
