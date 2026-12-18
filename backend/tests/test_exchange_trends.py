"""Bitget 全量 USDT 永续合约趋势专项测试。

全部 HTTP 走 MockTransport，不触网；覆盖原始解析、锚点滚动与涨跌幅换算、
缓存/失败降级、后台锚点补齐、API 鉴权与 Worker 任务状态。
"""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import fakeredis.aioredis
import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cross_market.apps.worker.exchange_trends_collector import (
    TASK_NAME,
    collect_trends_once,
)
from cross_market.apps.worker.task_registry import registered_tasks
from cross_market.modules.exchange_trends.application import candidates as candidate_service
from cross_market.modules.exchange_trends.application.schemas import (
    ExchangeTrendsResponse,
)
from cross_market.modules.exchange_trends.application.service import (
    ANCHORS_KEY,
    CACHE_KEY,
    LOCK_KEY,
    ExchangeTrendsService,
)
from cross_market.modules.exchange_trends.domain.trends import (
    TrendRecordError,
    anchor_7d_price,
    build_anchor_from_hourly_bars,
    build_contract_trend,
    change_pct,
    parse_bitget_futures_tickers,
    parse_bitget_hourly_candles,
    ratio_to_pct,
    update_anchor,
)
from cross_market.modules.exchange_trends.infrastructure.bitget_public import (
    BitgetPublicTrendSource,
    ExchangeTrendsFailure,
)
from cross_market.modules.exchange_trends.infrastructure.models import ExchangeTrendCandidate
from cross_market.modules.exchange_trends.interfaces.router import router
from cross_market.shared.config import Settings
from cross_market.shared.database import Base
from cross_market.shared.exceptions import AppError, register_exception_handlers

TOKEN = {"Authorization": "Bearer test-token"}
NOW = datetime(2026, 12, 18, 3, 20, tzinfo=UTC)

TICKERS_RAW = {
    "code": "00000",
    "msg": "success",
    "requestTime": 1797550000000,
    "data": [
        {
            "symbol": "BTCUSDT",
            "lastPr": "100",
            "askPr": "100.01",
            "bidPr": "99.99",
            "high24h": "110",
            "low24h": "80",
            "ts": "1797550000000",
            "change24h": "0.02",
            "baseVolume": "1234.5",
            "quoteVolume": "123450",
            "usdtVolume": "123450",
            "open24h": "98",
            "openUtc": "99",
            "changeUtc24h": "0.01",
            "indexPrice": "99.9",
            "fundingRate": "0.0001",
            "holdingAmount": "5678.9",
            "markPrice": "100.05",
            "symbolStatus": "normal",
        },
        {
            "symbol": "ETHUSDT",
            "lastPr": "200",
            "high24h": "210",
            "low24h": "190",
            "ts": "1797550000000",
            "change24h": "-0.015",
            "baseVolume": "500",
            "usdtVolume": "100000",
            "open24h": "203",
            "indexPrice": "199.9",
            "fundingRate": "-0.0002",
            "holdingAmount": "2000",
            "markPrice": "200.1",
            "symbolStatus": "normal",
        },
    ],
}


def _ms(dt: datetime) -> str:
    return str(int(dt.timestamp() * 1000))


def _candle_payload(close_by_hour: dict[datetime, str], start: datetime, end: datetime):
    rows = []
    cursor = start
    while cursor <= end:
        close = close_by_hour.get(cursor, "70")
        rows.append([_ms(cursor), close, close, close, close, "100", "100"])
        cursor += timedelta(hours=1)
    return {"code": "00000", "msg": "success", "data": rows}


def _anchor_bars():
    start = datetime(2026, 12, 10, 20, tzinfo=UTC)
    end = datetime(2026, 12, 18, 2, tzinfo=UTC)
    close_by_hour = {
        datetime(2026, 12, 11, 23, tzinfo=UTC): "80",
        datetime(2026, 12, 18, 2, tzinfo=UTC): "95",
    }
    payload = _candle_payload(close_by_hour, start, end)
    return parse_bitget_hourly_candles(payload)


# ---------- 纯领域解析与计算 ----------


