from datetime import UTC, date, datetime
from unittest.mock import AsyncMock

import httpx
import pytest

from cross_market.apps.api.main import create_app
from cross_market.modules.market_data.application.history import HistoryService
from cross_market.shared.config import Settings
from cross_market.shared.exceptions import AppError

HISTORY_PATH = "/api/v1/market/history"
END = date(2026, 11, 20)
VALUES = ["10.00", "11.00", "12.00", "9.00", "00123.4500"]


@pytest.fixture(autouse=True)
def history_clock(monkeypatch):
    class Clock(datetime):
        current = datetime(2026, 11, 23, 12, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz)

    monkeypatch.setattr("cross_market.modules.market_data.application.history.datetime", Clock)
    return Clock


@pytest.fixture
async def history_service():
    calls = []
    responses = {}

    def handler(request):
        assert request.url.host == "web.ifzq.gtimg.cn"
        param = request.url.params["param"]
        calls.append((request.url.path, param))
        return responses[param]

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        yield HistoryService(client, Settings()), calls, responses


@pytest.fixture
async def api(history_service):
    service, _, _ = history_service
    app = create_app(Settings(api_token="test-token"))
    app.state.history_service = service
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app),
        base_url="http://test",
        headers={"Authorization": "Bearer test-token"},
    ) as client:
        yield client


def bars_response(provider, *days):
    rows = [[str(day), *VALUES] for day in days]
    return httpx.Response(200, json={"code": 0, "data": {provider: {"day": rows}}})


def identity_response(ticker):
    return httpx.Response(
        200, json={"code": 0, "data": {"usAAPL": {"qt": {"usAAPL": ["", "", ticker]}}}}
    )


@pytest.mark.parametrize(
    "symbol,provider,route",
    [
        ("CN:600519", "sh600519", "fqkline/get"),
        ("HK:00700", "hk00700", "kline/kline"),
        ("US:AAPL", "usAAPL.OQ", "kline/kline"),
    ],
)
async def test_explicit_cutoff_transmitted_to_tencent(history_service, symbol, provider, route):
    service, calls, responses = history_service
    param = f"{provider},day,,{END},1,"
    expected = []
    if symbol.startswith("US:"):
        identity = f"usAAPL,day,,{END},1,"
        responses[identity] = identity_response("AAPL.OQ")
        expected.append(("/appstock/app/kline/kline", identity))
    responses[param] = bars_response(provider, END)
    expected.append((f"/appstock/app/{route}", param))

    result = await service.get_history(symbol, 1, end=END)

    assert calls == expected
    assert result.requested_end == result.effective_end == END
    assert result.latest_date == result.data_as_of == END
    assert result.bars[0].model_dump(mode="json") == dict(
        zip(("date", "open", "close", "high", "low", "volume"), [str(END), *VALUES], strict=True)
    )
    assert result.history_complete
    assert "不代表" in result.coverage_reason
    assert any(str(END) in item and "不含交易所当地今天" in item for item in result.warnings)


async def test_us_explicit_cutoff_rejects_unverified_suffix(history_service):
    service, calls, responses = history_service
    param = f"usAAPL,day,,{END},1,"
    responses[param] = identity_response("AAPL.OQ.extra")

    with pytest.raises(AppError) as failure:
        await service.get_history("US:AAPL", end=END)

    assert failure.value.code == "HISTORY_UNAVAILABLE"
    assert calls == [("/appstock/app/kline/kline", param)]


async def test_cache_separates_dates_and_default_metadata(history_service):
    service, calls, responses = history_service
    yesterday = date(2026, 11, 22)
    old_param = f"sh600519,day,,{END},1,"
    new_param = f"sh600519,day,,{yesterday},1,"
    responses[old_param] = bars_response("sh600519", "2026-11-19")
    responses[new_param] = bars_response("sh600519", END)

    implicit = await service.get_history("CN:600519", 1)
    old = await service.get_history("CN:600519", 1, end=END)
    explicit = await service.get_history("CN:600519", 1, end=yesterday)
    old.bars.clear()
    old.warnings.clear()

    assert implicit.requested_end is None
    assert implicit.effective_end == yesterday
    assert explicit.requested_end == explicit.effective_end == yesterday
    assert implicit.latest_date == explicit.latest_date == END
    assert old.latest_date == date(2026, 11, 19)
    assert await service.get_history("CN:600519", 1, end=None) == implicit
    assert await service.get_history("CN:600519", 1, end=yesterday) == explicit
    cached = await service.get_history("CN:600519", 1, end=END)
    assert cached.requested_end == cached.effective_end == END
    assert len(cached.bars) == 1
    assert cached.warnings
    assert [param for _, param in calls] == [new_param, old_param, new_param]


async def test_vendor_bar_after_cutoff_fails_without_other_date_fallback(history_service):
    service, calls, responses = history_service
    valid_param = "sh600519,day,,2026-11-21,2,"
    invalid_param = f"sh600519,day,,{END},2,"
    responses[valid_param] = bars_response("sh600519", END, "2026-11-21")
    responses[invalid_param] = bars_response("sh600519", END, "2026-11-21")
    valid = await service.get_history("CN:600519", 2, end=date(2026, 11, 21))

    with pytest.raises(AppError) as failure:
        await service.get_history("CN:600519", 2, end=END)
    assert (failure.value.status, failure.value.code) == (503, "HISTORY_UNAVAILABLE")

    responses[invalid_param] = bars_response("sh600519", END)
    result = await service.get_history("CN:600519", 2, end=END)
    assert result.latest_date == END
    assert result.actual_count == 1
    assert not result.history_complete
    assert await service.get_history("CN:600519", 2, end=date(2026, 11, 21)) == valid
    assert [param for _, param in calls] == [valid_param, invalid_param, invalid_param]


