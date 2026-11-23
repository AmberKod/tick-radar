import asyncio
import sqlite3
from datetime import UTC, date, datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cross_market.modules.portfolio.application import fx
from cross_market.modules.portfolio.application.fx_schemas import FxLatestResponse
from cross_market.modules.portfolio.domain.fx import fx_cross_rate
from cross_market.modules.portfolio.infrastructure.frankfurter import (
    MAX_BODY_BYTES,
    SOURCE_URL,
    FxSourceInvalid,
    FxSourceUnavailable,
    fetch_latest,
    parse_body,
)
from cross_market.modules.portfolio.interfaces.fx import router
from cross_market.shared.config import Settings
from cross_market.shared.exceptions import AppError, register_exception_handlers

ROOT = Path(__file__).resolve().parents[1]
URL = "/api/v1/portfolio/fx"
TOKEN = {"Authorization": "Bearer test-token"}
FRIDAY = date(2026, 11, 20)
SUNDAY = datetime(2026, 11, 22, 1, tzinfo=UTC)


def body(day=FRIDAY, usd="1.099", *, amount="1.0"):
    prefix = f'"amount":{amount},' if amount is not None else ""
    return (
        '{' + prefix + f'"base":"EUR","date":"{day.isoformat()}",'
        f'"rates":{{"CNY":7.3388,"HKD":8.615,"USD":{usd}}}}}'
    ).encode()


@pytest.fixture
def db_url(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'fx.db'}"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = url
    command.upgrade(config, "head")
    return url


@pytest.fixture
async def sessions(db_url):
    engine = create_async_engine(db_url)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def test_source_decimal_and_cross_rate():
    raw = body(usd="1.09900000000000000000000000001", amount=None)
    snapshot = parse_body(raw, SUNDAY)
    assert snapshot.raw_body == raw.decode()
    assert snapshot.raw_sha256 == sha256(raw).hexdigest()
    assert snapshot.eur_rates["USD"] == "1.09900000000000000000000000001"
    assert fx_cross_rate(snapshot.eur_rates, "USD", "CNY") == "6.677707006369"
    assert fx_cross_rate(snapshot.eur_rates, "EUR", "HKD") == "8.615000000000"
    assert fx_cross_rate({}, "CNY", "CNY") == "1.000000000000"
    assert fx_cross_rate({"USD": "1.0000000000005"}, "EUR", "USD") == "1.000000000000"
    assert fx_cross_rate({"USD": "1.0000000000015"}, "EUR", "USD") == "1.000000000002"


def test_naive_time_is_rejected():
    with pytest.raises(ValueError, match="时区"):
        parse_body(body(), SUNDAY.replace(tzinfo=None))
    with pytest.raises(ValidationError, match="timezone"):
        FxLatestResponse(
            batch=None, checked_at=SUNDAY.replace(tzinfo=None), age_days=None,
            status="UNAVAILABLE", warnings=[],
        )
    offset = timezone(timedelta(hours=8))
    assert parse_body(body(), SUNDAY.astimezone(offset)).fetched_at == SUNDAY


@pytest.mark.parametrize(
    "raw",
    [
        body().replace(b'"base":"EUR"', b'"base":"USD"'),
        body().replace(b'"base":"EUR"', b'"base":"EUR","base":"EUR"'),
        body().replace(b'"USD":1.099', b'"USD":1.099,"USD":1.099'),
        body().replace(b',"USD":1.099', b''),
        body().replace(b'"USD":1.099', b'"USD":1.099,"JPY":100'),
        body(amount="2"),
        body(amount="true"),
        body(date(2026, 11, 23)),
        body().replace(b'2026-11-20', b'20261120'),
        body().replace(b'2026-11-20', b'2026-02-30'),
        b'[]',
        b'\xff',
        *[body(usd=value) for value in (
            "NaN", "Infinity", "-Infinity", "true", '"1"', "-1", "0", "1e-13", "1000001",
        )],
    ],
)
def test_invalid_source_body(raw):
    with pytest.raises(FxSourceInvalid):
        parse_body(raw, SUNDAY)