def test_parse_tickers_keeps_raw_values_and_converts_change():
    tickers = parse_bitget_futures_tickers(TICKERS_RAW)
    assert [item["symbol"] for item in tickers] == ["BTCUSDT", "ETHUSDT"]
    btc = tickers[0]
    assert btc["last_price"] == "100"
    assert btc["change_24h_raw"] == "0.02"
    assert btc["usdt_volume_24h"] == "123450"
    assert btc["open_interest"] == "5678.9"
    assert btc["funding_rate"] == "0.0001"
    assert btc["source_time_raw"] == "1797550000000"
    assert ratio_to_pct(btc["change_24h_raw"]) == "2.00"
    assert ratio_to_pct(tickers[1]["change_24h_raw"]) == "-1.50"
    assert ratio_to_pct(None) is None and ratio_to_pct("NaN") is None


def test_parse_tickers_accepts_unicode_meme_symbols():
    payload = json.loads(json.dumps(TICKERS_RAW))
    payload["data"][0]["symbol"] = "龙虾USDT"
    tickers = parse_bitget_futures_tickers(payload)
    assert tickers[0]["symbol"] == "龙虾USDT"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.update(code="40001"),
        lambda p: p.update(data={}),
        lambda p: p["data"][0].update(lastPr="0"),
        lambda p: p["data"][0].update(lastPr="NaN"),
        lambda p: p["data"][0].update(ts="bad"),
        lambda p: p["data"][0].update(symbol="bad-symbol"),
        lambda p: p["data"].append(dict(p["data"][0])),
    ],
)
def test_parse_tickers_rejects_invalid_payload(mutate):
    payload = json.loads(json.dumps(TICKERS_RAW))
    mutate(payload)
    with pytest.raises(TrendRecordError) as error:
        parse_bitget_futures_tickers(payload)
    assert error.value.code == "INVALID_PROVIDER_RECORD"


def test_parse_candles_rejects_unsorted_rows():
    payload = _candle_payload(
        {},
        datetime(2026, 12, 18, 1, tzinfo=UTC),
        datetime(2026, 12, 18, 2, tzinfo=UTC),
    )
    payload["data"].reverse()
    with pytest.raises(TrendRecordError):
        parse_bitget_hourly_candles(payload)


def test_build_anchor_and_compute_1h_24h_7d_changes():
    bars = _anchor_bars()
    anchor = build_anchor_from_hourly_bars(bars, NOW)
    assert anchor["prev_hour_close"] == "95"
    assert anchor["hour_bucket"] == "2026-12-18T03:00:00+00:00"
    assert anchor_7d_price(anchor, NOW) == "80"

    ticker = parse_bitget_futures_tickers(TICKERS_RAW)[0]
    dto, updated = build_contract_trend(ticker, anchor, NOW)
    assert dto["change_1h_pct"] == "5.26"
    assert dto["change_24h_pct"] == "2.00"
    assert dto["change_7d_pct"] == "25.00"
    assert updated["last_price"] == "100"
    assert updated["last_price_at"] == NOW.isoformat()


def test_missing_anchor_leaves_1h_and_7d_empty_but_keeps_24h():
    ticker = parse_bitget_futures_tickers(TICKERS_RAW)[0]
    dto, anchor = build_contract_trend(ticker, None, NOW)
    assert dto["change_1h_pct"] is None
    assert dto["change_7d_pct"] is None
    assert dto["change_24h_pct"] == "2.00"
    assert anchor["hour_bucket"] == "2026-12-18T03:00:00+00:00"


def test_hour_rollover_uses_last_observed_price_within_previous_hour():
    at_0230 = datetime(2026, 12, 18, 2, 30, tzinfo=UTC)
    bars = parse_bitget_hourly_candles(
        _candle_payload(
            {datetime(2026, 12, 18, 1, tzinfo=UTC): "95"},
            datetime(2026, 12, 11, 0, tzinfo=UTC),
            datetime(2026, 12, 18, 1, tzinfo=UTC),
        )
    )
    anchor = build_anchor_from_hourly_bars(bars, at_0230)
    assert anchor["prev_hour_close"] == "95"
    during = update_anchor(anchor, "99", datetime(2026, 12, 18, 2, 50, tzinfo=UTC))
    after = update_anchor(during, "100", datetime(2026, 12, 18, 3, 5, tzinfo=UTC))
    assert after["hour_bucket"] == "2026-12-18T03:00:00+00:00"
    assert after["prev_hour_close"] == "99"
    assert change_pct("100", after["prev_hour_close"]) == "1.01"


