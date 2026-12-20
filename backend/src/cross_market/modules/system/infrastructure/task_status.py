"""后台任务诊断与进程心跳分开，失败不能被解释为行情采集正常。"""

import asyncio
import json
from datetime import UTC, date, datetime

from cross_market.modules.system.application.schemas import TaskStatus

KEY = "health:worker:task:quote_collector"
DETAILS = {
    "success": "观察报价已更新，开市时效尚未验收",
    "partial": "部分自选报价更新失败，已保留错误标记",
    "error": "采集失败，请检查网络或数据服务",
    "idle": "暂无自选证券，添加后自动采集",
}
EXCHANGE_DETAILS = {
    "success": "币股观察报价已更新；7×24、延迟与授权尚未验收",
    "partial": "部分币股观察报价更新失败，已保留错误标记",
    "error": "币股观察采集失败，请检查网络出口或代理配置",
    "idle": "暂无已登记活跃币股永续标的，显式登记后自动采集",
}
ALERT_DETAILS = {
    "success": "观察规则已评估；实时风控尚未验收",
    "partial": "部分规则跳过，报价覆盖或质量不足",
    "error": "观察规则评估失败",
    "idle": "暂无启用的观察规则",
}
SCHEDULE_DETAILS = {
    "success": "交易日计划已检查并记录",
    "partial": "交易日历不可用，部分定时提醒已暂停",
    "error": "交易日定时提醒检查失败",
    "idle": "暂无到期的交易日定时提醒",
}
NOTIFICATION_DETAILS = {
    "success": "站内通知已投递",
    "partial": "部分站内通知未完成投递",
    "error": "站内通知投递失败",
    "idle": "暂无待投递的站内通知",
}
CHANNEL_DETAILS = {
    "success": "外部渠道通知已投递",
    "partial": "部分外部渠道通知投递失败，将按退避重试",
    "error": "外部渠道通知投递任务失败",
    "idle": "暂无待投递的外部渠道通知",
}
SNAPSHOT_DETAILS = {
    "success": "日终观察快照已冻结",
    "partial": "部分基准币种的日终快照未冻结",
    "error": "日终观察快照冻结失败",
    "idle": "当前不在日终快照窗口，或该交易日已冻结",
}
FINNHUB_WS_DETAILS = {
    "success": "Finnhub 美股 WebSocket 实时推流已连接",
    "partial": "Finnhub 美股 WebSocket 部分标的未同步",
    "error": "Finnhub 美股 WebSocket 连接异常，将自动退避重连",
    "idle": "暂无活跃美股监控标的，添加 US:* 标的后自动订阅",
}
EXCHANGE_WS_DETAILS = {
    "success": "Bitget 币股 WebSocket 实时推流已连接",
    "partial": "Bitget 币股 WebSocket 部分标的未同步",
    "error": "Bitget 币股 WebSocket 连接异常，将自动退避重连（REST 继续兜底）",
    "idle": "暂无已登记活跃 Bitget 币股永续标的，显式登记后自动订阅",
}
EXCHANGE_ACCOUNT_DETAILS = {
    "success": "Bitget / 币安合约账户只读持仓快照已更新",
    "partial": "部分交易所已更新持仓，其余尚未配置只读 API 凭据",
    "error": "合约账户只读查询失败，请检查 API 凭据或网络",
    "idle": "尚未在系统设置页配置 Bitget 或币安只读 API 凭据",
}
EXCHANGE_TRENDS_DETAILS = {
    "success": "Bitget 全量合约趋势快照已更新；1 小时/7 天锚点后台补齐",
    "partial": "部分合约趋势字段缺失，已保留原始记录",
    "error": "Bitget 合约趋势采集失败，请检查网络出口或代理配置",
    "idle": "暂无可用合约趋势数据",
}
TREND_DIGEST_DETAILS = {
    "success": "定时趋势播报已入队投递",
    "partial": "部分定时趋势播报跳过",
    "error": "定时趋势播报任务异常",
    "idle": "暂无到期的定时趋势播报",
}

