import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from math import isfinite
from time import monotonic

TASK_KEY = "health:worker:task:quote_collector"
WRITE_STATUS = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
local payload = cjson.decode(ARGV[2])
if payload.state ~= 'success' then
    local previous = redis.call('GET', KEYS[2])
    if previous then
        local ok, decoded = pcall(cjson.decode, previous)
        if ok then payload.last_success_at = decoded.last_success_at or cjson.null end
    end
end
redis.call('SET', KEYS[2], cjson.encode(payload), 'EX', ARGV[3])
return 1
"""


def valid_quote(quote) -> bool:
    if quote.error is not None or quote.quality_status not in {"UNKNOWN", "MARKET_CLOSED"}:
        return False
    try:
        price = Decimal(str(quote.price))
        return price.is_finite() and price > 0
    except (InvalidOperation, ValueError, TypeError):
        return False


def round_received(quote, started_at, finished_at) -> bool:
    received_at = getattr(quote, "received_at", None)
    if not isinstance(received_at, datetime) or received_at.utcoffset() is None:
        return False
    age = (finished_at - received_at).total_seconds()
    return isfinite(age) and received_at >= started_at and age >= -5


async def collect_once(
    session_factory, list_targets, quote_service, limit, *, publication_guard=None
):
    async with asyncio.timeout(3):
        async with session_factory() as session:
            symbols = await list_targets(session, limit=limit)
    symbols = list(dict.fromkeys(symbols))[:limit]
    if not symbols:
        return "idle", 0, 0, "NO_SYMBOLS"
    async with asyncio.timeout(12):
        started_at = datetime.now(UTC)
        response = await quote_service.get_quotes(
            symbols, refresh=True, publication_guard=publication_guard
        )
        finished_at = datetime.now(UTC)
    # 按请求标的核对，本轮未收到的新行情也不能记作整轮成功。
    quotes = {quote.symbol: quote for quote in response.quotes}
    errors = sum(
        symbol not in quotes
        or not valid_quote(quotes[symbol])
        or not round_received(quotes[symbol], started_at, finished_at)
        for symbol in symbols
    )
    return (
        ("partial" if errors else "success"),
        len(symbols),
        errors,
        ("QUOTE_INCOMPLETE" if errors else "OBSERVATION_UPDATED"),
    )


def all_markets_closed(quote_service, symbols: list[str], now: datetime) -> bool:
    """检查目标清单涉及的全部市场是否均已明确休市（UNKNOWN 视作未确认休市，保守继续采）。"""
    calendar = getattr(quote_service, "calendar", None)
    if calendar is None or not symbols:
        return False
    from cross_market.modules.market_calendar.application.schemas import CalendarState, Exchange

    market_exchange = {"CN": Exchange.SSE, "HK": Exchange.HKEX, "US": Exchange.NYSE}
    markets = {s.partition(":")[0] for s in symbols}
    for market in markets:
        exchange = market_exchange.get(market)
        if exchange is None:
            return False
        try:
            status = calendar.get_status(exchange, now)
        except Exception:
            return False
        if status.state != CalendarState.CLOSED:
            return False
    return True


async def quote_collector(runtime, *, session_factory, list_targets, quote_service):
    settings = runtime.settings
    interval = settings.quote_refresh_interval_seconds
    closed_interval = getattr(settings, "quote_closed_refresh_interval_seconds", 0)
    limit = min(settings.quote_max_symbols, 50)
    while not runtime.stop_event.is_set():
        started = monotonic()
        collected_symbols: list[str] = []
        try:
            async with asyncio.timeout(min(20, interval)):
                state, count, errors, code = await collect_once(
                    session_factory,
                    list_targets,
                    quote_service,
                    limit,
                    publication_guard=(settings.worker_lock_key, runtime.owner),
                )
        except TimeoutError:
            state, count, errors, code = "error", 0, 1, "COLLECTION_TIMEOUT"
        except Exception:
            # 异常可能包含连接口令或供应商原文，诊断只记录稳定代码。
            state, count, errors, code = "error", 0, 1, "COLLECTION_FAILED"
        if state == "success" and count > 0 and closed_interval > interval:
            try:
                async with asyncio.timeout(2):
                    async with session_factory() as session:
                        collected_symbols = await list_targets(session, limit=limit)
            except Exception:
                collected_symbols = []
        sleep_seconds = interval
        if (
            state == "success"
            and collected_symbols
            and closed_interval > interval
            and all_markets_closed(quote_service, collected_symbols, datetime.now(UTC))
        ):
            sleep_seconds = closed_interval
        checked_at = datetime.now(UTC).isoformat()
        payload = {
            "task_name": "quote_collector",
            "state": state,
            "last_success_at": checked_at if state == "success" else None,
            "checked_at": checked_at,
            "error_count": errors,
            "symbol_count": count,
            "duration_ms": round((monotonic() - started) * 1000),
            "last_error": code if state in {"error", "partial"} else None,
            "detail": code,
        }
        written = await runtime.redis.eval(
            WRITE_STATUS,
            2,
            settings.worker_lock_key,
            TASK_KEY,
            runtime.owner,
            json.dumps(payload),
            max(sleep_seconds * 2, interval * 4, 120),
        )
        if not written:
            raise RuntimeError("任务所有权已失效")
        try:
            await asyncio.wait_for(runtime.stop_event.wait(), sleep_seconds)
        except TimeoutError:
            pass