def test_collection_gap_does_not_reuse_stale_price_as_one_hour_anchor():
    at_0230 = datetime(2026, 12, 18, 2, 30, tzinfo=UTC)
    bars = parse_bitget_hourly_candles(
        _candle_payload(
            {datetime(2026, 12, 18, 1, tzinfo=UTC): "95"},
            datetime(2026, 12, 11, 0, tzinfo=UTC),
            datetime(2026, 12, 18, 1, tzinfo=UTC),
        )
    )
    anchor = build_anchor_from_hourly_bars(bars, at_0230)
    during = update_anchor(anchor, "99", datetime(2026, 12, 18, 2, 50, tzinfo=UTC))
    after_gap = update_anchor(during, "100", datetime(2026, 12, 18, 5, 5, tzinfo=UTC))
    assert after_gap["hour_bucket"] == "2026-12-18T05:00:00+00:00"
    assert after_gap["prev_hour_close"] is None


def test_daily_rollover_records_previous_day_close():
    anchor = {
        "prev_hour_close": "95",
        "hour_bucket": "2026-12-18T23:00:00+00:00",
        "daily_closes": [
            {"date": "2026-12-10", "close": "70"},
            {"date": "2026-12-11", "close": "80"},
        ],
        "last_price": "88",
        "last_price_at": "2026-12-18T23:50:00+00:00",
        "bootstrapped_at": "2026-12-18T00:00:00+00:00",
    }
    updated = update_anchor(anchor, "89", datetime(2026, 12, 19, 0, 5, tzinfo=UTC))
    closes = {item["date"]: item["close"] for item in updated["daily_closes"]}
    assert closes["2026-12-18"] == "88"
    assert len(updated["daily_closes"]) <= 8
    assert anchor_7d_price(updated, datetime(2026, 12, 19, 0, 5, tzinfo=UTC)) is None


def test_change_pct_never_fabricates_values():
    assert change_pct("100", "80") == "25.00"
    assert change_pct("80", "100") == "-20.00"
    assert change_pct("100", "100") == "0.00"
    assert change_pct("100", None) is None
    assert change_pct(None, "80") is None
    assert change_pct("100", "0") is None
    assert change_pct("NaN", "80") is None


# ---------- 公开适配器 ----------


def _relative_candle_payload(now: datetime):
    """围绕真实当前小时生成夹具，避免测试依赖具体运行时刻。"""
    current = now.astimezone(UTC)
    bucket = current.replace(minute=0, second=0, microsecond=0)
    target_day = (current.date() - timedelta(days=7))
    target_close_at = datetime(
        target_day.year, target_day.month, target_day.day, 23, tzinfo=UTC
    )
    prev_hour = bucket - timedelta(hours=1)
    start = target_close_at - timedelta(days=1)
    return _candle_payload({target_close_at: "80", prev_hour: "95"}, start, prev_hour)


def make_transport(
    seen: list[httpx.Request],
    *,
    tickers_payload: dict | None = None,
    status: int = 200,
):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if status != 200:
            return httpx.Response(status, json={"code": "err"})
        if request.url.path == "/api/v2/mix/market/tickers":
            return httpx.Response(200, json=tickers_payload or TICKERS_RAW)
        if request.url.path == "/api/v2/mix/market/candles":
            payload = _relative_candle_payload(datetime.now(UTC))
            return httpx.Response(200, json=payload)
        return httpx.Response(404)

    return httpx.MockTransport(handler)


async def test_public_source_fetches_tickers_and_hourly_candles():
    seen: list[httpx.Request] = []
    async with httpx.AsyncClient(transport=make_transport(seen)) as client:
        source = BitgetPublicTrendSource(client)
        tickers, received_at = await source.fetch_tickers()
        bars, _ = await source.fetch_hourly_candles("BTCUSDT")
    assert len(tickers) == 2 and received_at.tzinfo is not None
    assert len(bars) > 100
    assert seen[0].url.params["productType"] == "USDT-FUTURES"
    assert seen[1].url.params["granularity"] == "1H"
    assert seen[1].url.params["symbol"] == "BTCUSDT"
    assert seen[1].url.params["limit"] == "200"


@pytest.mark.parametrize(
    ("status", "code"),
    [(429, "PROVIDER_RATE_LIMIT"), (451, "LOCATION_RESTRICTED"), (500, "PROVIDER_HTTP_ERROR")],
)
async def test_public_source_maps_http_failures(status, code):
    async with httpx.AsyncClient(transport=make_transport([], status=status)) as client:
        source = BitgetPublicTrendSource(client)
        with pytest.raises(ExchangeTrendsFailure) as error:
            await source.fetch_tickers()
    assert error.value.code == code


