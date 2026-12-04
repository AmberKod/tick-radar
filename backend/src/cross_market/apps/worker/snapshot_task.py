"""日终自动快照任务：每个交易日次日早上冻结一次组合估值。

**为什么是次日早上而不是收盘后立刻**：三个市场收盘时间不同（A 股 15:00、港股 16:00、
美股北京时间次日 04:00–05:00 冬令时）。跨市场组合不可能在同一时刻对三个市场都用当日收盘价。
次日早上三地都已收盘、A 股尚未开盘，各市场取到的都是各自最近的收盘价。
代价是 A 股/港股的报价接收龄已有十几小时——快照里逐笔记录了报价接收时间，不假装是实时值。

**窗口只有一个小时**：错过就当天不冻结，并在任务状态里写明原因。
不用「任意时间补跑」是因为晚上补跑会碰上美股盘中，那时取到的是盘中价而不是收盘价，
快照就不再是「日终」了。宁可缺一天，也不写一条口径错误的记录。
"""

import asyncio
from datetime import UTC, date, datetime, timedelta
from time import monotonic
from zoneinfo import ZoneInfo

from cross_market.apps.worker.alert_tasks import OwnerLost, require_owner
from cross_market.apps.worker.status import task_key, write_status
from cross_market.modules.portfolio.application import accounts
from cross_market.modules.portfolio.application.daily_snapshot import freeze_daily_snapshots

TASK_NAME = "daily_snapshot"
TASK_KEY = task_key(TASK_NAME)
BEIJING = ZoneInfo("Asia/Shanghai")
# 组合横跨三地，任一市场开过盘，账本净值就可能变化，因此按「任一市场交易日」判定。
MARKETS = ("CN", "HK", "US")


def trading_state(calendar, market: str, local_date: date) -> bool | None:
    """返回该市场当日是否交易；日历不可用时返回 None（未知，不当作非交易日）。"""
    try:
        segments = calendar.session_segments(market, local_date)
    except (ValueError, KeyError):
        return None
    if segments is None:
        return None
    return bool(segments)


async def snapshot_once(
    runtime, *, session_factory, quote_service, calendar, now: datetime | None = None
):
    """判定窗口与交易日并冻结快照；返回 (state, count, errors, code)。"""
    settings = runtime.settings
    local = (now or datetime.now(UTC)).astimezone(BEIJING)
    if local.hour != settings.daily_snapshot_hour:
        return "idle", 0, 0, "OUTSIDE_SNAPSHOT_WINDOW"

    trade_date = local.date() - timedelta(days=1)
    states = {market: trading_state(calendar, market, trade_date) for market in MARKETS}
    if any(value is True for value in states.values()):
        pass
    elif all(value is False for value in states.values()):
        return "idle", 0, 0, "NOT_A_TRADING_DAY"
    else:
        # 有市场日历不可用且没有任何市场明确开过盘：不猜，等下一轮或人工确认。
        return "idle", 0, 0, "CALENDAR_UNAVAILABLE"

    async with session_factory() as session:
        async with session.begin():
            await require_owner(runtime)
            if not (await accounts.list_accounts(session))["items"]:
                return "idle", 0, 0, "NO_PORTFOLIO"
            outcomes = await freeze_daily_snapshots(
                session, quote_service, trade_date=trade_date
            )
            await require_owner(runtime)

    created = sum(1 for item in outcomes if item.status == "created")
    existing = sum(1 for item in outcomes if item.status == "existing")
    failed = [item for item in outcomes if item.status == "failed"]
    if failed:
        reasons = ",".join(sorted({item.error or "UNKNOWN" for item in failed}))
        return "error", created, len(failed), f"DAILY_SNAPSHOT_FAILED:{reasons}"
    if not created:
        # 已经冻结过（同日重跑或重启）——这是正常状态，不是失败。
        return "idle", 0, 0, f"ALREADY_FROZEN:{existing}"
    return "success", created, 0, f"DAILY_SNAPSHOT_FROZEN:{trade_date.isoformat()}"


async def daily_snapshot(runtime, *, session_factory, quote_service, calendar):
    settings = runtime.settings
    interval = getattr(settings, "daily_snapshot_scan_seconds", 600)
    while not runtime.stop_event.is_set():
        started = monotonic()
        try:
            async with asyncio.timeout(120):
                state, count, errors, code = await snapshot_once(
                    runtime,
                    session_factory=session_factory,
                    quote_service=quote_service,
                    calendar=calendar,
                )
        except OwnerLost:
            raise
        except TimeoutError:
            state, count, errors, code = "error", 0, 1, "SNAPSHOT_TIMEOUT"
        except Exception:
            # 异常可能包含账本或数据库细节，诊断只记录稳定错误码。
            state, count, errors, code = "error", 0, 1, "SNAPSHOT_FAILED"
        if not await write_status(
            runtime,
            task_name=TASK_NAME,
            state=state,
            symbol_count=count,
            error_count=errors,
            detail=code,
            started_monotonic=started,
            ttl_seconds=max(interval * 4, 3600),
        ):
            raise OwnerLost("任务所有权已失效")
        try:
            await asyncio.wait_for(runtime.stop_event.wait(), interval)
        except TimeoutError:
            pass
