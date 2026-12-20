import asyncio
import logging
import signal
from contextlib import AsyncExitStack
from functools import partial

import httpx
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker

from cross_market.apps.worker.exchange_quote_collector import list_exchange_targets
from cross_market.apps.worker.runtime import WorkerRuntime
from cross_market.apps.worker.task_registry import registered_tasks
from cross_market.modules.exchange_account.application.service import (
    ExchangeAccountService,
)
from cross_market.modules.exchange_quotes.application.candle_service import (
    ExchangeCandleService,
)
from cross_market.modules.exchange_quotes.application.service import ExchangeQuoteService
from cross_market.modules.exchange_trends.application.service import (
    ExchangeTrendsService,
)
from cross_market.modules.market_calendar.application.service import CalendarService
from cross_market.modules.market_calendar.application.us_session import UsSessionService
from cross_market.modules.market_calendar.infrastructure.finnhub_session import (
    fetch_us_market_status,
)
from cross_market.shared.config import Settings
from cross_market.shared.database import create_engine
from cross_market.shared.logging import configure_logging

_alert_collection_offset = 0


async def list_collection_targets(session, limit=50, *, advance_rotation: bool = True) -> list[str]:
    from cross_market.modules.alerts.application.service import list_quote_targets as alert_targets
    from cross_market.modules.portfolio.application.summary import (
        list_quote_targets as portfolio_targets,
    )
    from cross_market.modules.watchlist.application.service import (
        list_quote_targets as watchlist_targets,
    )

    if not 1 <= limit <= 50:
        raise ValueError("报价目标数量必须在1至50之间")
    holdings = await portfolio_targets(session, limit=limit)
    watchlist = await watchlist_targets(session, limit=limit)
    # 股票采集槽位仅覆盖 EQUITY；CX 标的由独立 exchange_quote_collector 按独立预算处理。
    alerts = list(dict.fromkeys(await alert_targets(session, limit=200, asset_class="EQUITY")))
    primary = list(dict.fromkeys([*holdings, *watchlist]))
    combined = list(dict.fromkeys([*primary, *alerts]))
    if len(combined) <= limit:
        return combined
    # 按最终保留的主目标计算候选，持仓尾部的规则也参与轮转。
    global _alert_collection_offset
    slots = min(10, limit, len(alerts))
    retained = primary[: limit - slots]
    candidates = [symbol for symbol in alerts if symbol not in retained]
    if not candidates:
        return primary[:limit]
    start = _alert_collection_offset % len(candidates)
    rotated = candidates[start:] + candidates[:start]
    if advance_rotation:
        _alert_collection_offset = (start + slots) % len(candidates)
    return list(dict.fromkeys([*retained, *rotated[:slots], *primary]))[:limit]