async def test_public_source_maps_network_failure():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = BitgetPublicTrendSource(client)
        with pytest.raises(ExchangeTrendsFailure) as error:
            await source.fetch_tickers()
    assert error.value.code == "PROVIDER_UNAVAILABLE"


# ---------- 服务层 ----------


def build_service(client, redis=None, **overrides):
    values = dict(
        exchange_trends_enabled=True,
        exchange_trends_stale_seconds=180,
        exchange_trends_bootstrap_concurrency=2,
    )
    values.update(overrides)
    settings = SimpleNamespace(**values)
    return ExchangeTrendsService(client, redis, settings)


async def test_service_fetches_snapshot_and_uses_cache():
    seen: list[httpx.Request] = []
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    async with httpx.AsyncClient(transport=make_transport(seen)) as client:
        service = build_service(client, redis)
        first = await service.get_trends()
        assert first.error is None and first.quality_status == "UNKNOWN"
        assert [item.symbol for item in first.contracts] == ["BTCUSDT", "ETHUSDT"]
        assert first.anchors_1h_ready == 0 and first.anchors_7d_ready == 0
        assert first.contracts[0].change_24h_pct == "2.00"
        assert first.contracts[0].change_1h_pct is None
        assert len(seen) == 1
        second = await service.get_trends()
        assert second.received_at == first.received_at
        assert len(seen) == 1
        await service.get_trends(refresh=True)
        assert len(seen) == 2
    assert await redis.exists(CACHE_KEY) == 1


async def test_service_bootstraps_anchors_from_candles():
    seen: list[httpx.Request] = []
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    async with httpx.AsyncClient(transport=make_transport(seen)) as client:
        service = build_service(client, redis)
        initial = await service.get_trends(refresh=True)
        assert initial.anchors_1h_ready == 0
        assert await service.pending_anchor_count() == 2
        done, failed = await service.bootstrap_anchors()
        assert (done, failed) == (2, 0)
        assert await service.pending_anchor_count() == 0
        refreshed = await service.get_trends(refresh=True)
    assert refreshed.anchors_1h_ready == 2 and refreshed.anchors_7d_ready == 2
    btc = next(item for item in refreshed.contracts if item.symbol == "BTCUSDT")
    assert btc.change_1h_pct == "5.26"
    assert btc.change_7d_pct == "25.00"
    # 1 次初始 ticker + 2 次锚点 K 线 + 1 次刷新 ticker
    assert len(seen) == 4
    raw_anchors = await redis.hgetall(ANCHORS_KEY)
    assert set(raw_anchors) == {"BTCUSDT", "ETHUSDT"}


async def test_service_degrades_to_stale_on_failure():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    async with httpx.AsyncClient(transport=make_transport([])) as client:
        service = build_service(client, redis)
        first = await service.get_trends(refresh=True)
        assert first.error is None
    async with httpx.AsyncClient(transport=make_transport([], status=500)) as client:
        service = build_service(client, redis)
        stale = await service.get_trends(refresh=True)
    assert stale.quality_status == "STALE"
    assert stale.error is not None and stale.error.code == "PROVIDER_HTTP_ERROR"
    assert [item.symbol for item in stale.contracts] == ["BTCUSDT", "ETHUSDT"]
    assert any("STALE" in warning for warning in stale.warnings)


async def test_service_without_cache_returns_empty_on_failure():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    async with httpx.AsyncClient(transport=make_transport([], status=500)) as client:
        service = build_service(client, redis)
        response = await service.get_trends(refresh=True)
    assert response.contracts == []
    assert response.quality_status == "UNAVAILABLE"
    assert response.error is not None and response.error.code == "PROVIDER_HTTP_ERROR"


async def test_service_returns_fresh_cache_when_refresh_lease_is_held():
    seen: list[httpx.Request] = []
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    async with httpx.AsyncClient(transport=make_transport(seen)) as client:
        service = build_service(client, redis)
        first = await service.get_trends(refresh=True)
        assert first.error is None
        await redis.set(LOCK_KEY, "another-worker")
        during_refresh = await service.get_trends(refresh=True)
        assert len(seen) == 1
    assert during_refresh.error is None
    assert during_refresh.quality_status == "UNKNOWN"
    assert [item.symbol for item in during_refresh.contracts] == ["BTCUSDT", "ETHUSDT"]


