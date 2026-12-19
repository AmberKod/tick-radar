import asyncio
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

import httpx
import pytest
from pydantic import ValidationError

from cross_market.apps.api.main import create_app
from cross_market.modules.market_calendar.application.schemas import (
    CalendarBasis,
    CalendarSessionResponse,
    CalendarState,
    Exchange,
)
from cross_market.modules.market_calendar.application.service import CalendarService
from cross_market.modules.market_calendar.infrastructure import calendars
from cross_market.shared.config import Settings


def instant(value: str) -> datetime:
    return datetime.fromisoformat(value)


@pytest.fixture(scope="module")
def service():
    result = CalendarService()
    asyncio.run(result.warmup())
    return result


@pytest.mark.parametrize(
    "clock,elapsed",
    [
        ("00:00:00", False),
        ("09:29:59", False),
        ("09:30:00", False),
        ("11:30:00", False),
        ("12:00:00", False),
        ("14:59:59", False),
        ("15:00:00", True),
        ("23:59:59", True),
    ],
)
def test_cn_session_boundaries(service, clock, elapsed):
    now = instant(f"2026-03-06T{clock}+08:00")
    result = service.get_session("SSE", date(2026, 3, 6), now)
    assert result.status == "KNOWN"
    assert result.is_trading_day is True
    assert result.requested_date == result.session_date == date(2026, 3, 6)
    assert result.carried_forward is False
    assert result.close_elapsed is elapsed
    assert result.session_open == instant("2026-03-06T09:30:00+08:00")
    assert result.session_close == instant("2026-03-06T15:00:00+08:00")
    assert result.break_start == instant("2026-03-06T11:30:00+08:00")
    assert result.break_end == instant("2026-03-06T13:00:00+08:00")
    assert result.checked_at == now
    assert result.checked_at.tzinfo == UTC
    assert result.session_close.utcoffset() == timedelta(hours=8)
    if clock in ("00:00:00", "09:29:59", "15:00:00", "23:59:59"):
        assert service.get_status("SSE", now).state == CalendarState.OUTSIDE_REGULAR_SESSION


@pytest.mark.parametrize("exchange", list(Exchange))
def test_future_session_known_even_when_now_outside_coverage(service, exchange):
    now = instant("2025-12-01T00:00:00+00:00")
    result = service.get_session(exchange, date(2026, 11, 27), now)
    assert result.status == "KNOWN"
    assert result.session_date == date(2026, 11, 27)
    assert result.close_elapsed is False
    assert result.checked_at == now
    assert result.calendar_version == calendars.CALENDAR_VERSION
    assert result.coverage_start == calendars.COVERAGE_START
    assert result.coverage_end == calendars.coverage_end_for(result.calendar_name)


@pytest.mark.parametrize("exchange", [Exchange.NYSE, Exchange.NASDAQ, Exchange.AMEX])
@pytest.mark.parametrize("clock,elapsed", [("12:59:59", False), ("13:00:00", True)])
def test_us_early_close(service, exchange, clock, elapsed):
    result = service.get_session(
        exchange, date(2026, 11, 27), instant(f"2026-11-27T{clock}-05:00")
    )
    assert result.status == "KNOWN"
    assert result.session_close.isoformat() == "2026-11-27T13:00:00-05:00"
    assert result.close_elapsed is elapsed
    assert result.break_start is None and result.break_end is None
    if exchange != Exchange.NYSE:
        assert any("共享NYSE" in warning for warning in result.warnings)


@pytest.mark.parametrize(
    "day,offset,utc_open",
    [("2026-03-06", -5, 14), ("2026-03-09", -4, 13), ("2026-11-02", -5, 14)],
)
def test_new_york_dst(service, day, offset, utc_open):
    result = service.get_session("NYSE", date.fromisoformat(day), datetime(2026, 12, 1, tzinfo=UTC))
    assert result.session_open.hour == 9 and result.session_open.minute == 30
    assert result.session_open.utcoffset() == timedelta(hours=offset)
    assert result.session_open.astimezone(UTC).hour == utc_open
    assert result.timezone == "America/New_York"


@pytest.mark.parametrize(
    "exchange,day,previous",
    [("SSE", "2026-11-22", "2026-11-20"), ("SSE", "2026-10-01", "2026-09-30"),
     ("NYSE", "2026-11-26", "2026-11-25")],
)
def test_closed_day_carries_previous_session(service, exchange, day, previous):
    result = service.get_session(
        exchange, date.fromisoformat(day), datetime(2026, 12, 1, tzinfo=UTC)
    )
    assert result.status == "KNOWN"
    assert result.is_trading_day is False
    assert result.requested_date.isoformat() == day
    assert result.session_date.isoformat() == previous
    assert result.carried_forward is True and result.close_elapsed is True
    assert any("非交易日" in warning for warning in result.warnings)
    assert any("沿用" in warning for warning in result.warnings)


@pytest.mark.parametrize("exchange", [Exchange.SZSE, Exchange.BSE])
def test_cn_shared_basis_matches_status(service, exchange):
    now = instant("2026-03-06T09:00:00+08:00")
    result = service.get_session(exchange, now.date(), now)
    assert result.basis == service.get_status(exchange, now).basis
    assert result.basis == CalendarBasis.CN_2026_REVIEWED_SHARED
    assert result.calendar_name == "XSHG"


async def test_manual_close_skips_all_overrides():
    service = CalendarService({"SSE:2026-03-09": "临时闭市", "SSE:2026-03-10": "继续闭市"})
    await service.warmup()
    now = instant("2026-03-10T10:00:00+08:00")
    result = service.get_session("SSE", now.date(), now)
    assert result.basis == CalendarBasis.MANUAL_CLOSED
    assert result.status == "KNOWN" and result.is_trading_day is False
    assert result.session_date == date(2026, 3, 6)
    assert result.carried_forward is True and result.close_elapsed is True
    assert any("继续闭市" in warning for warning in result.warnings)
    assert any("沿用" in warning for warning in result.warnings)
    assert service.get_session("SZSE", now.date(), now).session_date == now.date()


