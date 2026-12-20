"""Worker 侧标的池实时监控任务（默认每 15 秒扫描一次启用规则）。"""

from __future__ import annotations

from datetime import UTC, datetime

from cross_market.apps.worker.alert_tasks import require_owner, run_periodic
from cross_market.modules.notifications.application.symbol_names import load_symbol_names
from cross_market.modules.symbol_pools.application.monitor import evaluate_pool_rules
from cross_market.modules.symbol_pools.application.quotes import collect_quotes
from cross_market.modules.symbol_pools.application.service import load_enabled_members

TASK_NAME = "symbol_pool_monitor"
SCAN_INTERVAL_SECONDS = 15


async def evaluate_pool_once(
    runtime,
    *,
    session_factory,
    exchange_trends_service=None,
    exchange_trends_binance_service=None,
    quote_service=None,
    spot_service=None,
    candle_service=None,
):
    async with session_factory() as session:
        async with session.begin():
            await require_owner(runtime)
            rule_count, members = await load_enabled_members(session)
            names = await load_symbol_names(session)
            await require_owner(runtime)
    if not rule_count:
        return "idle", 0, 0, "NO_ENABLED_POOL_RULES"
    quotes = await collect_quotes(
        members,
        exchange_trends_bitget=exchange_trends_service,
        exchange_trends_binance=exchange_trends_binance_service,
        quote_service=quote_service,
        spot_service=spot_service,
        names=names,
    )
    async with session_factory() as session:
        async with session.begin():
            await require_owner(runtime)
            result = await evaluate_pool_rules(
                session,
                quotes,
                now=datetime.now(UTC),
                candle_service=candle_service,
            )
            await require_owner(runtime)
    triggered = result["triggered"]
    events = result["events"]
    evaluated = result["evaluated"]
    if events:
        return "success", triggered, 0, "POOL_TRIGGERED"
    if evaluated:
        return "idle", evaluated, 0, "NO_POOL_MATCH"
    return "idle", 0, 0, "NO_ENABLED_POOL_RULES"


async def symbol_pool_monitor(
    runtime,
    *,
    session_factory,
    exchange_trends_service=None,
    exchange_trends_binance_service=None,
    quote_service=None,
    spot_service=None,
    candle_service=None,
):
    async def callback():
        return await evaluate_pool_once(
            runtime,
            session_factory=session_factory,
            exchange_trends_service=exchange_trends_service,
            exchange_trends_binance_service=exchange_trends_binance_service,
            quote_service=quote_service,
            spot_service=spot_service,
            candle_service=candle_service,
        )

    interval = getattr(
        runtime.settings, "symbol_pool_scan_interval_seconds", SCAN_INTERVAL_SECONDS
    )
    await run_periodic(
        runtime,
        name=TASK_NAME,
        interval=interval,
        callback=callback,
        timeout_seconds=20,
    )