async def test_service_reports_in_progress_when_cache_is_stale_and_lease_held():
    seen: list[httpx.Request] = []
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    async with httpx.AsyncClient(transport=make_transport(seen)) as client:
        service = build_service(client, redis)
        seeded = await service.get_trends(refresh=True)
    await redis.set(LOCK_KEY, "another-worker")
    async with httpx.AsyncClient(transport=make_transport(seen)) as client:
        # 用 0 秒陈旧阈值让旧快照离开新鲜窗口，再验证租约占用时的降级语义。
        stale_service = build_service(client, redis, exchange_trends_stale_seconds=0)
        blocked = await stale_service.get_trends(refresh=True)
    assert seeded.error is None
    assert blocked.quality_status == "STALE"
    assert blocked.error is not None and blocked.error.code == "REFRESH_IN_PROGRESS"
    assert len(seen) == 1


async def test_service_disabled_makes_no_request():
    seen: list[httpx.Request] = []
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    async with httpx.AsyncClient(transport=make_transport(seen)) as client:
        service = build_service(client, redis, exchange_trends_enabled=False)
        response = await service.get_trends(refresh=True)
    assert response.error is not None and response.error.code == "OBSERVATION_DISABLED"
    assert seen == []


# ---------- API 与 Worker ----------


async def test_router_requires_auth_and_supports_refresh():
    response = ExchangeTrendsResponse(
        contracts=[], quality_status="UNKNOWN", checked_at=NOW, attempted_at=NOW
    )
    service = SimpleNamespace(get_trends=AsyncMock(return_value=response))
    app = FastAPI()
    app.state.settings = SimpleNamespace(api_token=SecretStr("test-token"))
    app.state.exchange_trends_service = service
    register_exception_handlers(app)
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/api/v1/exchange-trends/bitget/contracts")).status_code == 401
        ok = await client.get("/api/v1/exchange-trends/bitget/contracts", headers=TOKEN)
        assert ok.status_code == 200
        refreshed = await client.post(
            "/api/v1/exchange-trends/bitget/contracts/refresh", headers=TOKEN
        )
        assert refreshed.status_code == 200
    assert service.get_trends.await_args_list[0].kwargs == {"refresh": False}
    assert service.get_trends.await_args_list[1].kwargs == {"refresh": True}


async def test_worker_collects_trends_and_reports_status():
    ok = SimpleNamespace(error=None, contracts=[1, 2, 3])
    assert await collect_trends_once(SimpleNamespace(get_trends=AsyncMock(return_value=ok))) == (
        "success",
        3,
        0,
        "BITGET_TRENDS_UPDATED",
    )
    disabled = SimpleNamespace(
        error=SimpleNamespace(code="OBSERVATION_DISABLED"), contracts=[]
    )
    assert (
        await collect_trends_once(
            SimpleNamespace(get_trends=AsyncMock(return_value=disabled))
        )
    )[0] == "disabled"
    failed = SimpleNamespace(error=SimpleNamespace(code="PROVIDER_TIMEOUT"), contracts=[])
    assert await collect_trends_once(
        SimpleNamespace(get_trends=AsyncMock(return_value=failed))
    ) == ("error", 0, 1, "PROVIDER_TIMEOUT")


def test_registry_registers_trends_collector_when_enabled():
    tasks = registered_tasks(
        session_factory=object(),
        exchange_trends_service=object(),
        settings=Settings(exchange_trends_enabled=True),
    )
    assert TASK_NAME in [task.func.__name__ for task in tasks]
    disabled = registered_tasks(
        session_factory=object(),
        exchange_trends_service=object(),
        settings=Settings(exchange_trends_enabled=False),
    )
    assert TASK_NAME not in [task.func.__name__ for task in disabled]


# ---------- 候选合约池 ----------