@pytest.mark.parametrize("exchange", list(Exchange))
def test_outside_coverage_unknown(service, exchange):
    coverage_end = calendars.coverage_end_for(
        "XSHG"
        if exchange in (Exchange.SSE, Exchange.SZSE, Exchange.BSE)
        else "XHKG"
        if exchange == Exchange.HKEX
        else "XNYS"
    )
    for day in (
        date(2025, 12, 31),
        date(coverage_end.year + 1, 1, 1),
        date(coverage_end.year + 1, 1, 2),
    ):
        result = service.get_session(exchange, day, datetime(2026, 11, 23, tzinfo=UTC))
        assert_unknown_session(result)
        assert result.is_trading_day is None
        assert result.basis == CalendarBasis.UNAVAILABLE
        assert result.exchange == exchange and result.requested_date == day
        assert result.coverage_start == calendars.COVERAGE_START
        assert result.coverage_end == coverage_end


def assert_unknown_session(result):
    assert result.status == "UNKNOWN"
    assert result.session_date is None
    assert result.session_open is None and result.session_close is None
    assert result.break_start is None and result.break_end is None
    assert result.close_elapsed is None and result.carried_forward is False


@pytest.mark.parametrize("exchange", list(Exchange))
def test_coverage_start_has_no_previous_session(service, exchange):
    result = service.get_session(exchange, date(2026, 1, 1), datetime(2026, 11, 23, tzinfo=UTC))
    assert_unknown_session(result)
    assert result.is_trading_day is False
    assert any("2025" in warning for warning in result.warnings)


async def test_unavailable_and_manual_metadata_preserved():
    service = CalendarService({"SSE:2026-03-06": "临时闭市"})
    now = datetime(2026, 3, 6, tzinfo=UTC)
    for exchange in ("SSE", "NYSE"):
        result = service.get_session(exchange, now.date(), now)
        assert_unknown_session(result)
        assert result.is_trading_day is (False if exchange == "SSE" else None)
    with patch.object(calendars, "load_calendar", side_effect=RuntimeError("模拟加载失败")):
        await service.warmup()
    result = service.get_session("NYSE", now.date(), now)
    assert_unknown_session(result)
    assert any("加载失败" in warning for warning in result.warnings)
    manual = service.get_session("SSE", now.date(), now)
    assert_unknown_session(manual)
    assert manual.basis == CalendarBasis.MANUAL_CLOSED
    assert manual.is_trading_day is False
    assert any("临时闭市" in warning for warning in manual.warnings)


def test_aware_datetime_required(service):
    with pytest.raises(ValueError, match="时区"):
        service.get_session("SSE", date(2026, 3, 6), datetime(2026, 3, 6))
    result = service.get_session("SSE", date(2026, 3, 6), datetime(2026, 3, 6, tzinfo=UTC))
    payload = result.model_dump()
    for field in ("checked_at", "session_open", "session_close", "break_start", "break_end"):
        invalid = {**payload, field: datetime(2026, 3, 6)}
        with pytest.raises(ValidationError):
            CalendarSessionResponse.model_validate(invalid)


async def test_public_api_contract_and_validation():
    app = create_app(Settings(api_token="test-secret"))
    await app.state.market_calendar.warmup()
    now = instant("2026-03-06T08:00:00+08:00")
    auth = {"Authorization": "Bearer test-secret"}
    with patch("cross_market.modules.market_calendar.interfaces.router.datetime") as clock:
        clock.now.return_value = now
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            unauth = await client.get(
                "/api/v1/market-calendar/session",
                params={"exchange": "SSE", "session_date": "2026-03-06"},
            )
            assert unauth.status_code == 401
            response = await client.get(
                "/api/v1/market-calendar/session",
                params={"exchange": "SSE", "session_date": "2026-03-06"},
                headers=auth,
            )
            assert response.status_code == 200
            body = response.json()
            assert body["status"] == "KNOWN"
            assert body["session_date"] == body["requested_date"] == "2026-03-06"
            assert body["close_elapsed"] is False
            assert instant(body["checked_at"]) == now
            assert instant(body["checked_at"]).utcoffset() == timedelta(0)
            for params in (
                {},
                {"exchange": "XBOM", "session_date": "2026-03-06"},
                {"exchange": "SSE", "session_date": "2026-02-30"},
                {"exchange": "SSE", "session_date": "bad"},
                {"exchange": "SSE", "session_date": "2026-03-06", "now": "2027-01-01"},
                {"exchange": "SSE", "session_date": "2026-03-06", "extra": "value"},
            ):
                invalid = await client.get(
                    "/api/v1/market-calendar/session", params=params, headers=auth
                )
                assert invalid.status_code == 422
            unknown = await client.get(
                "/api/v1/market-calendar/session",
                params={"exchange": "SSE", "session_date": "2027-01-01"},
                headers=auth,
            )
            assert unknown.status_code == 200 and unknown.json()["status"] == "UNKNOWN"
            statuses = await client.get(
                "/api/v1/market-calendar/statuses?exchange=SSE", headers=auth
            )
            assert statuses.status_code == 200
            assert statuses.json()["statuses"][0]["state"] == "OUTSIDE_REGULAR_SESSION"
    parameters = app.openapi()["paths"]["/api/v1/market-calendar/session"]["get"]["parameters"]
    assert {parameter["name"] for parameter in parameters} == {"exchange", "session_date"}
