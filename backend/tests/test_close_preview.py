from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from cross_market.apps.api.main import create_app
from cross_market.modules.market_calendar.application.schemas import CalendarSessionResponse
from cross_market.modules.market_data.application.history_schemas import HistoryBar, HistoryResponse
from cross_market.modules.portfolio.application import close_preview
from cross_market.modules.portfolio.application.close_preview import preview_close
from cross_market.modules.portfolio.application.close_schemas import ClosePreviewRequest
from cross_market.shared.config import Settings
from cross_market.shared.exceptions import AppError

NOW = datetime(2026, 11, 23, 6, 30, tzinfo=UTC)
DAY = date(2026, 11, 20)
TOKEN = {"Authorization": "Bearer test-token"}


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)

    monkeypatch.setattr(close_preview, "datetime", Clock)


def session(**changes):
    values = dict(
        exchange="SSE",
        market="CN",
        timezone="Asia/Shanghai",
        requested_date=DAY,
        is_trading_day=True,
        session_date=DAY,
        session_open=datetime(2026, 11, 20, 1, 30, tzinfo=UTC),
        session_close=datetime(2026, 11, 20, 7, tzinfo=UTC),
        carried_forward=False,
        close_elapsed=True,
        calendar_name="XSHG",
        calendar_version="4.13.3",
        coverage_start=date(2026, 1, 1),
        coverage_end=date(2026, 12, 31),
        basis="EXCHANGE_CALENDARS_REGULAR",
        status="KNOWN",
        checked_at=NOW,
        warnings=[],
    )
    return CalendarSessionResponse(**(values | changes))


def history(**changes):
    bar = HistoryBar(date=DAY, open="10", high="12", low="9", close="11.12345678", volume="1000")
    values = dict(
        symbol="CN:600519",
        market="CN",
        currency="CNY",
        adjustment="raw",
        bars=[bar],
        requested_limit=1,
        actual_count=1,
        latest_date=DAY,
        earliest_date=DAY,
        checked_at=NOW - timedelta(seconds=1),
        data_as_of=DAY,
        warnings=["来源存储许可尚未核实"],
        history_complete=True,
        coverage_reason="仅条数达到",
    )
    return HistoryResponse(**(values | changes))


def body(**changes):
    return ClosePreviewRequest(
        **({"symbol": "CN:600519", "valuation_date": DAY.isoformat()} | changes)
    )


def dependencies(current=None, data=None):
    calendar = SimpleNamespace(get_session=Mock(return_value=current or session()))
    source = SimpleNamespace(get_history=AsyncMock(return_value=data or history()))
    return calendar, source


async def test_exact_raw_close_is_observed_not_formal_or_database_fact():
    calendar, source = dependencies()
    result = await preview_close(body(), calendar, source)
    assert result.status == "CLOSE_OBSERVED" and result.close == "11.12345678"
    assert result.price_date == DAY and result.formal_snapshot_ready is False
    assert result.observation_only and len(result.input_sha256) == 64
    assert any("最终性" in warning for warning in result.warnings)
    source.get_history.assert_awaited_once_with("CN:600519", 1, "raw", end=DAY)
    calendar.get_session.assert_called_once_with("SSE", DAY, NOW)


async def test_nontrading_date_carries_only_calendar_selected_session():
    sunday = "2026-11-22"
    calendar, source = dependencies(
        session(
            requested_date=date.fromisoformat(sunday),
            is_trading_day=False,
            carried_forward=True,
        )
    )
    result = await preview_close(body(valuation_date=sunday), calendar, source)
    assert result.carried_forward and result.price_date == DAY and result.status == "CLOSE_OBSERVED"
    source.get_history.assert_awaited_once_with("CN:600519", 1, "raw", end=DAY)


@pytest.mark.parametrize("close_delta", [timedelta(seconds=1), timedelta(hours=10)])
async def test_future_close_never_queries_price(close_delta):
    calendar, source = dependencies(
        session(
            requested_date=date(2026, 11, 23),
            session_date=date(2026, 11, 23),
            session_close=NOW + close_delta,
            close_elapsed=False,
        )
    )
    result = await preview_close(body(valuation_date="2026-11-23"), calendar, source)
    assert result.status == "WAITING_CLOSE" and result.close is None
    source.get_history.assert_not_awaited()


