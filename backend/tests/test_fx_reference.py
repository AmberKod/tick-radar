import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_fx import body
from test_fx import db_url as db_url
from test_fx import sessions as sessions

from cross_market.apps.api.main import create_app
from cross_market.modules.portfolio.application import fx
from cross_market.modules.portfolio.application.fx_schemas import (
    FxReferenceRequest,
    FxReferenceResponse,
)
from cross_market.modules.portfolio.infrastructure.frankfurter import (
    MAX_BODY_BYTES,
    SOURCE_URL,
    FxSourceInvalid,
    FxSourceSnapshot,
    FxSourceUnavailable,
    fetch_reference,
    parse_body,
)
from cross_market.shared.config import Settings
from cross_market.shared.exceptions import AppError

URL = "/api/v1/portfolio/fx"
TOKEN = {"Authorization": "Bearer test-token"}
FRIDAY = date(2020, 1, 3)
SUNDAY = date(2020, 1, 5)
FETCHED_AT = datetime(2020, 1, 6, tzinfo=UTC)
HISTORICAL_URL = "https://api.frankfurter.dev/v1/2020-01-05?base=EUR&symbols=CNY,HKD,USD"


def test_request_accepts_iso_string_and_minimum():
    assert FxReferenceRequest(reference_date="1999-01-04").reference_date == date(1999, 1, 4)
    today = datetime.now(UTC).date()
    assert FxReferenceRequest(reference_date=today.isoformat()).reference_date == today


@pytest.mark.parametrize(
    "value",
    [
        "1999-01-03", "2020-02-30", "20200105", "2020-W01-7", "2020-1-5",
        "2020-01-05T00:00:00Z", " 2020-01-05", 1578182400, True, None,
        SUNDAY, FETCHED_AT, (datetime.now(UTC).date() + timedelta(days=1)).isoformat(),
    ],
)
def test_request_rejects_coercions_invalid_and_future_dates(value):
    with pytest.raises(ValidationError):
        FxReferenceRequest(reference_date=value)


def test_request_forbids_extra_fields():
    with pytest.raises(ValidationError):
        FxReferenceRequest(reference_date="2020-01-05", source_url="https://example.invalid")


def test_snapshot_positional_compatibility_and_default_url():
    parsed = parse_body(body(FRIDAY), FETCHED_AT)
    positional = FxSourceSnapshot(
        parsed.reference_date, parsed.eur_rates, parsed.raw_body,
        parsed.raw_sha256, parsed.fetched_at,
    )
    assert positional == parsed
    assert parsed.source_url == SOURCE_URL


@pytest.mark.parametrize("returned", [SUNDAY, FRIDAY, SUNDAY - timedelta(days=7)])
async def test_historical_fetch_fixed_source_and_allowed_fallback(returned):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(200, content=body(returned))

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        snapshot = await fetch_reference(client, SUNDAY)
    assert snapshot.reference_date == returned
    assert snapshot.source_url == HISTORICAL_URL
    assert snapshot.raw_body == body(returned).decode()
    assert snapshot.fetched_at.utcoffset() == timedelta(0)
    assert len(calls) == 1
    request = calls[0]
    assert request.method == "GET"
    assert str(request.url.copy_with(query=None)) == HISTORICAL_URL.split("?")[0]
    assert dict(request.url.params) == {"base": "EUR", "symbols": "CNY,HKD,USD"}
    assert request.headers["accept"] == "application/json"
    assert request.headers["accept-encoding"] == "identity"
    assert request.extensions["timeout"] == {"connect": 2, "read": 6, "write": 6, "pool": 6}


@pytest.mark.parametrize("returned", [SUNDAY + timedelta(days=1), SUNDAY - timedelta(days=8)])
async def test_historical_fetch_rejects_later_or_too_old_reference(returned):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=body(returned)))
    ) as client:
        with pytest.raises(FxSourceInvalid):
            await fetch_reference(client, SUNDAY)


@pytest.mark.parametrize("requested", [date(1999, 1, 3), date.max, "2020-01-05", FETCHED_AT])
async def test_historical_fetch_rejects_invalid_input_without_http(requested):
    def respond(_):
        pytest.fail("无效日期不应访问外部来源")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ValueError):
            await fetch_reference(client, requested)


@pytest.mark.parametrize("status", [302, 404, 500])
async def test_historical_http_errors_and_redirects_are_bounded(status):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(
            status, headers={"Location": "https://example.invalid/secret"}, content=b"secret"
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond), follow_redirects=True
    ) as client:
        with pytest.raises(FxSourceUnavailable):
            await fetch_reference(client, SUNDAY)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "raw",
    [
        b"invalid", body(FRIDAY).replace(b'"base":"EUR"', b'"base":"EUR","base":"EUR"'),
        body(FRIDAY, usd="NaN"), body(FRIDAY, usd='"1.2"'),
        body(FRIDAY).replace(b'"USD":1.099', b'"USD":1.099,"JPY":120'),
    ],
)
async def test_historical_fetch_keeps_strict_parser(raw):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=raw))
    ) as client:
        with pytest.raises(FxSourceInvalid):
            await fetch_reference(client, SUNDAY)


