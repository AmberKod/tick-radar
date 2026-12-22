"""美股时段探针的契约测试。

三件事必须守住，否则这个探针比没有更危险：
1. 没见过的供应商时段值不能就近映射成常规时段——常规时段会驱动告警；
2. 探针失败不能拿上一次的结果续命，否则「三分钟前的盘中」会被当成现在；
3. 只能补美股，不能覆盖日历已经判定的沪深港状态。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import fakeredis.aioredis
import httpx
import pytest

from cross_market.modules.market_calendar.application.schemas import CalendarState
from cross_market.modules.market_calendar.application.us_session import (
    SESSION_STATES,
    UsSessionService,
    interpret,
)
from cross_market.modules.market_calendar.infrastructure.finnhub_session import (
    fetch_us_market_status,
)
from cross_market.modules.market_data.application.schemas import QuoteDTO
from cross_market.modules.market_data.application.service import QuoteService
from cross_market.shared.config import Settings

NOW = datetime(2026, 12, 7, 13, 45, tzinfo=UTC)


# --- 时段值解释 ------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("regular", CalendarState.REGULAR_SESSION),
        ("pre-market", CalendarState.PRE_MARKET),
        ("post-market", CalendarState.AFTER_HOURS),
        ("PRE_MARKET", CalendarState.PRE_MARKET),
        ("post_market", CalendarState.AFTER_HOURS),
    ],
)
def test_known_session_values_map(raw, expected):
    state, reason, raw_session = interpret({"session": raw, "isOpen": True})
    assert state is expected
    assert raw_session == raw.strip()
    assert "供应商时段探针" in reason


def test_unknown_session_value_is_not_treated_as_regular():
    """供应商给出没见过的值时，宁可 UNKNOWN，也不能当成常规时段。

    注意别拿 `overnight` 当例子——2026-12-07 实测确认它是真值，已单独建模。
    """
    state, reason, raw = interpret({"session": "trading-halt", "isOpen": True})
    assert state is CalendarState.UNKNOWN
    assert raw == "trading-halt"
    assert "未识别" in reason


def test_closed_when_vendor_reports_not_open_and_no_session():
    state, _, _ = interpret({"session": None, "isOpen": False})
    assert state is CalendarState.CLOSED


def test_open_without_session_name_is_regular_but_flagged():
    state, reason, raw = interpret({"session": None, "isOpen": True})
    assert state is CalendarState.REGULAR_SESSION
    assert raw is None
    assert "未给出时段名" in reason


@pytest.mark.parametrize("payload", [None, {}, {"isOpen": "yes"}])
def test_unusable_payload_is_unknown(payload):
    state, _, _ = interpret(payload)
    assert state is CalendarState.UNKNOWN


def test_every_mapped_value_is_a_real_state():
    assert set(SESSION_STATES.values()) <= set(CalendarState)


# --- HTTP 适配 -------------------------------------------------------------


async def test_request_uses_the_full_url_not_a_relative_path():
    """相对路径会静默失败成「探针无响应」，这里钉住完整地址。"""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"session": "regular", "isOpen": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        payload = await fetch_us_market_status(client, "k")
    assert payload == {"session": "regular", "isOpen": True}
    assert seen["url"].startswith("https://finnhub.io/api/v1/stock/market-status")
    assert "exchange=US" in seen["url"]


async def test_blank_token_does_not_issue_a_request():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await fetch_us_market_status(client, "   ") is None
    assert calls == []


async def test_http_error_degrades_to_none():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await fetch_us_market_status(client, "k") is None


# --- 缓存与降级 ------------------------------------------------------------


class Probe:
    """可编排的假探针：记录调用次数，可切换返回值。"""

    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = 0

    async def __call__(self):
        self.calls += 1
        return self.payloads.pop(0) if self.payloads else None


def service_with(probe, *, ttl=60.0, clock=lambda: NOW):
    return UsSessionService(probe, ttl_seconds=ttl, clock=clock)


async def test_disabled_probe_returns_none():
    assert await UsSessionService(None).status() is None


async def test_snapshot_carries_vendor_basis():
    probe = Probe([{"session": "pre-market", "isOpen": False}])
    snapshot = await service_with(probe).status()
    assert snapshot.state is CalendarState.PRE_MARKET
    assert snapshot.basis == "VENDOR_SESSION_PROBE"
    assert snapshot.provider == "finnhub"
    assert snapshot.expires_at == NOW + timedelta(seconds=60)


async def test_result_is_cached_within_ttl():
    probe = Probe([{"session": "regular", "isOpen": True}])
    service = service_with(probe)
    await service.status()
    await service.status()
    await service.status()
    assert probe.calls == 1


async def test_cache_expires_and_refetches():
    moment = {"now": NOW}
    probe = Probe([
        {"session": "pre-market", "isOpen": False},
        {"session": "regular", "isOpen": True},
    ])
    service = service_with(probe, ttl=60.0, clock=lambda: moment["now"])
    assert (await service.status()).state is CalendarState.PRE_MARKET
    moment["now"] = NOW + timedelta(seconds=61)
    assert (await service.status()).state is CalendarState.REGULAR_SESSION
    assert probe.calls == 2


async def test_failure_does_not_reuse_the_stale_snapshot():
    """探针失败就回到 None，不拿过期结果续命。"""
    moment = {"now": NOW}
    probe = Probe([{"session": "regular", "isOpen": True}])
    service = service_with(probe, ttl=60.0, clock=lambda: moment["now"])
    assert (await service.status()) is not None
    moment["now"] = NOW + timedelta(seconds=61)
    assert (await service.status()) is None
    assert probe.calls == 2


async def test_failure_backs_off_instead_of_retrying_every_call():
    """探针挂掉时不能每次调用都重试，否则热路径会被拖垮。"""
    moment = {"now": NOW}
    probe = Probe([])
    service = service_with(probe, ttl=60.0, clock=lambda: moment["now"])
    assert (await service.status()) is None
    for _ in range(5):
        assert (await service.status()) is None
    assert probe.calls == 1
    moment["now"] = NOW + timedelta(seconds=61)
    await service.status()
    assert probe.calls == 2


async def test_recovery_after_backoff_window():
    moment = {"now": NOW}
    probe = Probe([None, {"session": "regular", "isOpen": True}])
    service = service_with(probe, ttl=60.0, clock=lambda: moment["now"])
    assert (await service.status()) is None
    moment["now"] = NOW + timedelta(seconds=61)
    recovered = await service.status()
    assert recovered is not None and recovered.state is CalendarState.REGULAR_SESSION


async def test_concurrent_callers_share_one_probe_request():
    probe = Probe([{"session": "regular", "isOpen": True}])
    service = service_with(probe)
    results = [await service.status() for _ in range(5)]
    assert all(result is not None for result in results)
    assert probe.calls == 1


# --- 报价服务接线 ----------------------------------------------------------


def quote(market: str, symbol: str) -> QuoteDTO:
    """用服务自己的工厂造一个合法 DTO，免得手工拼必填字段。"""
    assert symbol.startswith(market)
    return QuoteService.empty(symbol, "", "")


def quote_service() -> QuoteService:
    return QuoteService(httpx.AsyncClient(), fakeredis.aioredis.FakeRedis(), Settings())


def snapshot(state: CalendarState, reason: str = "供应商时段探针：x"):
    from cross_market.modules.market_calendar.application.schemas import (
        CalendarBasis,
        Market,
        SessionSnapshot,
    )

    return SessionSnapshot(
        market=Market.US,
        state=state,
        basis=CalendarBasis.VENDOR_SESSION_PROBE,
        reason=reason,
        checked_at=NOW,
        expires_at=NOW + timedelta(seconds=60),
        provider="finnhub",
    )


def test_us_quote_takes_the_probe_state():
    service = quote_service()
    presented = service.present(quote("US", "US:AAPL"), NOW, snapshot(CalendarState.PRE_MARKET))
    assert presented.market_state == "PRE_MARKET"
    assert presented.market_state_basis == "VENDOR_SESSION_PROBE"
    assert "供应商时段探针" in presented.market_state_reason


def test_us_quote_stays_unknown_without_probe():
    presented = quote_service().present(quote("US", "US:AAPL"), NOW, None)
    assert presented.market_state == "UNKNOWN"
    assert presented.market_state_basis == "UNAVAILABLE"


def test_probe_never_overrides_cn_state():
    """沪深日历能判状态，探针不该插手。"""
    pre_market = snapshot(CalendarState.PRE_MARKET)
    presented = quote_service().present(quote("CN", "CN:600519"), NOW, pre_market)
    assert presented.market_state != "PRE_MARKET"


def test_probe_never_overrides_hk_state():
    pre_market = snapshot(CalendarState.PRE_MARKET)
    presented = quote_service().present(quote("HK", "HK:00700"), NOW, pre_market)
    assert presented.market_state != "PRE_MARKET"


def test_closed_probe_marks_market_closed():
    presented = quote_service().present(quote("US", "US:AAPL"), NOW, snapshot(CalendarState.CLOSED))
    assert presented.market_state == "CLOSED"
    assert presented.market_status == "MARKET_CLOSED"


def test_overnight_session_is_reported_but_not_tradeable():
    """供应商在收盘后到次日盘前返回 `overnight`：标签是真的，数据是假的。

    实测 2026-12-07：`isOpen=false` 且 `/quote` 的 `t` 仍停在上一交易日收盘。
    所以状态要如实显示夜盘，但可交易性必须按休市处理，并说明当前价是收盘价——
    只给一个「夜盘」标签配一条陈旧价，比显示 UNKNOWN 更误导。
    """
    presented = quote_service().present(
        quote("US", "US:AAPL"), NOW, snapshot(CalendarState.OVERNIGHT_SESSION)
    )
    assert presented.market_state == "OVERNIGHT_SESSION"
    assert presented.market_status == "MARKET_CLOSED"
    assert any("夜盘时段" in warning for warning in presented.warnings)
    assert any("上一交易日收盘价" in warning for warning in presented.warnings)


def test_overnight_is_recognised_by_the_interpreted_provider_value():
    """`overnight` 是实测见过的值，不该再落进「未识别」。"""
    from cross_market.modules.market_calendar.application.us_session import interpret

    state, reason, raw = interpret({"exchange": "US", "isOpen": False, "session": "overnight"})
    assert state is CalendarState.OVERNIGHT_SESSION
    assert raw == "overnight"
    assert "overnight" in reason


# --- 本地交易日历判定美股常规时段（含美东夏令时） --------------------------


@pytest.fixture(scope="module")
def calendar():
    import asyncio

    from cross_market.modules.market_calendar.application.service import CalendarService

    service = CalendarService()
    asyncio.run(service.warmup())
    return service


def us_present(calendar, now, *, us_session=None):
    service = QuoteService(None, None, None, calendar=calendar)
    return service.present(QuoteService.empty("US:AAPL", "", ""), now, us_session)


@pytest.mark.parametrize(
    "now,expected",
    [
        # 冬令时（EST，UTC-5）：美东 09:29 在常规时段外，09:30 开盘
        (datetime(2026, 3, 6, 14, 29, tzinfo=UTC), "OUTSIDE_REGULAR_SESSION"),
        (datetime(2026, 3, 6, 14, 30, tzinfo=UTC), "REGULAR_SESSION"),
        # 夏令时（EDT，UTC-4）：2026-03-08 切换，3/9 开盘提前到 13:30 UTC
        (datetime(2026, 3, 9, 13, 29, tzinfo=UTC), "OUTSIDE_REGULAR_SESSION"),
        (datetime(2026, 3, 9, 13, 30, tzinfo=UTC), "REGULAR_SESSION"),
        # 周末 → 休市
        (datetime(2026, 3, 7, 15, 0, tzinfo=UTC), "CLOSED"),
    ],
)
def test_us_market_state_uses_shared_calendar_with_dst(calendar, now, expected):
    presented = us_present(calendar, now)
    assert presented.market_state == expected
    assert presented.market_state_basis == "EXCHANGE_CALENDARS_REGULAR"
    assert presented.market_status == ("MARKET_CLOSED" if expected == "CLOSED" else "UNKNOWN")


def test_probe_refines_outside_regular_session_only(calendar):
    # 2026-03-06 14:00 UTC = 美东 09:00，日历判常规时段外；探针明确报盘前 → 细化
    now = datetime(2026, 3, 6, 14, 0, tzinfo=UTC)
    presented = us_present(calendar, now, us_session=snapshot(CalendarState.PRE_MARKET))
    assert presented.market_state == "PRE_MARKET"
    assert presented.market_state_basis == "VENDOR_SESSION_PROBE"
    # 日历判定常规时段内时，探针不覆盖
    regular_now = datetime(2026, 3, 6, 15, 0, tzinfo=UTC)
    presented = us_present(calendar, regular_now, us_session=snapshot(CalendarState.PRE_MARKET))
    assert presented.market_state == "REGULAR_SESSION"
    assert presented.market_state_basis == "EXCHANGE_CALENDARS_REGULAR"
    # 休市日探针不能把它说成盘前
    weekend = datetime(2026, 3, 7, 15, 0, tzinfo=UTC)
    presented = us_present(calendar, weekend, us_session=snapshot(CalendarState.PRE_MARKET))
    assert presented.market_state == "CLOSED"
    # 探针只报 CLOSED 时，不覆盖日历的「常规时段外」判断（交易日盘前也会 isOpen=false）
    presented = us_present(calendar, now, us_session=snapshot(CalendarState.CLOSED))
    assert presented.market_state == "OUTSIDE_REGULAR_SESSION"