async def _candidate_db(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'candidates.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync: Base.metadata.create_all(sync, tables=[ExchangeTrendCandidate.__table__])
        )
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def test_candidate_service_add_list_remove_and_validation(tmp_path):
    engine, factory = await _candidate_db(tmp_path)
    known = {"BTCUSDT", "ETHUSDT", "龙虾USDT"}
    async with factory() as session:
        empty = await candidate_service.list_candidates(session)
        assert empty.count == 0 and empty.candidates == []
        dto, created = await candidate_service.add_candidate(session, " btcusdt ", known)
        assert created is True and dto.symbol == "BTCUSDT"
        again, created_again = await candidate_service.add_candidate(session, "BTCUSDT", known)
        assert created_again is False and again.symbol == "BTCUSDT"
        await candidate_service.add_candidate(session, "龙虾USDT", known)
        await session.commit()
    async with factory() as session:
        listed = await candidate_service.list_candidates(session)
        assert listed.count == 2
        assert {item.symbol for item in listed.candidates} == {"BTCUSDT", "龙虾USDT"}
        with pytest.raises(AppError) as unknown:
            await candidate_service.add_candidate(session, "DOGEUSDT", known)
        assert unknown.value.code == "CONTRACT_NOT_FOUND"
        with pytest.raises(AppError) as unavailable:
            await candidate_service.add_candidate(session, "BTCUSDT", None)
        assert unavailable.value.code == "TRENDS_SNAPSHOT_UNAVAILABLE"
        with pytest.raises(AppError) as invalid:
            await candidate_service.add_candidate(session, "bad-symbol", known)
        assert invalid.value.code == "INVALID_CANDIDATE_SYMBOL"
        await candidate_service.remove_candidate(session, "btcusdt")
        await session.commit()
    async with factory() as session:
        listed = await candidate_service.list_candidates(session)
        assert [item.symbol for item in listed.candidates] == ["龙虾USDT"]
        with pytest.raises(AppError) as missing:
            await candidate_service.remove_candidate(session, "BTCUSDT")
        assert missing.value.code == "CANDIDATE_NOT_FOUND"
    await engine.dispose()


async def test_candidate_router_requires_auth_and_supports_crud(tmp_path):
    engine, factory = await _candidate_db(tmp_path)
    trends = SimpleNamespace(
        get_trends=AsyncMock(),
        known_symbols=AsyncMock(return_value={"BTCUSDT", "龙虾USDT"}),
    )
    app = FastAPI()
    app.state.settings = SimpleNamespace(api_token=SecretStr("test-token"))
    app.state.exchange_trends_service = trends
    app.state.engine = engine
    app.state.session_factory = factory
    register_exception_handlers(app)
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        path = "/api/v1/exchange-trends/bitget/candidates"
        assert (await client.get(path)).status_code == 401
        listed = await client.get(path, headers=TOKEN)
        assert listed.status_code == 200 and listed.json()["count"] == 0
        created = await client.post(path, json={"symbol": "龙虾USDT"}, headers=TOKEN)
        assert created.status_code == 201 and created.json()["symbol"] == "龙虾USDT"
        duplicate = await client.post(path, json={"symbol": "龙虾USDT"}, headers=TOKEN)
        assert duplicate.status_code == 200
        await client.post(path, json={"symbol": "BTCUSDT"}, headers=TOKEN)
        unknown = await client.post(path, json={"symbol": "DOGEUSDT"}, headers=TOKEN)
        assert unknown.status_code == 404
        listed = await client.get(path, headers=TOKEN)
        assert listed.status_code == 200 and listed.json()["count"] == 2
        removed = await client.delete(f"{path}/龙虾USDT", headers=TOKEN)
        assert removed.status_code == 204
        listed = await client.get(path, headers=TOKEN)
        assert [item["symbol"] for item in listed.json()["candidates"]] == ["BTCUSDT"]
        missing = await client.delete(f"{path}/ETHUSDT", headers=TOKEN)
        assert missing.status_code == 404
    await engine.dispose()


def test_0021_migration_creates_candidate_table_and_guards_downgrade(tmp_path):
    from pathlib import Path

    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config

    root = Path(__file__).resolve().parents[1]
    path = tmp_path / "candidate-migration.db"
    config = Config(str(root / "alembic.ini"))
    config.attributes["connection_url"] = f"sqlite+aiosqlite:///{path}"
    command.upgrade(config, "head")
    engine = sa.create_engine(f"sqlite:///{path}")
    with engine.begin() as connection:
        assert connection.scalar(sa.text("SELECT version_num FROM alembic_version")) == "0021"
        columns = {
            row[1]
            for row in connection.execute(sa.text("PRAGMA table_info(t_exchange_trend_candidate)"))
        }
        assert {"id", "symbol", "created_at"} <= columns
        insert = sa.text(
            "INSERT INTO t_exchange_trend_candidate (id, symbol, created_at) "
            "VALUES (:id, :symbol, '2026-12-18 03:00:00')"
        )
        connection.execute(insert, {"id": "c1", "symbol": "BTCUSDT"})
        with pytest.raises(sa.exc.IntegrityError):
            connection.execute(insert, {"id": "c2", "symbol": "BTCUSDT"})
    engine.dispose()
    with pytest.raises(RuntimeError, match="拒绝降级"):
        command.downgrade(config, "0020")

