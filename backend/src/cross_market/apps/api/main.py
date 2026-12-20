from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker

from cross_market.apps.api.bootstrap import register_modules
from cross_market.apps.api.middleware import register_middleware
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
from cross_market.modules.indicators.application.minute import MinuteIndicatorService
from cross_market.modules.indicators.application.service import IndicatorService
from cross_market.modules.market_calendar.application.service import CalendarService
from cross_market.modules.market_calendar.application.us_session import UsSessionService
from cross_market.modules.market_calendar.infrastructure.finnhub_session import (
    fetch_us_market_status,
)
from cross_market.modules.market_data.application.history import HistoryService
from cross_market.modules.market_data.application.minute import MinuteHistoryService
from cross_market.modules.market_data.application.service import QuoteService
from cross_market.modules.market_data.application.sparklines import SparklineService
from cross_market.modules.market_data.application.stream import QuoteStreamService
from cross_market.modules.market_data.infrastructure.events import RedisQuoteEvents
from cross_market.modules.portfolio.application.fx import FxRateService
from cross_market.modules.system.application.health import HealthService
from cross_market.modules.system.infrastructure.probes import InfrastructureProbes
from cross_market.shared.config import Settings
from cross_market.shared.database import create_engine
from cross_market.shared.exceptions import register_exception_handlers
from cross_market.shared.logging import configure_logging


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    calendar = CalendarService(settings.calendar_closed_dates)

    @asynccontextmanager
    async def lifespan(app):
        configure_logging(settings.log_level)
        await calendar.warmup()
        engine = create_engine(settings)
        app.state.engine = engine
        app.state.session_factory = async_sessionmaker(engine, expire_on_commit=False)
        redis = Redis.from_url(
            settings.redis_url.get_secret_value(),
            decode_responses=True,
            socket_connect_timeout=settings.probe_timeout_seconds,
            socket_timeout=settings.probe_timeout_seconds,
        )
        app.state.redis = redis
        app.state.health_service = HealthService(
            InfrastructureProbes(engine, redis, settings), settings.version
        )
        try:
            async with AsyncExitStack() as stack:
                client = await stack.enter_async_context(
                    httpx.AsyncClient(timeout=httpx.Timeout(6, connect=2), trust_env=False)
                )
                app.state.fx_service = FxRateService(client)
                app.state.history_service = HistoryService(client, settings)
                app.state.indicator_service = IndicatorService(app.state.history_service)
                # 批量近 N 日收盘：复用历史服务，独立 Redis 5 分钟缓存与 4 路并发。
                app.state.sparkline_service = SparklineService(app.state.history_service, redis)
                # 仅配置了 Alpaca Key/Secret 时创建独立 Alpaca client（美股 15m 历史）。
                alpaca_client = None
                if getattr(settings, "alpaca_enabled", False):
                    alpaca_proxy = settings.alpaca_proxy_url.get_secret_value()
                    alpaca_client = await stack.enter_async_context(
                        httpx.AsyncClient(
                            timeout=httpx.Timeout(12, connect=4),
                            trust_env=False,
                            proxy=alpaca_proxy or None,
                        )
                    )
                app.state.minute_history_service = MinuteHistoryService(
                    client, settings, alpaca_client=alpaca_client, calendar=calendar
                )
                app.state.minute_indicator_service = MinuteIndicatorService(
                    app.state.minute_history_service
                )
                # 仅配置了 Finnhub Key 时才创建独立 Finnhub client，避免未启用时产生多余连接池。
                finnhub_client = None
                if getattr(settings, "finnhub_enabled", False):
                    finnhub_proxy = settings.finnhub_proxy_url.get_secret_value()
                    finnhub_client = await stack.enter_async_context(
                        httpx.AsyncClient(
                            timeout=httpx.Timeout(10, connect=4),
                            trust_env=False,
                            proxy=finnhub_proxy or None,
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
                app.state.quote_service = QuoteService(
                    client,
                    redis,
                    settings,
                    calendar=calendar,
                    finnhub_client=finnhub_client,
                    us_session=us_session,
                )
                app.state.quote_stream = QuoteStreamService(
                    app.state.quote_service, RedisQuoteEvents(redis)
                )
                # 独立观察域：不注入交易日历、不接 SSE、不共用报价预算。
                # 专用 client + 可选代理（仅本域生效，腾讯/新浪主备链路不受影响）。
                exchange_proxy = settings.exchange_quote_proxy_url.get_secret_value()
                exchange_client = await stack.enter_async_context(
                    httpx.AsyncClient(
                        timeout=httpx.Timeout(20, connect=10),
                        trust_env=False,
                        proxy=exchange_proxy or None,
                    )
                )
                app.state.exchange_quote_service = ExchangeQuoteService(
                    exchange_client, redis, settings
                )
                # CX K 线：复用同一专用 client，但独立缓存/预算键与 DTO。
                app.state.exchange_candle_service = ExchangeCandleService(
                    exchange_client, redis, settings
                )
                # Bitget / 币安合约账户只读持仓：复用加密观察域专用 client/代理，
                # 凭据每轮从系统设置解密，两所缓存键互相隔离。
                app.state.exchange_account_service = ExchangeAccountService(
                    exchange_client,
                    redis,
                    settings,
                    app.state.session_factory,
                    settings.system_settings_key_file,
                )
                app.state.exchange_account_binance_service = ExchangeAccountService(
                    exchange_client,
                    redis,
                    settings,
                    app.state.session_factory,
                    settings.system_settings_key_file,
                    venue="BINANCE",
                )
                # Bitget 全量合约趋势：公开行情，复用加密观察域专用 client/代理。
                app.state.exchange_trends_service = ExchangeTrendsService(
                    exchange_client, redis, settings
                )
                # 币安全量合约趋势：公开行情，独立缓存键，与 Bitget 互不覆盖。
                app.state.exchange_trends_binance_service = ExchangeTrendsService(
                    exchange_client, redis, settings, venue="BINANCE"
                )
                from cross_market.modules.symbol_pools.infrastructure.spot_quotes import (
                    CryptoSpotService,
                )

                app.state.crypto_spot_service = CryptoSpotService(exchange_client, redis)
                try:
                    yield
                finally:
                    await app.state.quote_stream.close()
        finally:
            try:
                await redis.aclose()
            finally:
                await engine.dispose()

    app = FastAPI(title="TickRadar API", version=settings.version, lifespan=lifespan)
    app.state.settings = settings
    app.state.market_calendar = calendar
    register_exception_handlers(app)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["X-Request-ID", "Authorization", "Content-Type"],
        expose_headers=["X-Request-ID"],
    )
    register_middleware(app)
    register_modules(app)
    return app


app = create_app()
