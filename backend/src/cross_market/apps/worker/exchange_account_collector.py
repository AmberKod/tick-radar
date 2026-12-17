"""Worker 侧 Bitget 合约账户只读持仓定时采集任务。

职责：
1. 仅在 `TR_EXCHANGE_ACCOUNT_ENABLED=true` 时运行；凭据每轮由服务层从系统设置页读取，
   保存/停用后无需重启 Worker。
2. 固定间隔强制刷新持仓与 USDT 账户摘要，写入独立 Redis 缓存键供前端只读展示。
3. 未配置凭据时保持 idle；鉴权/网络失败记录稳定错误码，不写入任何凭据或上游原文。
4. 状态写入 `health:worker:task:exchange_account_collector`，受 Worker 单实例锁保护。
"""

from __future__ import annotations

import asyncio
from time import monotonic

from cross_market.apps.worker.status import task_key, write_status

TASK_NAME = "exchange_account_collector"
TASK_KEY = task_key(TASK_NAME)


async def collect_account_once(exchange_account_service):
    """返回 (state, symbol_count, error_count, detail_code)。"""
    response = await exchange_account_service.get_positions(refresh=True)
    if response.error is None:
        return "success", len(response.positions), 0, "BITGET_ACCOUNT_UPDATED"
    if response.error.code == "NOT_CONFIGURED":
        return "idle", 0, 0, "NOT_CONFIGURED"
    if response.error.code == "OBSERVATION_DISABLED":
        return "disabled", 0, 0, "OBSERVATION_DISABLED"
    return "error", 0, 1, response.error.code


async def exchange_account_collector(runtime, *, exchange_account_service):
    settings = runtime.settings
    if not getattr(settings, "exchange_account_enabled", True):
        return
    interval = getattr(settings, "exchange_account_refresh_interval_seconds", 60)
    round_timeout = max(25, min(interval, 120))
    while not runtime.stop_event.is_set():
        started = monotonic()
        try:
            async with asyncio.timeout(round_timeout):
                state, count, errors, code = await collect_account_once(
                    exchange_account_service
                )
        except TimeoutError:
            state, count, errors, code = "error", 0, 1, "ACCOUNT_COLLECTION_TIMEOUT"
        except Exception:  # noqa: BLE001 - 异常细节可能含网络/配置信息，只记录稳定错误码
            state, count, errors, code = "error", 0, 1, "ACCOUNT_COLLECTION_FAILED"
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
        try:
            await asyncio.wait_for(runtime.stop_event.wait(), interval)
        except TimeoutError:
            pass
