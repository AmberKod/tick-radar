"""V2.40 专项测试：休市智能降频、数据源熔断健康端点与 SSE 批攒合并窗口。"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import fakeredis.aioredis
import httpx
from fastapi.testclient import TestClient

from cross_market.apps.api.main import create_app
from cross_market.apps.worker.quote_collector import all_markets_closed
from cross_market.modules.market_calendar.application.schemas import CalendarState
from cross_market.modules.market_data.application.service import QuoteService
from cross_market.modules.market_data.application.stream import QuoteStreamService
from cross_market.modules.market_data.infrastructure.circuit_breaker import SourceCircuitBreaker
from cross_market.shared.config import Settings


class _StubCalendar:
    def __init__(self, states: dict[str, CalendarState]):
        self._states = states

    def get_status(self, exchange, _now):
        state = self._states.get(exchange.value, CalendarState.UNKNOWN)
        return SimpleNamespace(state=state)


def test_all_markets_closed_only_when_every_market_confirmed_closed():
    now = datetime.now(UTC)
    closed_cal = _StubCalendar(
        {"SSE": CalendarState.CLOSED, "HKEX": CalendarState.CLOSED, "NYSE": CalendarState.CLOSED}
    )
    svc_closed = SimpleNamespace(calendar=closed_cal)
    assert all_markets_closed(svc_closed, ["CN:600519", "US:AAPL"], now) is True

    # 只要有一个市场在常规时段或未知，就必须返回 False（不降频）
    mixed_cal = _StubCalendar(
        {"SSE": CalendarState.CLOSED, "NYSE": CalendarState.REGULAR_SESSION}
    )
    svc_mixed = SimpleNamespace(calendar=mixed_cal)
    assert all_markets_closed(svc_mixed, ["CN:600519", "US:AAPL"], now) is False

    unknown_cal = _StubCalendar({"SSE": CalendarState.UNKNOWN})
    assert all_markets_closed(SimpleNamespace(calendar=unknown_cal), ["CN:600519"], now) is False


async def test_sources_health_reports_circuit_and_never_leaks_secrets():
    cb = SourceCircuitBreaker(failure_threshold=1, cooldown_seconds=60.0)
    cb.record_failure("finnhub_rest", "PROVIDER_RATE_LIMIT")
    settings = Settings(
        finnhub_api_key="super-secret-fh-key",
        finnhub_proxy_url="http://host.docker.internal:7890",
        alpaca_api_key="PK-SECRET",
        alpaca_api_secret="SK-SECRET",
    )
    async with httpx.AsyncClient() as client:
        svc = QuoteService(
            client,
            fakeredis.aioredis.FakeRedis(decode_responses=True),
            settings,
            finnhub_client=client,
            circuit_breaker=cb,
        )
        res = svc.sources_health()
        dumped = res.model_dump_json()
        assert "super-secret-fh-key" not in dumped
        assert "PK-SECRET" not in dumped
        assert "SK-SECRET" not in dumped
        assert "host.docker.internal" not in dumped

        by_name = {item.name: item for item in res.sources}
        assert by_name["finnhub"].enabled is True
        assert by_name["finnhub"].proxy_configured is True
        assert by_name["finnhub"].circuit_status == "open"
        assert by_name["finnhub"].last_error_code == "PROVIDER_RATE_LIMIT"
        assert by_name["alpaca_minute_iex"].enabled is True
        assert by_name["bitget_cx"].transport == "REST+WS"


def test_sources_health_endpoint_requires_auth():
    app = create_app(Settings(api_token="test-token"))
    with TestClient(app) as client:
        r_anon = client.get("/api/v1/market/sources/health")
        assert r_anon.status_code == 401
        r_ok = client.get(
            "/api/v1/market/sources/health",
            headers={"Authorization": "Bearer test-token"},
        )
        assert r_ok.status_code == 200
        names = {item["name"] for item in r_ok.json()["sources"]}
        expected = {"tencent_public", "sina_public", "finnhub", "alpaca_minute_iex", "bitget_cx"}
        assert expected <= names


def test_quote_stream_service_defaults_250ms_batch_window():
    svc = QuoteStreamService(quotes=object(), events=object())
    assert svc.batch_window == 0.25
