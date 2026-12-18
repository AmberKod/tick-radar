"""Worker 侧 Bitget 全量 USDT 永续合约趋势定时采集任务。

职责：
1. 固定间隔强制刷新全量 ticker 快照（单次公开请求），写入独立 Redis 缓存；
2. 首次运行或锚点缺失时，在后台用 1H K 线补齐 1 小时/7 天变化锚点，
   补齐进度不阻塞 ticker 刷新，失败标的按重试间隔再补；
3. 状态写入 `health:worker:task:exchange_trends_collector`，受 Worker 单实例锁保护。
"""

from __future__ import annotations

import asyncio
from time import monotonic

from cross_market.apps.worker.status import task_key, write_status

TASK_NAME = "exchange_trends_collector"
TASK_KEY = task_key(TASK_NAME)
BOOTSTRAP_RETRY_SECONDS = 300


async def collect_trends_once(exchange_trends_service):
    """返回 (state, symbol_count, error_count, detail_code)。"""
    response = await exchange_trends_service.get_trends(refresh=True)
    if response.error is None:
        return "success", len(response.contracts), 0, "BITGET_TRENDS_UPDATED"
    if response.error.code == "OBSERVATION_DISABLED":
        return "disabled", 0, 0, "OBSERVATION_DISABLED"
    return "error", 0, 1, response.error.code


async def exchange_trends_collector(runtime, *, exchange_trends_service):
    settings = runtime.settings
    if not getattr(settings, "exchange_trends_enabled", True):
        return
    interval = getattr(settings, "exchange_trends_refresh_interval_seconds", 60)
    round_timeout = max(25, min(interval, 120))
    bootstrap_task: asyncio.Task | None = None
    last_bootstrap = 0.0
    try:
        while not runtime.stop_event.is_set():
            started = monotonic()
            try:
                async with asyncio.timeout(round_timeout):
                    state, count, errors, code = await collect_trends_once(
                        exchange_trends_service
                    )
            except TimeoutError:
                state, count, errors, code = "error", 0, 1, "TRENDS_COLLECTION_TIMEOUT"
            except Exception:  # noqa: BLE001 - 异常细节可能含网络信息，只记录稳定错误码
                state, count, errors, code = "error", 0, 1, "TRENDS_COLLECTION_FAILED"
            if state == "disabled":
                return
            if not await write_status(
                runtime,
                task_name=TASK_NAME,
                state=state,
                symbol_count=count,
                error_count=errors,
                detail=code,
                started_monotonic=started,
                ttl_seconds=max(interval * 4, 180),
            ):
                raise RuntimeError("任务所有权已失效")
            if bootstrap_task is not None and bootstrap_task.done():
                bootstrap_task = None
            if bootstrap_task is None and monotonic() - last_bootstrap >= BOOTSTRAP_RETRY_SECONDS:
                try:
                    pending = await exchange_trends_service.pending_anchor_count()
                except Exception:  # noqa: BLE001 - 锚点检查失败不阻断 ticker 刷新
                    pending = 0
                if pending > 0:
                    last_bootstrap = monotonic()
                    bootstrap_task = asyncio.create_task(
                        exchange_trends_service.bootstrap_anchors()
                    )
            try:
                await asyncio.wait_for(runtime.stop_event.wait(), interval)
            except TimeoutError:
                pass
    finally:
        if bootstrap_task is not None and not bootstrap_task.done():
            bootstrap_task.cancel()
            try:
                await bootstrap_task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001 - 关闭阶段忽略后台补齐异常
                pass
