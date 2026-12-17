import asyncio
from datetime import UTC, datetime
from time import monotonic

from cross_market.apps.worker.status import write_status


class OwnerLost(RuntimeError):
    pass


async def require_owner(runtime):
    if (
        runtime.stop_event.is_set()
        or await runtime.redis.get(runtime.settings.worker_lock_key) != runtime.owner
    ):
        raise OwnerLost("任务所有权已失效")


async def evaluate_once(
    runtime,
    *,
    session_factory,
    quote_service=None,
    exchange_quote_service=None,
    indicator_service=None,
    minute_indicator_service=None,
):
    import sys

    from cross_market.modules.alerts.application.evaluation import evaluate_rules
    from cross_market.modules.alerts.application.service import list_quote_targets
    from cross_market.modules.alerts.application.smart_indicators import fetch_indicator_snapshot

    service_mod = sys.modules.get("cross_market.modules.alerts.application.service")
    list_indicator_targets = getattr(service_mod, "list_indicator_targets", None)

    async with session_factory() as session:
        async with session.begin():
            await require_owner(runtime)
            symbols = await list_quote_targets(session, limit=200)
            indicator_targets = (
                await list_indicator_targets(session, limit=200)
                if list_indicator_targets is not None
                else []
            )
            await require_owner(runtime)
    # 快照等待期间不持有数据库事务，也不调用供应商；按 CX 前缀分流读取独立缓存键空间。
    symbols = list(dict.fromkeys(symbols))[:200]
    equity_symbols = [symbol for symbol in symbols if not symbol.startswith("CX:")]
    cx_symbols = [symbol for symbol in symbols if symbol.startswith("CX:")]
    quotes = []
    if quote_service is not None:
        for start in range(0, len(equity_symbols), 50):
            response = await quote_service.snapshot(equity_symbols[start : start + 50])
            quotes.extend(response.quotes)
    if exchange_quote_service is not None and cx_symbols:
        for start in range(0, len(cx_symbols), 50):
            response = await exchange_quote_service.snapshot(cx_symbols[start : start + 50])
            quotes.extend(response.quotes)
    # 在事务外按规则拉取并按 (symbol, timeframe, params) 复用指标快照。
    indicator_snapshots = {}
    if indicator_targets and (
        indicator_service is not None or minute_indicator_service is not None
    ):
        ind_cache: dict = {}
        for rule_id, symbol, rule_type, rule_config in indicator_targets:
            indicator_snapshots[rule_id] = await fetch_indicator_snapshot(
                symbol,
                rule_type,
                rule_config,
                indicator_service=indicator_service,
                minute_indicator_service=minute_indicator_service,
                cache=ind_cache,
            )
    stale_seconds = getattr(exchange_quote_service, "stale_seconds", 180)
    async with session_factory() as session:
        async with session.begin():
            await require_owner(runtime)
            kwargs: dict = {}
            if exchange_quote_service is not None:
                kwargs["exchange_stale_seconds"] = stale_seconds
            if indicator_snapshots:
                kwargs["indicator_snapshots"] = indicator_snapshots
            result = await evaluate_rules(session, quotes, datetime.now(UTC), **kwargs)
            await require_owner(runtime)
    evaluated, skipped = result["evaluated"], result["skipped"]
    return (
        "partial" if skipped else "success" if evaluated else "idle",
        evaluated,
        skipped,
        "RULES_SKIPPED" if skipped else "RULES_EVALUATED" if evaluated else "NO_ENABLED_RULES",
    )


async def dispatch_once(runtime, *, session_factory):
    from cross_market.modules.notifications.application.service import dispatch_pending

    async with session_factory() as session:
        async with session.begin():
            await require_owner(runtime)
            result = await dispatch_pending(
                session,
                limit=50,
                channels=getattr(
                    runtime,
                    "notification_channels",
                    getattr(runtime.settings, "notification_channels", ()),
                ),
            )
            await require_owner(runtime)
    sent, failed, pending = result["sent"], result["failed"], result["pending"]
    return (
        "partial" if failed or pending else "success" if sent else "idle",
        sent,
        failed,
        "DELIVERY_INCOMPLETE" if failed or pending else "DELIVERED" if sent else "NO_PENDING",
    )