async def test_redirect_never_followed():
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(302, headers={"Location": "https://example.invalid/redirect"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond), follow_redirects=True
    ) as client:
        with pytest.raises(FxSourceUnavailable):
            await fetch_latest(client)
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "GET"
    assert request.url.copy_with(query=None) == httpx.URL(SOURCE_URL).copy_with(query=None)
    assert dict(request.url.params) == {"base": "EUR", "symbols": "CNY,HKD,USD"}
    assert request.extensions["timeout"]["connect"] == 2
    assert request.extensions["timeout"]["read"] == 6


async def test_stream_body_limit():
    class Chunks(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b" " * MAX_BODY_BYTES
            yield b" "
            pytest.fail("超过上限后继续读取")

    transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=Chunks()))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(FxSourceInvalid):
            await fetch_latest(client)
    raw = body()
    assert parse_body(raw.ljust(MAX_BODY_BYTES), SUNDAY).reference_date == FRIDAY


async def test_unique_batches_and_rollback(sessions):
    original = parse_body(body(), SUNDAY)
    duplicate = parse_body(body(usd="10990e-4"), SUNDAY + timedelta(seconds=1))

    async def store(snapshot):
        async with sessions.begin() as session:
            row = await fx.save_batch(session, snapshot)
            return row.id, row.fetched_at

    results = await asyncio.gather(store(original), store(duplicate))
    assert results[0] == results[1]
    assert results[0][1] in {original.fetched_at, duplicate.fetched_at}

    revision = parse_body(body(usd="1.0991"), SUNDAY + timedelta(seconds=2))
    async with sessions() as session:
        await fx.save_batch(session, revision)
        await session.rollback()
    async with sessions() as session:
        assert (await fx.history(session)).total == 1

    assert await store(parse_body(body(usd="1.0990"), SUNDAY + timedelta(days=1))) == results[0]
    revision_id, _ = await store(revision)
    prior_id, _ = await store(
        parse_body(body(FRIDAY - timedelta(days=1)), SUNDAY + timedelta(days=2))
    )
    async with sessions() as session:
        assert (await fx.latest(session)).batch.id == revision_id
        page = await fx.history(session, page=2, page_size=1)
        assert (page.page, page.page_size, page.total) == (2, 1, 3)
        assert page.items[0].id == results[0][0]
        assert (await fx.history(session, page=3, page_size=1)).items[0].id == prior_id


async def test_latest_uses_utc_calendar_age(sessions, monkeypatch):
    class Clock(datetime):
        current = SUNDAY

        @classmethod
        def now(cls, tz):
            return cls.current.astimezone(tz)

    monkeypatch.setattr(fx, "datetime", Clock)
    async with sessions.begin() as session:
        await fx.save_batch(session, parse_body(body(), SUNDAY))
    async with sessions() as session:
        for age, status in ((2, "REFERENCE"), (7, "REFERENCE"), (8, "STALE")):
            Clock.current = datetime(2026, 11, 20, tzinfo=UTC) + timedelta(days=age)
            value = await fx.latest(session)
            assert (value.age_days, value.status) == (age, status)
            assert value.checked_at == Clock.current
            assert value.batch.reference_date == FRIDAY
            assert value.batch.fetched_at == SUNDAY
            assert value.warnings


