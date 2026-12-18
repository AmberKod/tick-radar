"""Worker 侧 Bitget / 币安合约账户只读持仓定时采集任务。

职责：
1. 仅在 `TR_EXCHANGE_ACCOUNT_ENABLED=true` 时运行；凭据每轮由服务层从系统设置页读取，
   保存/停用后无需重启 Worker。
2. 固定间隔强制刷新两所持仓、账户摘要（币安另含现货余额），写入各自独立的 Redis
   缓存键供前端只读展示；单所失败不影响另一所。
3. 未配置凭据时该所保持 idle；鉴权/网络失败记录稳定错误码，不写入任何凭据或上游原文。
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
        updated = (
            "BINANCE_ACCOUNT_UPDATED" if response.venue == "BINANCE" else "BITGET_ACCOUNT_UPDATED"
        )
        return "success", len(response.positions), 0, updated
    if response.error.code == "NOT_CONFIGURED":
        return "idle", 0, 0, "NOT_CONFIGURED"
    if response.error.code == "OBSERVATION_DISABLED":
        return "disabled", 0, 0, "OBSERVATION_DISABLED"
    return "error", 0, 1, response.error.code


async def collect_all_accounts_once(
    exchange_account_service, exchange_account_binance_service=None
):
    """同时采集 Bitget 与币安账户并聚合状态；未注入币安服务时保持单所语义。"""
    if exchange_account_binance_service is None:
        return await collect_account_once(exchange_account_service)
    results = [
        await collect_account_once(exchange_account_service),
        await collect_account_once(exchange_account_binance_service),
    ]
    states = [item[0] for item in results]
    if all(state == "disabled" for state in states):
        return "disabled", 0, 0, "OBSERVATION_DISABLED"
    errors = [item for item in results if item[0] == "error"]
    if errors:
        # 任一所在已有旧快照时鉴权/网络失败都算错误，优先暴露失败原因。
        error_count = sum(item[2] for item in errors)
        return "error", 0, error_count, errors[0][3]
    successes = [item for item in results if item[0] == "success"]
    if not successes:
        return "idle", 0, 0, "NOT_CONFIGURED"
    if len(successes) < len(results):
        return "partial", sum(item[1] for item in successes), 0, successes[0][3]
    return "success", sum(item[1] for item in successes), 0, "ACCOUNTS_UPDATED"


async def exchange_account_collector(
    runtime, *, exchange_account_service, exchange_account_binance_service=None
):
    settings = runtime.settings
    if not getattr(settings, "exchange_account_enabled", True):
        return
    interval = getattr(settings, "exchange_account_refresh_interval_seconds", 60)
    round_timeout = max(25, min(interval, 120))
    while not runtime.stop_event.is_set():
        started = monotonic()
        try:
            async with asyncio.timeout(round_timeout):
                state, count, errors, code = await collect_all_accounts_once(
                    exchange_account_service, exchange_account_binance_service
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
