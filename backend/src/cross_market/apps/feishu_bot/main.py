"""飞书交互机器人独立进程入口。

轮询通知渠道页中启用的 `FEISHU_BOT` 渠道，用长连接接收消息与卡片回调；
配置变更（换应用/换密钥/停用）时自动重建连接。单实例部署，避免集群模式随机丢事件。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import signal
import time
from contextlib import AsyncExitStack
from functools import partial

import httpx
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker

from cross_market.modules.exchange_quotes.application.candle_service import ExchangeCandleService
from cross_market.modules.feishu_bot.application.bot import FeishuBotRuntime
from cross_market.modules.feishu_bot.application.tools import BotDataProvider, BotToolExecutor
from cross_market.modules.feishu_bot.infrastructure.feishu_api import FeishuBotApi
from cross_market.modules.feishu_bot.infrastructure.llm import OllamaClient
from cross_market.modules.feishu_bot.interfaces.feishu_ws import FeishuLongConnection
from cross_market.modules.market_calendar.application.service import CalendarService
from cross_market.modules.market_calendar.application.us_session import UsSessionService
from cross_market.modules.market_calendar.infrastructure.finnhub_session import (
    fetch_us_market_status,
)
from cross_market.modules.market_data.application.history import HistoryService
from cross_market.modules.notifications.application.channels_registry import (
    load_feishu_bot_channels,
)
from cross_market.shared.config import Settings
from cross_market.shared.database import create_engine
from cross_market.shared.logging import configure_logging

logger = logging.getLogger(__name__)
RETRY_SECONDS = 30.0


def _channel_signature(channel: dict | None) -> tuple | None:
    if channel is None:
        return None
    secret_hash = hashlib.sha256(str(channel.get("app_secret") or "").encode()).hexdigest()[:16]
    return (
        channel.get("channel_id"),
        channel.get("domain"),
        channel.get("app_id"),
        secret_hash,
    )


class BotSupervisor:
    def __init__(
        self,
        *,
        settings: Settings,
        session_factory,
        redis: Redis,
        http_client: httpx.AsyncClient,
        llm: OllamaClient,
        provider: BotDataProvider,
        tool_executor: BotToolExecutor,
        loop: asyncio.AbstractEventLoop,
    ):
        self.settings = settings
        self.session_factory = session_factory
        self.redis = redis
        self.http_client = http_client
        self.llm = llm
        self.provider = provider
        self.tool_executor = tool_executor
        self.loop = loop
        self._signature: tuple | None = None
        self._connection: FeishuLongConnection | None = None
        self._runtime: FeishuBotRuntime | None = None
        self._retry_after = 0.0

    async def _load_channels(self) -> list[dict]:
        async with self.session_factory() as session:
            return await load_feishu_bot_channels(session, self.settings.system_settings_key_file)

    async def poll_once(self) -> None:
        channels = await self._load_channels()
        desired = channels[0] if channels else None
        if len(channels) > 1:
            logger.warning(
                "",
                extra={
                    "event": "feishu_bot_multiple_channels",
                    "count": len(channels),
                    "using": desired.get("channel_id") if desired else "",
                },
            )
        signature = _channel_signature(desired)
        if signature == self._signature:
            if self._connection is not None and not self._connection.alive:
                error = self._connection.error
                logger.warning(
                    "",
                    extra={
                        "event": "feishu_bot_ws_dead",
                        "error": type(error).__name__ if error is not None else "unknown",
                    },
                )
                await self._teardown()
                self._signature = None
                self._retry_after = time.monotonic() + RETRY_SECONDS
            return
        await self._teardown()
        self._signature = None
        if desired is None:
            logger.info("", extra={"event": "feishu_bot_no_enabled_channel"})
            return
        if time.monotonic() < self._retry_after:
            return
        self._start(desired)
        self._signature = signature

    def _start(self, channel: dict) -> None:
        api = FeishuBotApi(
            domain=str(channel.get("domain") or ""),
            app_id=str(channel.get("app_id") or ""),
            app_secret=str(channel.get("app_secret") or ""),
            client=self.http_client,
        )
        runtime = FeishuBotRuntime(
            channel=channel,
            settings=self.settings,
            redis=self.redis,
            api=api,
            llm=self.llm,
            provider=self.provider,
            tool_executor=self.tool_executor,
        )
        connection = FeishuLongConnection(
            domain=str(channel.get("domain") or ""),
            app_id=str(channel.get("app_id") or ""),
            app_secret=str(channel.get("app_secret") or ""),
            loop=self.loop,
            on_message=runtime.handle_message,
            on_card_action=runtime.handle_card_action,
            name=str(channel.get("name") or channel.get("app_id") or "bot"),
        )
        self._runtime = runtime
        self._connection = connection
        connection.start()
        logger.info(
            "",
            extra={
                "event": "feishu_bot_connected",
                "channel_id": channel.get("channel_id"),
                "app_id": channel.get("app_id"),
            },
        )

    async def _teardown(self) -> None:
        connection, self._connection = self._connection, None
        runtime, self._runtime = self._runtime, None
        if connection is not None:
            await asyncio.to_thread(connection.stop)
            logger.info("", extra={"event": "feishu_bot_disconnected"})
        if runtime is not None:
            await runtime.close()

    async def shutdown(self) -> None:
        await self._teardown()
        self._signature = None


async def run() -> int:
    settings = Settings()
    configure_logging(settings.log_level, service="feishu-bot")
    # 每轮 HTTP 请求的 httpx INFO 日志过于嘈杂，只保留告警。
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if not settings.feishu_bot_enabled:
        logger.info("", extra={"event": "feishu_bot_disabled"})
        return 0

    redis = Redis.from_url(
        settings.redis_url.get_secret_value(),
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=5,
    )
    engine = create_engine(settings)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    # 交易日历：证券时段状态在读取缓存时实时计算（含美东夏令时、A股/港股午休）。
    calendar = CalendarService(settings.calendar_closed_dates)
    await calendar.warmup()
    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()
    previous: dict = {}

    def stop(signum, frame):
        loop.call_soon_threadsafe(stop_event.set)

    try:
        async with AsyncExitStack() as stack:
            stack.push_async_callback(engine.dispose)
            stack.push_async_callback(redis.aclose)
            http_client = await stack.enter_async_context(
                httpx.AsyncClient(
                    timeout=httpx.Timeout(30, connect=5),
                    follow_redirects=False,
                    trust_env=False,
                )
            )
            llm_client = await stack.enter_async_context(
                httpx.AsyncClient(
                    timeout=httpx.Timeout(settings.llm_timeout_seconds, connect=5),
                    follow_redirects=False,
                    trust_env=False,
                )
            )
            provider = BotDataProvider(
                session_factory=session_factory,
                redis=redis,
                calendar=calendar,
                us_session=UsSessionService(
                    partial(
                        fetch_us_market_status,
                        http_client,
                        settings.finnhub_api_key.get_secret_value(),
                    )
                    if settings.finnhub_enabled
                    else None
                ),
                # K 线与形态分析：证券用历史日线（富途优先、腾讯兜底），合约用公开 K 线快照。
                history_service=HistoryService(http_client, settings),
                candle_service=ExchangeCandleService(http_client, redis, settings),
            )
            tool_executor = BotToolExecutor(provider)
            llm = OllamaClient(
                base_url=settings.llm_base_url,
                model=settings.llm_model,
                timeout_seconds=settings.llm_timeout_seconds,
                client=llm_client,
                max_tool_rounds=settings.llm_max_tool_rounds,
            )
            supervisor = BotSupervisor(
                settings=settings,
                session_factory=session_factory,
                redis=redis,
                http_client=http_client,
                llm=llm,
                provider=provider,
                tool_executor=tool_executor,
                loop=loop,
            )
            for sig in (signal.SIGINT, signal.SIGTERM):
                previous[sig] = signal.signal(sig, stop)
            logger.info(
                "",
                extra={
                    "event": "feishu_bot_started",
                    "llm_model": settings.llm_model,
                    "llm_base_url": settings.llm_base_url,
                },
            )
            while not stop_event.is_set():
                try:
                    await supervisor.poll_once()
                except Exception:  # noqa: BLE001 - 单轮失败继续下一轮
                    logger.exception("", extra={"event": "feishu_bot_poll_failed"})
                try:
                    await asyncio.wait_for(
                        stop_event.wait(),
                        timeout=settings.feishu_bot_config_poll_seconds,
                    )
                except TimeoutError:
                    pass
            await supervisor.shutdown()
        return 0
    except Exception:  # noqa: BLE001
        logger.exception("", extra={"event": "feishu_bot_runtime_failed"})
        return 1
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