SYMBOL_POOL_DETAILS = {
    "success": "本轮有标的池规则触发并已入队通知",
    "idle": "暂无启用中的标的池规则或本轮无命中",
    "partial": "部分标的池规则评估跳过",
    "error": "标的池监控任务异常，等待下轮重试",
}


def _snapshot_detail(state: str, code: object) -> str:
    """把快照任务的稳定原因码翻译为用户可行动的状态，不透出异常内容。"""
    code_text = code if isinstance(code, str) else ""
    if state == "idle":
        if code_text == "NO_PORTFOLIO":
            return "尚未创建组合账户；创建账户并录入账本后，自动快照即可开始积累"
        if code_text == "NOT_A_TRADING_DAY":
            return "上一自然日三地均非交易日，未生成快照"
        if code_text == "CALENDAR_UNAVAILABLE":
            return "交易日历暂不可用；为避免错误日期，未生成快照"
        if code_text == "OUTSIDE_SNAPSHOT_WINDOW":
            return "当前不在配置的快照窗口；仅在窗口内冻结当前观察估值，不补造历史"
        if code_text.startswith("ALREADY_FROZEN:"):
            return "上一交易日快照已生成；重复扫描不会重复写入"
    if state == "success" and code_text.startswith("DAILY_SNAPSHOT_FROZEN:"):
        trade_date = code_text.removeprefix("DAILY_SNAPSHOT_FROZEN:")
        try:
            valid_date = date.fromisoformat(trade_date)
        except ValueError:
            return SNAPSHOT_DETAILS[state]
        if valid_date.isoformat() == trade_date:
            return f"已冻结 {trade_date} 的日终观察快照"
    return SNAPSHOT_DETAILS.get(state, "日终观察快照任务状态未知")


def parse_status(raw, interval: int, name="quote_collector", details=None) -> TaskStatus:
    details = DETAILS if details is None else details
    if raw is None or raw == "":
        return TaskStatus(name=name, status="waiting", detail="等待后台任务")
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("诊断结构无效")
        checked = datetime.fromisoformat(payload["checked_at"])
        age = (datetime.now(UTC) - checked).total_seconds()
        state = payload["state"]
        if state not in details or not 0 <= age <= max(120, interval * 4):
            return TaskStatus(name=name, status="stale", detail="任务诊断已过期或时间异常")
        detail = (
            _snapshot_detail(state, payload.get("detail"))
            if name == "daily_snapshot"
            else details[state]
        )
        return TaskStatus(
            name=name,
            status=state,
            detail=detail,
            checked_at=checked,
            last_success_at=payload.get("last_success_at"),
            symbol_count=payload.get("symbol_count") if name != "schedule_reminder" else None,
        )
    except (ValueError, TypeError, KeyError, OverflowError):
        return TaskStatus(name=name, status="unknown", detail="任务诊断不可解析")


