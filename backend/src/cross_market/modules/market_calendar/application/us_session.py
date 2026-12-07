"""美股时段探针：把供应商的时段接口变成可用的 `CalendarState`。

为什么需要它：交易日历是按交易所建模的，而美股标的推不出交易所身份
（`infer_exchange` 只认沪深港前缀），所以 `market_state` 一直是 UNKNOWN——
连「现在是不是盘中」都答不上来，更不用说盘前盘后。

三条口径约束：

1. **未知不猜**。供应商返回没见过的时段值，就如实记成 UNKNOWN 并把原值写进
   reason，而不是就近映射到常规时段。常规时段会驱动告警，猜错代价最大。
2. **失败不兜底成常规时段**。探针失败就是拿不到，宁可回到 UNKNOWN。
3. **缓存有上限**。成功结果缓存 60 秒，过期后必须重新取；取不到就返回 None，
   不拿上一次的结果续命——「三分钟前的盘中」可能已经不是盘中。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from cross_market.modules.market_calendar.application.schemas import (
    CalendarBasis,
    CalendarState,
    Market,
    SessionSnapshot,
)

PROVIDER = "finnhub"
# 供应商时段值的归一化映射。键一律小写、下划线换连字符后再查。
SESSION_STATES = {
    "regular": CalendarState.REGULAR_SESSION,
    "pre-market": CalendarState.PRE_MARKET,
    "premarket": CalendarState.PRE_MARKET,
    "post-market": CalendarState.AFTER_HOURS,
    "postmarket": CalendarState.AFTER_HOURS,
    # 2026-12-07 实测值：供应商在美股收盘后到次日盘前之间返回 `overnight`，同时
    # `isOpen=false`、`/quote` 的 `t` 停在上一交易日收盘。时段标签是真的，行情数据
    # 是假的，所以单独给它一个状态，而不是就近塞进 CLOSED 或 AFTER_HOURS。
    "overnight": CalendarState.OVERNIGHT_SESSION,
}


def interpret(payload: dict | None) -> tuple[CalendarState, str, str | None]:
    """把原始响应解释成（状态, 原因, 原始时段值）。永远给出结论，不抛异常。"""
    if not isinstance(payload, dict):
        return CalendarState.UNKNOWN, "供应商时段探针无响应", None
    raw = payload.get("session")
    if isinstance(raw, str) and raw.strip():
        key = raw.strip().lower().replace("_", "-")
        state = SESSION_STATES.get(key)
        if state is not None:
            return state, f"供应商时段探针：{raw.strip()}", raw.strip()
        # 没见过的值不往常规时段上凑，原样留证，下次看到就知道该补哪一条映射。
        return (
            CalendarState.UNKNOWN,
            f"供应商时段值未识别：{raw.strip()}（未按常规时段处理）",
            raw.strip(),
        )
    is_open = payload.get("isOpen")
    if is_open is True:
        return CalendarState.REGULAR_SESSION, "供应商报告交易所已开市（未给出时段名）", None
    if is_open is False:
        return CalendarState.CLOSED, "供应商报告当前休市", None
    return CalendarState.UNKNOWN, "供应商时段探针未给出可判定的字段", None


class UsSessionService:
    """带 TTL 与并发去重的美股时段查询。

    并发去重是必要的：一次报价请求可能同时触发多个协程，若都去请求供应商，
    免费额度会被自己打满。
    """

    def __init__(
        self,
        probe: Callable[[], Awaitable[dict | None]] | None,
        *,
        ttl_seconds: float = 60.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._probe = probe
        self._ttl = timedelta(seconds=ttl_seconds)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._snapshot: SessionSnapshot | None = None
        # 失败也要退避：探针挂掉时如果每次调用都重试，报价热路径上会堆积一批
        # 各自等满超时的请求，等于把一次供应商故障放大成一次接口雪崩。
        self._failed_until: datetime | None = None
        self._lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return self._probe is not None

    async def status(self) -> SessionSnapshot | None:
        """返回当前时段快照；未启用、取不到或已过期都返回 None。"""
        if self._probe is None:
            return None
        now = self._clock()
        if self._failed_until is not None and now < self._failed_until:
            return None
        cached = self._snapshot
        if cached is not None and now < cached.expires_at:
            return cached
        async with self._lock:
            # 拿到锁后重新判断：等锁期间可能已经有人刷新过了。
            now = self._clock()
            if self._failed_until is not None and now < self._failed_until:
                return None
            cached = self._snapshot
            if cached is not None and now < cached.expires_at:
                return cached
            payload = await self._probe()
            if payload is None:
                self._snapshot = None
                self._failed_until = now + self._ttl
                return None
            state, reason, raw = interpret(payload)
            snapshot = SessionSnapshot(
                market=Market.US,
                state=state,
                basis=CalendarBasis.VENDOR_SESSION_PROBE,
                reason=reason,
                checked_at=now,
                expires_at=now + self._ttl,
                is_open=payload.get("isOpen") if isinstance(payload.get("isOpen"), bool) else None,
                raw_session=raw,
                provider=PROVIDER,
            )
            self._snapshot = snapshot
            self._failed_until = None
            return snapshot