async def test_close_elapsed_today_does_not_fabricate_final_bar():
    calendar, source = dependencies(
        session(
            requested_date=date(2026, 11, 23),
            session_date=date(2026, 11, 23),
            session_close=NOW - timedelta(seconds=1),
            close_elapsed=True,
        )
    )
    result = await preview_close(body(valuation_date="2026-11-23"), calendar, source)
    assert result.status == "HISTORY_DATE_UNAVAILABLE" and result.close is None
    source.get_history.assert_not_awaited()


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "UNKNOWN", "basis": "UNAVAILABLE"},
        {"session_close": None},
        {"session_date": None},
        {"exchange": "HKEX"},
        {"requested_date": date(2026, 11, 19)},
        {"market": "US"},
        {"session_date": date(2026, 11, 24)},
    ],
)
async def test_unknown_or_inconsistent_calendar_never_queries_prices(changes):
    calendar, source = dependencies(session(**changes))
    result = await preview_close(body(), calendar, source)
    assert result.status == "CALENDAR_UNKNOWN"
    source.get_history.assert_not_awaited()


async def test_calendar_failure_is_explicit_and_sanitized():
    calendar, source = dependencies()
    calendar.get_session.side_effect = RuntimeError("secret")
    result = await preview_close(body(), calendar, source)
    assert result.status == "CALENDAR_UNKNOWN" and "secret" not in result.model_dump_json()
    source.get_history.assert_not_awaited()


@pytest.mark.parametrize(
    "changes",
    [
        {"bars": []},
        {
            "bars": [
                HistoryBar(
                    date=date(2026, 11, 19), open="1", high="1", low="1", close="1", volume="0"
                )
            ]
        },
        {
            "bars": [
                HistoryBar(
                    date=date(2026, 11, 21), open="1", high="1", low="1", close="1", volume="0"
                )
            ]
        },
    ],
)
async def test_missing_date_never_uses_arbitrary_earlier_price(changes):
    calendar, source = dependencies(data=history(**changes))
    result = await preview_close(body(), calendar, source)
    assert result.status == "PRICE_MISSING" and result.close is None and result.input_sha256 is None


@pytest.mark.parametrize(
    "changes",
    [
        {"symbol": "CN:000001"},
        {"currency": "USD"},
        {"market": "US"},
        {"adjustment": "qfq"},
    ],
)
async def test_history_identity_currency_and_raw_are_checked(changes):
    calendar, source = dependencies(data=history(**changes))
    result = await preview_close(body(), calendar, source)
    assert result.status == "SOURCE_UNAVAILABLE" and result.close is None


@pytest.mark.parametrize("value", ["0", "-1", "NaN", "Infinity"])
async def test_invalid_close_is_uncovered(value):
    data = history()
    data.bars[0].close = value
    result = await preview_close(body(), *dependencies(data=data))
    assert result.status == "PRICE_MISSING" and result.close is None


@pytest.mark.parametrize("checked", [NOW + timedelta(seconds=6), NOW.replace(tzinfo=None)])
async def test_bad_source_time_is_not_accepted(checked):
    result = await preview_close(body(), *dependencies(data=history(checked_at=checked)))
    assert result.status == "SOURCE_UNAVAILABLE" and result.close is None


@pytest.mark.parametrize(
    "failure,status",
    [
        (AppError(422, "HISTORY_END_NOT_AVAILABLE", "secret"), "HISTORY_DATE_UNAVAILABLE"),
        (AppError(503, "HISTORY_UNAVAILABLE", "secret"), "SOURCE_UNAVAILABLE"),
        (TimeoutError("secret"), "SOURCE_UNAVAILABLE"),
    ],
)
async def test_source_failures_are_sanitized(failure, status):
    calendar, source = dependencies()
    source.get_history.side_effect = failure
    result = await preview_close(body(), calendar, source)
    assert result.status == status and "secret" not in result.model_dump_json()


@pytest.mark.parametrize(
    "values",
    [
        {"symbol": "US:AAPL"},
        {"exchange": "HKEX"},
        {"symbol": "BAD"},
        {"valuation_date": "2026-11-24"},
        {"valuation_date": "1899-12-31"},
    ],
)
async def test_identity_and_date_fail_before_source(values):
    calendar, source = dependencies()
    with pytest.raises(AppError) as error:
        await preview_close(body(**values), calendar, source)
    assert error.value.status == 422
    source.get_history.assert_not_awaited()
    calendar.get_session.assert_not_called()


def test_api_auth_and_no_business_database_dependency():
    with TestClient(create_app(Settings(api_token="test-token"))) as client:
        path = "/api/v1/portfolio/close-preview"
        assert client.post(path, json=body().model_dump(mode="json")).status_code == 401
        calendar, source = dependencies()
        client.app.state.market_calendar = calendar
        client.app.state.history_service = source
        response = client.post(path, headers=TOKEN, json=body().model_dump(mode="json"))
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "CLOSE_OBSERVED"
        assert response.json()["formal_snapshot_ready"] is False
        for invalid in ["20261120", "2026-11-20T00:00:00Z", "2026-02-30"]:
            assert (
                client.post(
                    path,
                    headers=TOKEN,
                    json={
                        "symbol": "CN:600519",
                        "valuation_date": invalid,
                    },
                ).status_code
                == 422
            )