async def dispatch_channels_once(runtime, *, session_factory, sender, channels):
    """每个外部渠道每轮最多投递一条，各自独占事务并发执行，以控制各渠道的发送频率。"""
    from cross_market.modules.notifications.application.service import dispatch_channel_one

    async def one(channel):
        async with session_factory() as session:
            async with session.begin():
                await require_owner(runtime)
                outcome = await dispatch_channel_one(session, channel, sender.send)
                # 失锁时回滚本条记录；消息若已发出，新实例会再发一次。
                await require_owner(runtime)
        return outcome

    outcomes = await asyncio.gather(*(one(channel) for channel in channels), return_exceptions=True)
    for outcome in outcomes:
        if isinstance(outcome, OwnerLost):
            raise outcome
    for outcome in outcomes:
        if isinstance(outcome, BaseException):
            raise outcome
    sent = sum(outcome == "sent" for outcome in outcomes)
    failed = sum(outcome == "failed" for outcome in outcomes)
    return (
        "partial" if failed else "success" if sent else "idle",
        sent,
        failed,
        "DELIVERY_INCOMPLETE" if failed else "DELIVERED" if sent else "NO_PENDING",
    )


async def run_periodic(runtime, *, name, interval, callback):
    while not runtime.stop_event.is_set():
        started = monotonic()
        try:
            async with asyncio.timeout(10):
                await require_owner(runtime)
                state, count, errors, code = await callback()
        except OwnerLost:
            raise
        except TimeoutError:
            state, count, errors, code = "error", 0, 1, "TASK_TIMEOUT"
        except Exception:
            state, count, errors, code = "error", 0, 1, "TASK_FAILED"
        if not await write_status(
            runtime,
            task_name=name,
            state=state,
            symbol_count=count,
            error_count=errors,
            detail=code,
            started_monotonic=started,
            ttl_seconds=max(interval * 4, 120),
        ):
            raise OwnerLost("任务所有权已失效")
        try:
            await asyncio.wait_for(runtime.stop_event.wait(), interval)
        except TimeoutError:
            pass


async def alert_engine(
    runtime,
    *,
    session_factory,
    quote_service=None,
    exchange_quote_service=None,
    indicator_service=None,
    minute_indicator_service=None,
):
    async def callback():
        return await evaluate_once(
            runtime,
            session_factory=session_factory,
            quote_service=quote_service,
            exchange_quote_service=exchange_quote_service,
            indicator_service=indicator_service,
            minute_indicator_service=minute_indicator_service,
        )

    await run_periodic(
        runtime,
        name="alert_engine",
        interval=getattr(runtime.settings, "alert_scan_interval_seconds", 5),
        callback=callback,
    )


async def refresh_email_channel(runtime, *, session_factory, sender):
    from cross_market.modules.system.application.mail_settings import get_email_settings

    async with session_factory() as session:
        email = await get_email_settings(
            session,
            getattr(runtime.settings, "system_settings_key_file", "/var/lib/tick-radar-keys/system-settings.key"),
            include_password=True,
        )
    sender.email_config = None
    channels = tuple(getattr(runtime.settings, "notification_channels", ()))
    if email:
        email["to_addresses"] = [
            address.strip() for address in email["to_addresses"].split(",") if address.strip()
        ]
        sender.email_config = email
        channels = (*channels, "EMAIL")
    runtime.notification_channels = channels


async def notification_dispatcher(runtime, *, session_factory, sender=None):
    async def callback():
        if sender is not None:
            await refresh_email_channel(runtime, session_factory=session_factory, sender=sender)
        return await dispatch_once(runtime, session_factory=session_factory)

    await run_periodic(
        runtime,
        name="notification_dispatcher",
        interval=getattr(runtime.settings, "notification_dispatch_interval_seconds", 2),
        callback=callback,
    )


async def notification_channel_dispatcher(runtime, *, session_factory, sender):
    async def callback():
        await refresh_email_channel(runtime, session_factory=session_factory, sender=sender)
        channels = tuple(runtime.notification_channels)
        return await dispatch_channels_once(
            runtime, session_factory=session_factory, sender=sender, channels=channels
        )

    await run_periodic(
        runtime,
        name="notification_channel_dispatcher",
        interval=getattr(runtime.settings, "notification_dispatch_interval_seconds", 2),
        callback=callback,
    )