async def task_statuses(redis, settings) -> list[TaskStatus]:
    market = getattr(settings, "market_observation_enabled", True)
    exchange = getattr(settings, "exchange_quote_enabled", False)
    quote_interval = max(
        getattr(settings, "quote_refresh_interval_seconds", 30),
        getattr(settings, "quote_closed_refresh_interval_seconds", 0),
    )
    specs = [
        (
            "quote_collector",
            market,
            quote_interval,
            DETAILS,
        ),
        (
            "alert_engine",
            (market or exchange) and getattr(settings, "alert_observation_enabled", True),
            getattr(settings, "alert_scan_interval_seconds", 5),
            ALERT_DETAILS,
        ),
        (
            "notification_dispatcher",
            True,
            getattr(settings, "notification_dispatch_interval_seconds", 2),
            NOTIFICATION_DETAILS,
        ),
        (
            "daily_snapshot",
            getattr(settings, "daily_snapshot_enabled", True) and market,
            getattr(settings, "daily_snapshot_scan_seconds", 600),
            SNAPSHOT_DETAILS,
        ),
        (
            "schedule_reminder",
            getattr(settings, "schedule_reminders_enabled", True),
            getattr(settings, "schedule_scan_interval_seconds", 5),
            SCHEDULE_DETAILS,
        ),
        (
            "notification_channel_dispatcher",
            # 渠道凭据已迁到系统设置页，Worker 常驻该任务并按轮询加载配置；
            # 不能再依赖已删除的环境变量字段判断是否启用。
            True,
            getattr(settings, "notification_dispatch_interval_seconds", 2),
            CHANNEL_DETAILS,
        ),
    ]
    # 仅在显式开启独立币股观察域时暴露该任务状态，保持既有 5 任务契约兼容。
    if hasattr(settings, "exchange_quote_enabled"):
        specs.insert(
            4,
            (
                "exchange_quote_collector",
                bool(exchange),
                getattr(settings, "exchange_quote_refresh_interval_seconds", 60),
                EXCHANGE_DETAILS,
            ),
        )
        if getattr(settings, "exchange_quote_ws_enabled", False):
            specs.insert(
                5,
                (
                    "exchange_ws_collector",
                    bool(exchange and getattr(settings, "exchange_quote_ws_enabled", False)),
                    45,
                    EXCHANGE_WS_DETAILS,
                ),
            )
    if hasattr(settings, "exchange_account_enabled"):
        specs.insert(
            6,
            (
                "exchange_account_collector",
                bool(getattr(settings, "exchange_account_enabled", False)),
                getattr(settings, "exchange_account_refresh_interval_seconds", 60),
                EXCHANGE_ACCOUNT_DETAILS,
            ),
        )
    if hasattr(settings, "exchange_trends_enabled"):
        specs.insert(
            7,
            (
                "exchange_trends_collector",
                bool(getattr(settings, "exchange_trends_enabled", False)),
                getattr(settings, "exchange_trends_refresh_interval_seconds", 60),
                EXCHANGE_TRENDS_DETAILS,
            ),
        )
    if hasattr(settings, "symbol_pool_enabled"):
        specs.insert(
            len(specs) - 1,
            (
                "symbol_pool_monitor",
                bool(getattr(settings, "symbol_pool_enabled", False)),
                getattr(settings, "symbol_pool_scan_interval_seconds", 15),
                SYMBOL_POOL_DETAILS,
            ),
        )
    if hasattr(settings, "trend_digest_enabled"):
        specs.insert(
            len(specs) - 1,
            (
                "trend_digest_dispatcher",
                bool(getattr(settings, "trend_digest_enabled", False)),
                15,
                TREND_DIGEST_DETAILS,
            ),
        )
    # 仅在显式配置了 Finnhub Key 时暴露美股 WebSocket 推流状态，未配置时保持既有任务列表不变。
    if getattr(settings, "finnhub_enabled", False):
        specs.insert(
            1,
            (
                "finnhub_ws_collector",
                bool(market and getattr(settings, "finnhub_ws_enabled", True)),
                45,
                FINNHUB_WS_DETAILS,
            ),
        )
    disabled = {
        "finnhub_ws_collector": "Finnhub 美股 WebSocket 推流已关闭",
        "exchange_quote_collector": "独立币股观察采集已关闭",
        "exchange_ws_collector": "Bitget 币股 WebSocket 推流已关闭",
        "exchange_account_collector": "Bitget / 币安合约持仓采集已关闭",
        "exchange_trends_collector": "Bitget / 币安合约趋势采集已关闭",
        "daily_snapshot": "日终自动快照已关闭",
        "schedule_reminder": "定时提醒任务已关闭",
        "notification_channel_dispatcher": "未配置外部通知渠道",
        "symbol_pool_monitor": "标的池实时监控已关闭",
    }
    tasks = []
    for name, enabled, interval, details in specs:
        if not enabled:
            detail = disabled.get(name, "观察任务已关闭")
            tasks.append(TaskStatus(name=name, status="disabled", detail=detail))
            continue
        try:
            async with asyncio.timeout(settings.probe_timeout_seconds):
                raw = await redis.get(f"health:worker:task:{name}")
            tasks.append(parse_status(raw, interval, name, details))
        except Exception:
            tasks.append(TaskStatus(name=name, status="unknown", detail="缓存不可读，无法判断任务"))
    return tasks
