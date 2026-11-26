"""加密平台股票类标的独立后台采集任务。

与股票 `quote_collector` 完全分离：
- 仅采已登记且 ACTIVE 的 CX 永续（EXCHANGE_DERIVATIVE / PERP），跳过 SPOT（端点未实测）；
- 优先覆盖已启用 CX 观察规则的标的，再按符号补足已登记活跃标的，上限独立（默认 20）；
- 使用 `exchange:` 键空间与独立 `httpx.AsyncClient`（专用代理），不挤占 50 标的槽位和旧 SSE；
- 写入前校验 Worker 单实例进程锁，失锁立即停止并由 runtime 处理。
"""

import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from math import isfinite
from time import monotonic

from sqlalchemy import select

from cross_market.apps.worker.quote_collector import WRITE_STATUS
from cross_market.modules.alerts.infrastructure.models import AlertRule
from cross_market.modules.securities.infrastructure.models import Security

TASK_KEY = "health:worker:task:exchange_quote_collector"


def valid_exchange_quote(quote) -> bool:
    if quote.error is not None or quote.quality_status != "UNKNOWN":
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


async def list_exchange_targets(session, limit: int = 20) -> list[str]:
    """查询 CX 活跃永续采集目标：已启用观察规则优先，再用已登记活跃标的补足至上限。"""
    if not 1 <= limit <= 50:
        raise ValueError("加密平台报价目标数量必须在 1 至 50 之间")
    alert_stmt = (
        select(Security.symbol)
        .join(AlertRule, AlertRule.security_id == Security.id)
        .where(
            AlertRule.is_deleted.is_(False),
            AlertRule.enabled.is_(True),
            Security.market == "CX",
            Security.status == "ACTIVE",
            Security.asset_class == "EXCHANGE_DERIVATIVE",
            Security.security_type == "STOCK_PERP",
        )
        .order_by(Security.symbol)
        .limit(limit)
    )
    registered_stmt = (
        select(Security.symbol)
        .where(
            Security.market == "CX",
            Security.status == "ACTIVE",
            Security.asset_class == "EXCHANGE_DERIVATIVE",
            Security.security_type == "STOCK_PERP",
        )
        .order_by(Security.symbol)
        .limit(limit)
    )
    alert_symbols = list(await session.scalars(alert_stmt))
    registered_symbols = list(await session.scalars(registered_stmt))
    return list(dict.fromkeys([*alert_symbols, *registered_symbols]))[:limit]


async def collect_exchange_once(
    session_factory, list_targets, exchange_quote_service, limit, *, publication_guard=None
):
    async with asyncio.timeout(3):
        async with session_factory() as session:
            symbols = await list_targets(session, limit=limit)
    symbols = list(dict.fromkeys(symbols))[:limit]
    if not symbols:
        return "idle", 0, 0, "NO_CX_SYMBOLS"
    # 单标的经代理超时 15s；总超时留足多标的串行空间，但受调用方轮询间隔约束。
    started_at = datetime.now(UTC)
    response = await exchange_quote_service.get_quotes(
        symbols, refresh=True, publication_guard=publication_guard
    )
    finished_at = datetime.now(UTC)
    quotes = {quote.symbol: quote for quote in response.quotes}
    errors = sum(
        symbol not in quotes
        or not valid_exchange_quote(quotes[symbol])
        or not round_received(quotes[symbol], started_at, finished_at)
        for symbol in symbols
    )
    return (
        ("partial" if errors else "success"),
        len(symbols),
        errors,
        ("CX_QUOTE_INCOMPLETE" if errors else "CX_OBSERVATION_UPDATED"),
    )


async def exchange_quote_collector(
    runtime, *, session_factory, list_targets, exchange_quote_service
):
    settings = runtime.settings
    interval = getattr(settings, "exchange_quote_refresh_interval_seconds", 60)
    limit = min(getattr(settings, "exchange_quote_max_symbols", 20), 50)
    round_timeout = max(25, min(interval, 180))
    while not runtime.stop_event.is_set():
        started = monotonic()
        try:
            async with asyncio.timeout(round_timeout):
                state, count, errors, code = await collect_exchange_once(
                    session_factory,
                    list_targets,
                    exchange_quote_service,
                    limit,
                    publication_guard=(settings.worker_lock_key, runtime.owner),
                )
        except TimeoutError:
            state, count, errors, code = "error", 0, 1, "CX_COLLECTION_TIMEOUT"
        except Exception:
            # 异常可能包含代理或连接细节，诊断只记录稳定错误码。
            state, count, errors, code = "error", 0, 1, "CX_COLLECTION_FAILED"
        checked_at = datetime.now(UTC).isoformat()
        payload = {
            "task_name": "exchange_quote_collector",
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
            max(interval * 4, 180),
        )
        if not written:
            raise RuntimeError("任务所有权已失效")
        try:
            await asyncio.wait_for(runtime.stop_event.wait(), interval)
        except TimeoutError:
            pass