async def run() -> int:
    settings = Settings()
    configure_logging(settings.log_level, service="worker")
    redis = Redis.from_url(
        settings.redis_url.get_secret_value(),
        decode_responses=True,
        socket_connect_timeout=settings.probe_timeout_seconds,
        socket_timeout=settings.probe_timeout_seconds,
    )
    runtime = WorkerRuntime(redis, settings)
    resources = AsyncExitStack()
    resources.push_async_callback(redis.aclose)
    loop = asyncio.get_running_loop()
    previous = {}

    def stop(signum, frame):
        loop.call_soon_threadsafe(runtime.stop_event.set)

    try:
        calendar = CalendarService(settings.calendar_closed_dates)
        await calendar.warmup()
        from cross_market.modules.indicators.application.minute import MinuteIndicatorService
        from cross_market.modules.indicators.application.service import IndicatorService
        from cross_market.modules.market_data.application.history import HistoryService
        from cross_market.modules.market_data.application.minute import MinuteHistoryService
        from cross_market.modules.market_data.application.service import QuoteService

        engine = create_engine(settings)
        resources.push_async_callback(engine.dispose)
        client = await resources.enter_async_context(
            httpx.AsyncClient(timeout=5, follow_redirects=False, trust_env=False)
        )
        # 仅配置了 Finnhub Key 时才创建独立 Finnhub client，腾讯/新浪始终直连。
        finnhub_client = None
        if getattr(settings, "finnhub_enabled", False):
            finnhub_proxy = settings.finnhub_proxy_url.get_secret_value()
            finnhub_client = await resources.enter_async_context(
                httpx.AsyncClient(
                    timeout=httpx.Timeout(10, connect=4),
                    follow_redirects=False,
                    trust_env=False,
                    proxy=finnhub_proxy or None,
                )
            )
        alpaca_client = None
        if getattr(settings, "alpaca_enabled", False):
            alpaca_proxy = settings.alpaca_proxy_url.get_secret_value()
            alpaca_client = await resources.enter_async_context(
                httpx.AsyncClient(
                    timeout=httpx.Timeout(12, connect=4),
                    follow_redirects=False,
                    trust_env=False,
                    proxy=alpaca_proxy or None,
                )
            )
        # CX 专用 HTTP client：仅本观察域使用代理，腾讯/新浪主备链路始终直连。
        exchange_proxy = settings.exchange_quote_proxy_url.get_secret_value()
        exchange_client = await resources.enter_async_context(
            httpx.AsyncClient(
                timeout=httpx.Timeout(20, connect=10),
                trust_env=False,
                proxy=exchange_proxy or None,
            )
        )
        # 美股时段探针：只在 Finnhub 可用时启用；不可用时日历照旧，状态回到 UNKNOWN。
        us_session = UsSessionService(
            partial(
                fetch_us_market_status,
                finnhub_client,
                settings.finnhub_api_key.get_secret_value(),
            )
            if finnhub_client is not None
            else None
        )
        history_service = HistoryService(client, settings)
        indicator_service = IndicatorService(history_service)
        minute_history_service = MinuteHistoryService(
            client, settings, alpaca_client=alpaca_client, calendar=calendar
        )
        minute_indicator_service = MinuteIndicatorService(minute_history_service)
        from cross_market.modules.notifications.infrastructure.channels import ChannelSender
        from cross_market.modules.symbol_pools.infrastructure.spot_quotes import (
            CryptoSpotService,
        )

        channel_sender = await resources.enter_async_context(ChannelSender(settings))
        symbol_pool_spot_service = CryptoSpotService(exchange_client, redis)
        session_factory = async_sessionmaker(engine, expire_on_commit=False)
        runtime.tasks = registered_tasks(
            session_factory=session_factory,
            list_targets=list_collection_targets,
            quote_service=QuoteService(
                client=client,
                redis=redis,
                settings=settings,
                calendar=calendar,
                finnhub_client=finnhub_client,
                us_session=us_session,
            ),
            exchange_list_targets=list_exchange_targets,
            exchange_quote_service=ExchangeQuoteService(
                client=exchange_client, redis=redis, settings=settings
            ),
            exchange_account_service=ExchangeAccountService(
                exchange_client,
                redis,
                settings,
                session_factory,
                settings.system_settings_key_file,
            ),
            exchange_account_binance_service=ExchangeAccountService(
                exchange_client,
                redis,
                settings,
                session_factory,
                settings.system_settings_key_file,
                venue="BINANCE",
            ),
            exchange_trends_service=ExchangeTrendsService(
                exchange_client, redis, settings
            ),
            exchange_trends_binance_service=ExchangeTrendsService(
                exchange_client, redis, settings, venue="BINANCE"
            ),
            exchange_candle_service=ExchangeCandleService(
                exchange_client, redis, settings
            ),
            indicator_service=indicator_service,
            minute_indicator_service=minute_indicator_service,
            settings=settings,
            calendar=calendar,
            channel_sender=channel_sender,
            symbol_pool_spot_service=symbol_pool_spot_service,
        )
        # signal.signal 同时兼容 Windows 和 Unix 主线程入口。
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.signal(sig, stop)
        return await runtime.run()
    except Exception:
        logging.getLogger(__name__).error("", extra={"event": "worker_runtime_failed"})
        return 1
    finally:
        try:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
        finally:
            await resources.aclose()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
