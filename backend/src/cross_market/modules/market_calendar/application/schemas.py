from datetime import date
from enum import StrEnum
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field


class Exchange(StrEnum):
    SSE = "SSE"
    SZSE = "SZSE"
    BSE = "BSE"
    HKEX = "HKEX"
    NYSE = "NYSE"
    NASDAQ = "NASDAQ"
    AMEX = "AMEX"


class Market(StrEnum):
    CN = "CN"
    HK = "HK"
    US = "US"


class CalendarState(StrEnum):
    REGULAR_SESSION = "REGULAR_SESSION"
    LUNCH_BREAK = "LUNCH_BREAK"
    # 盘前/盘后只能由交易所时段探针给出：交易日历只建模常规时段，扩展时段一律落在
    # OUTSIDE_REGULAR_SESSION 里，无法区分是盘前、盘后还是夜盘。这两种状态因此
    # 带着 VENDOR_SESSION_PROBE 的依据，不和日历推出的状态混为一谈。
    PRE_MARKET = "PRE_MARKET"
    AFTER_HOURS = "AFTER_HOURS"
    # 夜盘：2026-12-07 实测 Finnhub 会返回 `session="overnight"`，同时 `isOpen=false`
    # 且 `/quote` 的 `t` 仍停在上一交易日收盘——**时段标签存在，行情数据不存在**。
    # 单独建模而不是并进 CLOSED，是因为「现在处于夜盘窗口」和「今天不是交易日」是两件
    # 事；但它的可交易性与休市相同，服务层同样按不可用处理。
    OVERNIGHT_SESSION = "OVERNIGHT_SESSION"
    OUTSIDE_REGULAR_SESSION = "OUTSIDE_REGULAR_SESSION"
    CLOSED = "CLOSED"
    UNKNOWN = "UNKNOWN"


class CalendarBasis(StrEnum):
    EXCHANGE_CALENDARS_REGULAR = "EXCHANGE_CALENDARS_REGULAR"
    CN_2026_REVIEWED_SHARED = "CN_2026_REVIEWED_SHARED"
    MANUAL_CLOSED = "MANUAL_CLOSED"
    # 由数据供应商的时段接口给出，不是本地日历推算；探针不可用时不得退化成常规时段。
    VENDOR_SESSION_PROBE = "VENDOR_SESSION_PROBE"
    UNAVAILABLE = "UNAVAILABLE"


class SessionSnapshot(BaseModel):
    """交易所级时段快照。

    刻意不带 `exchange` 字段：供应商的时段接口是按交易所集团（US）给的，拆到
    NYSE/NASDAQ/AMEX 只能靠猜。这里如实表达「美股全体普通股的时段」，而不是假装
    知道某只票挂在哪个交易所。
    """

    market: Market
    state: CalendarState
    basis: CalendarBasis
    reason: str
    checked_at: AwareDatetime
    expires_at: AwareDatetime
    is_open: bool | None = None
    raw_session: str | None = None
    provider: str


class MarketCalendarStatus(BaseModel):
    exchange: Exchange
    market: Market
    state: CalendarState
    timezone: str
    local_time: AwareDatetime
    checked_at: AwareDatetime
    session_date: date
    is_trading_day: bool | None = None
    is_early_close: bool | None = None
    session_open: AwareDatetime | None = None
    break_start: AwareDatetime | None = None
    break_end: AwareDatetime | None = None
    session_close: AwareDatetime | None = None
    next_open: AwareDatetime | None = None
    next_close: AwareDatetime | None = None
    calendar_name: str
    calendar_version: str
    coverage_start: date
    coverage_end: date
    basis: CalendarBasis
    reason: str
    warnings: list[str] = Field(default_factory=list)
    scope: Literal["REGULAR_EQUITIES_ONLY"] = "REGULAR_EQUITIES_ONLY"


class CalendarSessionResponse(BaseModel):
    exchange: Exchange
    market: Market
    timezone: str
    requested_date: date
    is_trading_day: bool | None = None
    session_date: date | None = None
    session_open: AwareDatetime | None = None
    session_close: AwareDatetime | None = None
    break_start: AwareDatetime | None = None
    break_end: AwareDatetime | None = None
    carried_forward: bool = False
    close_elapsed: bool | None = None
    calendar_name: str
    calendar_version: str
    coverage_start: date
    coverage_end: date
    basis: CalendarBasis
    status: Literal["KNOWN", "UNKNOWN"]
    checked_at: AwareDatetime
    warnings: list[str] = Field(default_factory=list)


class MarketCalendarStatusesResponse(BaseModel):
    statuses: list[MarketCalendarStatus]
    checked_at: AwareDatetime
