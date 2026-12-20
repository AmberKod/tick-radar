from functools import partial

from cross_market.apps.worker.alert_tasks import (
    alert_engine,
    notification_channel_dispatcher,
    notification_dispatcher,
)
from cross_market.apps.worker.exchange_account_collector import (
    exchange_account_collector,
)
from cross_market.apps.worker.exchange_quote_collector import (
    exchange_quote_collector,
)
from cross_market.apps.worker.exchange_trends_collector import (
    exchange_trends_collector,
)
from cross_market.apps.worker.exchange_ws_collector import exchange_ws_collector
from cross_market.apps.worker.finnhub_ws_collector import finnhub_ws_collector
from cross_market.apps.worker.quote_collector import quote_collector
from cross_market.apps.worker.schedule_tasks import schedule_reminder
from cross_market.apps.worker.snapshot_task import daily_snapshot
from cross_market.apps.worker.symbol_pool_task import symbol_pool_monitor
from cross_market.apps.worker.trend_digest_task import trend_digest_dispatcher


def registered_tasks(
    *,
    session_factory=None,
    list_targets=None,
    quote_service=None,
    exchange_list_targets=None,
    exchange_quote_service=None,
    exchange_account_service=None,
    exchange_account_binance_service=None,
    exchange_trends_service=None,
    exchange_trends_binance_service=None,
    exchange_candle_service=None,
    indicator_service=None,
    minute_indicator_service=None,
    settings=None,
    calendar=None,
    channel_sender=None,
    symbol_pool_spot_service=None,
) -> tuple:
    if session_factory is None:
        return ()
    tasks = []
    market_enabled = getattr(settings, "market_observation_enabled", True)
    exchange_enabled = getattr(settings, "exchange_quote_enabled", True)
    has_market_collector = market_enabled and list_targets is not None and quote_service is not None
    has_exchange_collector = (
        exchange_enabled
        and exchange_list_targets is not None
        and exchange_quote_service is not None
    )
    if has_market_collector:
        tasks.append(
            partial(
                quote_collector,
                session_factory=session_factory,
                list_targets=list_targets,
                quote_service=quote_service,
            )
        )
        # 仅在显式配置了 Finnhub API Key 且开启 WS 推流时注册长连接任务。
        if getattr(settings, "finnhub_enabled", False) and getattr(
            settings, "finnhub_ws_enabled", True
        ):
            tasks.append(
                partial(
                    finnhub_ws_collector,
                    session_factory=session_factory,
                    list_targets=list_targets,
                    quote_service=quote_service,
                )
            )
    if has_exchange_collector:
        tasks.append(
            partial(
                exchange_quote_collector,
                session_factory=session_factory,
                list_targets=exchange_list_targets,
                exchange_quote_service=exchange_quote_service,
            )
        )
        # 仅当显式开启币股 WS 推流时注册 Bitget 长连接任务（兼容未声明该字段的旧测试 Settings）。
        if getattr(settings, "exchange_quote_ws_enabled", False):
            tasks.append(
                partial(
                    exchange_ws_collector,
                    session_factory=session_factory,
                    list_targets=exchange_list_targets,
                    exchange_quote_service=exchange_quote_service,
                )
            )
    # Bitget / 币安合约账户只读持仓：凭据在系统设置页维护，未配置时任务保持 idle。
    if getattr(settings, "exchange_account_enabled", False) and (
        exchange_account_service is not None
    ):
        tasks.append(
            partial(
                exchange_account_collector,
                exchange_account_service=exchange_account_service,
                exchange_account_binance_service=exchange_account_binance_service,
            )
        )
    # Bitget + 币安全量合约趋势：公开行情，无需凭据；未启用时不注册。
    if getattr(settings, "exchange_trends_enabled", False) and (
        exchange_trends_service is not None
    ):
        tasks.append(
            partial(
                exchange_trends_collector,
                exchange_trends_service=exchange_trends_service,
                exchange_trends_binance_service=exchange_trends_binance_service,
            )
        )
    if getattr(settings, "alert_observation_enabled", True) and (
        (market_enabled and quote_service is not None)
        or (exchange_enabled and exchange_quote_service is not None)
    ):
        tasks.append(
            partial(
                alert_engine,
                session_factory=session_factory,
                quote_service=quote_service,
                exchange_quote_service=exchange_quote_service,
                indicator_service=indicator_service,
                minute_indicator_service=minute_indicator_service,
            )
        )
    tasks.append(
        partial(
            notification_dispatcher,
            session_factory=session_factory,
            sender=channel_sender,
        )
    )
    # 日终自动快照：没有它，净值曲线 / 回撤 / 归因 / 风险旗标全部空转。
    if (
        market_enabled
        and getattr(settings, "daily_snapshot_enabled", True)
        and quote_service is not None
        and calendar is not None
    ):
        tasks.append(
            partial(
                daily_snapshot,
                session_factory=session_factory,
                quote_service=quote_service,
                calendar=calendar,
            )
        )
    if calendar is not None and getattr(settings, "schedule_reminders_enabled", True):
        tasks.append(partial(schedule_reminder, session_factory=session_factory, calendar=calendar))
    # 持仓与候选定时趋势播报：按规则对齐 5/15/30/60 分钟槽位定向写入选定渠道发件箱。
    if getattr(settings, "trend_digest_enabled", False) and (
        exchange_trends_service is not None or quote_service is not None
    ):
        tasks.append(
            partial(
                trend_digest_dispatcher,
                session_factory=session_factory,
                exchange_account_service=exchange_account_service,
                exchange_account_binance_service=exchange_account_binance_service,
                exchange_trends_service=exchange_trends_service,
                exchange_trends_binance_service=exchange_trends_binance_service,
                quote_service=quote_service,
                exchange_candle_service=exchange_candle_service,
            )
        )
    # 标的池实时阈值监控：混合标的池（合约/现货/股票）满足条件即写入选定渠道。
    if getattr(settings, "symbol_pool_enabled", False) and (
        exchange_trends_service is not None
        or quote_service is not None
        or symbol_pool_spot_service is not None
    ):
        tasks.append(
            partial(
                symbol_pool_monitor,
                session_factory=session_factory,
                exchange_trends_service=exchange_trends_service,
                exchange_trends_binance_service=exchange_trends_binance_service,
                quote_service=quote_service,
                spot_service=symbol_pool_spot_service,
                candle_service=exchange_candle_service,
            )
        )
    # Sender 常驻后轮询系统设置；所有外部渠道都可由管理页面随时启停。
    if channel_sender is not None:
        tasks.append(
            partial(
                notification_channel_dispatcher,
                session_factory=session_factory,
                sender=channel_sender,
            )
        )
    return tuple(tasks)