async def test_historical_stream_stops_at_body_limit():
    class Chunks(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b" " * MAX_BODY_BYTES
            yield b" "
            pytest.fail("超限后不应继续读取")

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=Chunks()))
    ) as client:
        with pytest.raises(FxSourceInvalid):
            await fetch_reference(client, SUNDAY)


async def test_historical_fetch_rejects_encoded_response():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, headers={"Content-Encoding": "unsupported"})
        )
    ) as client:
        with pytest.raises(FxSourceInvalid):
            await fetch_reference(client, SUNDAY)


async def test_historical_fetch_timeout_is_sanitizable():
    def respond(request):
        raise httpx.ReadTimeout("secret", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(FxSourceUnavailable):
            await fetch_reference(client, SUNDAY)


@pytest.mark.parametrize("historical_first", [False, True])
async def test_duplicate_preserves_first_url_raw_and_fetched_at(sessions, historical_first):
    original = parse_body(body(FRIDAY, usd="1.0990"), FETCHED_AT)
    historical = replace(original, source_url=HISTORICAL_URL)
    first = historical if historical_first else original
    second = replace(
        parse_body(body(FRIDAY, usd="1099e-3"), FETCHED_AT + timedelta(hours=1)),
        source_url=SOURCE_URL if historical_first else HISTORICAL_URL,
    )
    async with sessions.begin() as session:
        stored = await fx.save_batch(session, first)
        first_id = stored.id
    async with sessions.begin() as session:
        duplicate = await fx.save_batch(session, second)
        assert duplicate.id == first_id
        assert duplicate.source_url == first.source_url
        assert duplicate.raw_body == first.raw_body
        assert duplicate.raw_sha256 == first.raw_sha256
        assert duplicate.fetched_at == first.fetched_at
    async with sessions() as session:
        assert (await fx.history(session)).total == 1


async def test_reference_returns_own_batch_keeps_newer_latest_and_caller_rollback(sessions):
    async with sessions.begin() as session:
        newer = await fx.save_batch(session, parse_body(body(date(2020, 1, 6)), FETCHED_AT))
        newer_id = newer.id
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=body(FRIDAY)))
    ) as client:
        async with sessions() as session:
            response = await fx.FxRateService(client).archive_reference(session, SUNDAY)
            assert response.requested_date == SUNDAY
            assert response.batch.reference_date == FRIDAY
            assert response.batch.source_url == HISTORICAL_URL
            assert response.observation_only is True
            assert response.checked_at.utcoffset() == timedelta(0)
            assert any("当时已知" in warning for warning in response.warnings)
            assert any("当前或未来" in warning for warning in response.warnings)
            assert any("7 个自然日" in warning for warning in response.warnings)
            assert (await fx.latest(session)).batch.id == newer_id
            assert (await fx.history(session)).total == 2
            await session.rollback()
    async with sessions() as session:
        assert (await fx.history(session)).total == 1
        assert (await fx.latest(session)).batch.id == newer_id


@pytest.mark.parametrize("historical_first", [True, False])
async def test_refresh_and_reference_share_failure_cooldown(
    sessions, monkeypatch, historical_first
):
    clock = 100.0
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(404, content=b"secret")

    monkeypatch.setattr(fx, "monotonic", lambda: clock)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        service = fx.FxRateService(client)
        async with sessions() as session:
            async def attempt(historical):
                if historical:
                    return await service.archive_reference(session, SUNDAY)
                return await service.refresh(session)

            with pytest.raises(AppError) as failed:
                await attempt(historical_first)
            assert (failed.value.status, failed.value.code) == (503, "FX_SOURCE_UNAVAILABLE")
            clock = 159.99
            with pytest.raises(AppError) as cooldown:
                await attempt(not historical_first)
            assert (cooldown.value.status, cooldown.value.code) == (429, "FX_REFRESH_COOLDOWN")
            assert len(calls) == 1
            clock = 160.0
            with pytest.raises(AppError) as retry:
                await attempt(not historical_first)
            assert retry.value.status == 503
            assert len(calls) == 2
            assert (await fx.history(session)).total == 0


