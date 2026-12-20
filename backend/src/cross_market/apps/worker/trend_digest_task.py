"""Worker 侧定时趋势播报调度任务（每 15 秒扫描一次到期槽位）。"""

from __future__ import annotations

from datetime import UTC, datetime

from cross_market.apps.worker.alert_tasks import require_owner, run_periodic
from cross_market.modules.notifications.application.trend_digest import (
    DigestServices,
    run_due_trend_digests,
)

TASK_NAME = "trend_digest_dispatcher"
SCAN_INTERVAL_SECONDS = 15


async def dispatch_trend_digests_once(
    runtime,
    *,
    session_factory,
    services: DigestServices,
):
    async with session_factory() as session:
        async with session.begin():
            await require_owner(runtime)
            result = await run_due_trend_digests(session, services, now=datetime.now(UTC))
            await require_owner(runtime)
    enqueued = result["enqueued"]
    enabled = result["enabled"]
    if enabled == 0:
        return "idle", 0, 0, "NO_ENABLED_DIGESTS"
    if enqueued > 0:
        return "success", enqueued, 0, "DIGEST_ENQUEUED"
    return "idle", enabled, 0, "NO_DUE_DIGESTS"


async def trend_digest_dispatcher(
    runtime,
    *,
    session_factory,
    exchange_account_service=None,
    exchange_account_binance_service=None,
    exchange_trends_service=None,
    exchange_trends_binance_service=None,
    quote_service=None,
    exchange_candle_service=None,
):
    services = DigestServices(
        exchange_account_bitget=exchange_account_service,
        exchange_account_binance=exchange_account_binance_service,
        exchange_trends_bitget=exchange_trends_service,
        exchange_trends_binance=exchange_trends_binance_service,
        quote_service=quote_service,
        candle_service=exchange_candle_service,
        redis=runtime.redis,
    )

    async def callback():
        return await dispatch_trend_digests_once(
            runtime, session_factory=session_factory, services=services
        )

    await run_periodic(
        runtime,
        name=TASK_NAME,
        interval=SCAN_INTERVAL_SECONDS,
        callback=callback,
        timeout_seconds=15,
    )