async def test_refresh_busy_and_attempt_clock(sessions, monkeypatch):
    started = asyncio.Event()
    release = asyncio.Event()
    clock = 100.0

    async def respond(request):
        started.set()
        await release.wait()
        return httpx.Response(200, content=b"invalid JSON")

    monkeypatch.setattr(fx, "monotonic", lambda: clock)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        service = fx.FxRateService(client)
        async with sessions() as first_session, sessions() as second_session:
            first = asyncio.create_task(service.refresh(first_session))
            await started.wait()
            try:
                clock = 159.0
                with pytest.raises(AppError) as busy:
                    await service.refresh(second_session)
                assert (busy.value.status, busy.value.code) == (409, "FX_REFRESH_BUSY")
            finally:
                release.set()
                with pytest.raises(AppError) as bad:
                    await first
                assert bad.value.code == "FX_SOURCE_INVALID"
            with pytest.raises(AppError) as cooldown:
                await service.refresh(second_session)
            assert (cooldown.value.status, cooldown.value.code) == (429, "FX_REFRESH_COOLDOWN")
            clock = 160.0
            with pytest.raises(AppError) as retry:
                await service.refresh(second_session)
            assert retry.value.code == "FX_SOURCE_INVALID"


def test_fx_routes_are_read_only_and_failures_keep_archive(db_url, monkeypatch):
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(app):
        engine = create_async_engine(db_url)
        app.state.engine = engine
        app.state.session_factory = async_sessionmaker(engine, expire_on_commit=False)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as shared_client:
            app.state.fx_service = fx.FxRateService(shared_client)
            try:
                yield
            finally:
                await engine.dispose()

    raw = body(datetime.now(UTC).date() - timedelta(days=8), usd="1.09900000000000000001")
    responses = [httpx.Response(200, content=raw), httpx.Response(200, content=b"secret invalid")]
    calls = []
    clock = 100.0

    async def respond(request):
        calls.append(request)
        if not responses:
            raise httpx.ConnectError("secret source address", request=request)
        return responses.pop(0)

    monkeypatch.setattr(fx, "monotonic", lambda: clock)
    app = FastAPI(lifespan=lifespan)
    app.state.settings = Settings(api_token="test-token")
    register_exception_handlers(app)
    app.include_router(router)
    with TestClient(app) as client:
        for method, route in ((client.get, "/latest"), (client.get, "/history"),
                              (client.post, "/refresh")):
            assert method(URL + route).status_code == 401
        empty = client.get(URL + "/latest", headers=TOKEN).json()
        assert (empty["status"], empty["batch"], empty["age_days"]) == ("UNAVAILABLE", None, None)
        assert client.get(URL + "/history", headers=TOKEN).json()["total"] == 0
        assert client.get(URL + "/history?page_size=101", headers=TOKEN).status_code == 422
        assert calls == []

        refreshed = client.post(URL + "/refresh", headers=TOKEN)
        assert refreshed.status_code == 200, refreshed.text
        payload = refreshed.json()
        batch = payload["batch"]
        assert payload["observation_only"] is True
        assert (payload["status"], payload["age_days"]) == ("STALE", 8)
        assert batch["source_url"] == SOURCE_URL
        assert batch["eur_rates"]["USD"] == "1.09900000000000000001"
        assert batch["fetched_at"].endswith("Z")

        clock += 60
        bad = client.post(URL + "/refresh", headers=TOKEN)
        assert (bad.status_code, bad.json()["code"]) == (502, "FX_SOURCE_INVALID")
        assert "secret" not in bad.text
        cooldown = client.post(URL + "/refresh", headers=TOKEN)
        assert (cooldown.status_code, cooldown.json()["code"]) == (429, "FX_REFRESH_COOLDOWN")
        assert len(calls) == 2
        clock += 60
        failed = client.post(URL + "/refresh", headers=TOKEN)
        assert (failed.status_code, failed.json()["code"]) == (503, "FX_SOURCE_UNAVAILABLE")
        assert "secret" not in failed.text
        assert client.get(URL + "/latest", headers=TOKEN).json()["batch"] == batch
        history = client.get(URL + "/history", headers=TOKEN).json()
        assert history == {"items": [batch], "page": 1, "page_size": 20, "total": 1}
        assert len(calls) == 3

        with sqlite3.connect(app.state.engine.url.database) as connection:
            assert connection.execute(
                "SELECT raw_body, raw_sha256 FROM t_fx_rate_batch"
            ).fetchall() == [(raw.decode(), sha256(raw).hexdigest())]