async def test_missing_records_are_empty_at_earliest_allowed_cutoff(history_service):
    service, calls, responses = history_service
    end = date(1900, 1, 1)
    param = f"sh600519,day,,{end},120,"
    responses[param] = bars_response("sh600519")

    result = await service.get_history("CN:600519", end=end)

    assert len(calls) == 1
    assert result.requested_end == result.effective_end == end
    assert result.earliest_date is result.latest_date is result.data_as_of is None
    assert result.actual_count == 0
    assert result.bars == []
    assert not result.history_complete


@pytest.mark.parametrize(
    "end",
    [date(1899, 12, 31), date(2026, 11, 23), date(2026, 11, 24), datetime(2026, 11, 20),
     "2026-11-20", 0, True],
)
async def test_service_rejects_unavailable_cutoff_before_upstream(history_service, end):
    service, calls, _ = history_service

    with pytest.raises(AppError) as failure:
        await service.get_history("CN:600519", end=end)

    assert (failure.value.status, failure.value.code) == (422, "HISTORY_END_NOT_AVAILABLE")
    assert failure.value.message == "指定截止仅支持交易所本地日期早于今天的历史日线"
    assert not calls


@pytest.mark.parametrize("month,midnight_hour", [(7, 4), (11, 5)])
async def test_new_york_cutoff_advances_at_local_midnight(
    history_service, history_clock, month, midnight_hour
):
    service, calls, responses = history_service
    end = date(2026, month, 22)
    history_clock.current = datetime(2026, month, 23, midnight_hour - 1, 59, tzinfo=UTC)
    cn_param = f"sh600519,day,,{end},120,"
    identity = f"usAAPL,day,,{end},1,"
    us_param = f"usAAPL.OQ,day,,{end},120,"
    responses[cn_param] = bars_response("sh600519")
    responses[identity] = identity_response("AAPL.OQ")
    responses[us_param] = bars_response("usAAPL.OQ")

    assert (await service.get_history("CN:600519", end=end)).effective_end == end
    with pytest.raises(AppError) as failure:
        await service.get_history("US:AAPL", end=end)
    assert failure.value.code == "HISTORY_END_NOT_AVAILABLE"
    assert [param for _, param in calls] == [cn_param]

    history_clock.current = datetime(2026, month, 23, midnight_hour, tzinfo=UTC)
    assert (await service.get_history("US:AAPL", end=end)).effective_end == end
    assert [param for _, param in calls] == [cn_param, identity, us_param]


@pytest.mark.parametrize("end", ["", "nonsense", "2026-02-30", "2026-11-20T00:00:00", "0"])
async def test_api_rejects_bad_date(api, history_service, end):
    _, calls, _ = history_service
    response = await api.get(HISTORY_PATH, params={"symbol": "CN:600519", "end": end})
    assert response.status_code == 422
    assert response.json()["code"] in {"VALIDATION_ERROR", "INVALID_HISTORY_REQUEST"}
    assert not calls


async def test_api_rejects_duplicate_end(api, history_service):
    _, calls, _ = history_service
    response = await api.get(
        HISTORY_PATH, params=[("symbol", "CN:600519"), ("end", "2026-11-23"), ("end", str(END))]
    )
    assert response.status_code == 422
    assert response.json()["code"] == "INVALID_HISTORY_REQUEST"
    assert not calls


@pytest.mark.parametrize("end", ["1899-12-31", "2026-11-23", "2026-11-24"])
async def test_api_preserves_cutoff_error(api, history_service, end):
    _, calls, _ = history_service
    response = await api.get(HISTORY_PATH, params={"symbol": "CN:600519", "end": end})
    assert response.status_code == 422
    assert response.json()["code"] == "HISTORY_END_NOT_AVAILABLE"
    assert not calls


async def test_api_serializes_explicit_and_default_cutoff(api, history_service):
    _, calls, responses = history_service
    responses[f"sh600519,day,,{END},120,"] = bars_response("sh600519", END)
    responses["sh600519,day,,2026-11-22,120,"] = bars_response("sh600519", END)

    explicit = await api.get(HISTORY_PATH, params={"symbol": "CN:600519", "end": str(END)})
    implicit = await api.get(HISTORY_PATH, params={"symbol": "CN:600519"})

    assert explicit.status_code == implicit.status_code == 200
    assert explicit.json()["requested_end"] == explicit.json()["effective_end"] == str(END)
    assert implicit.json()["requested_end"] is None
    assert implicit.json()["effective_end"] == "2026-11-22"
    assert implicit.json()["data_as_of"] == explicit.json()["data_as_of"] == str(END)
    assert len(calls) == 2


async def test_api_legacy_no_end_invocation(api, history_service):
    service, _, _ = history_service
    service.get_history = AsyncMock(side_effect=ValueError)

    response = await api.get(HISTORY_PATH, params={"symbol": "CN:600519"})

    assert response.status_code == 422
    assert response.json()["code"] == "INVALID_HISTORY_REQUEST"
    service.get_history.assert_awaited_once_with("CN:600519", 120, "raw")