async def test_reference_and_refresh_share_lock_and_start_clock(sessions, monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()
    clock = 100.0

    async def respond(_):
        started.set()
        await release.wait()
        return httpx.Response(200, content=b"secret invalid")

    monkeypatch.setattr(fx, "monotonic", lambda: clock)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        service = fx.FxRateService(client)
        async with sessions() as first_session, sessions() as second_session:
            pending = asyncio.create_task(service.archive_reference(first_session, SUNDAY))
            await started.wait()
            try:
                clock = 159.0
                for operation in (
                    lambda: service.refresh(second_session),
                    lambda: service.archive_reference(second_session, SUNDAY),
                ):
                    with pytest.raises(AppError) as busy:
                        await operation()
                    assert (busy.value.status, busy.value.code) == (409, "FX_REFRESH_BUSY")
            finally:
                release.set()
                with pytest.raises(AppError) as failed:
                    await pending
                assert (failed.value.status, failed.value.code) == (502, "FX_SOURCE_INVALID")
            with pytest.raises(AppError) as cooldown:
                await service.refresh(second_session)
            assert cooldown.value.status == 429
            clock = 160.0
            with pytest.raises(AppError) as retry:
                await service.refresh(second_session)
            assert retry.value.status == 502


async def test_service_rejects_future_without_spending_budget(sessions):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(200, content=body(FRIDAY))

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        service = fx.FxRateService(client)
        async with sessions() as session:
            with pytest.raises(AppError) as invalid:
                await service.archive_reference(
                    session, datetime.now(UTC).date() + timedelta(days=1)
                )
            assert invalid.value.status == 422
            assert calls == []
            assert (await service.archive_reference(session, SUNDAY)).batch.reference_date == FRIDAY


def test_response_requires_aware_time_and_observation_only():
    batch = {
        "id": "test", "source": "FRANKFURTER_ECB_REFERENCE", "source_url": HISTORICAL_URL,
        "reference_date": FRIDAY, "pivot_currency": "EUR",
        "eur_rates": {"CNY": "7", "HKD": "8", "USD": "1"}, "fetched_at": FETCHED_AT,
    }
    values = dict(requested_date=SUNDAY, batch=batch, checked_at=FETCHED_AT, warnings=[])
    with pytest.raises(ValidationError):
        FxReferenceResponse(**{**values, "checked_at": FETCHED_AT.replace(tzinfo=None)})
    with pytest.raises(ValidationError):
        FxReferenceResponse(**values, observation_only=False)


def test_main_app_reference_auth_validation_commit_and_read_only_gets(db_url, monkeypatch):
    calls = []
    clock = 100.0
    responses = [httpx.Response(200, content=body(FRIDAY)), httpx.Response(404, content=b"secret")]

    def respond(request):
        calls.append(request)
        return responses.pop(0)

    @asynccontextmanager
    async def lifespan(app):
        engine = create_async_engine(db_url)
        app.state.engine = engine
        app.state.session_factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as source:
                app.state.fx_service = fx.FxRateService(source)
                yield
        finally:
            await engine.dispose()

    monkeypatch.setattr(fx, "monotonic", lambda: clock)
    app = create_app(Settings(api_token="test-token"))
    app.router.lifespan_context = lifespan
    with TestClient(app) as client:
        unauthorized = client.post(URL + "/reference", json={"reference_date": "2020-01-05"})
        assert unauthorized.status_code == 401
        tomorrow = (datetime.now(UTC).date() + timedelta(days=1)).isoformat()
        for payload in (
            {"reference_date": tomorrow}, {"reference_date": "20200105"},
            {"reference_date": "2020-02-30"}, {"reference_date": "1999-01-03"},
            {"reference_date": 1578182400}, {"reference_date": "2020-01-05", "url": "secret"}, {},
        ):
            assert client.post(URL + "/reference", headers=TOKEN, json=payload).status_code == 422
        assert calls == []
        assert client.get(URL + "/latest", headers=TOKEN).json()["batch"] is None
        assert client.get(URL + "/history", headers=TOKEN).json()["total"] == 0
        assert calls == []
        archived = client.post(
            URL + "/reference", headers=TOKEN, json={"reference_date": "2020-01-05"}
        )
        assert archived.status_code == 200, archived.text
        payload = archived.json()
        assert payload["requested_date"] == "2020-01-05"
        assert payload["batch"]["reference_date"] == "2020-01-03"
        assert payload["batch"]["source_url"] == HISTORICAL_URL
        assert payload["checked_at"].endswith("Z")
        assert payload["observation_only"] is True
        assert payload["warnings"]
        assert client.get(URL + "/latest", headers=TOKEN).json()["batch"] == payload["batch"]
        assert client.get(URL + "/history", headers=TOKEN).json()["items"] == [payload["batch"]]
        assert len(calls) == 1
        assert client.post(URL + "/refresh", headers=TOKEN).status_code == 429
        clock = 160.0
        unavailable = client.post(
            URL + "/reference", headers=TOKEN, json={"reference_date": "2020-01-05"}
        )
        assert unavailable.status_code == 503
        assert unavailable.json()["code"] == "FX_SOURCE_UNAVAILABLE"
        assert "secret" not in unavailable.text
        assert client.get(URL + "/latest", headers=TOKEN).json()["batch"] == payload["batch"]
        assert client.get(URL + "/history", headers=TOKEN).json()["total"] == 1
        assert len(calls) == 2
