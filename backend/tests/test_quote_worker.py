import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fakeredis.aioredis import FakeRedis

from cross_market.apps.worker.quote_collector import TASK_KEY, collect_once, quote_collector
from cross_market.apps.worker.runtime import WorkerRuntime
from cross_market.apps.worker.task_registry import registered_tasks

# `main.run()` 里 `market_data.application.minute` 是惰性导入，而下面的用例会把
# `httpx.AsyncClient` 换成替身——该模块的类体注解 `httpx.AsyncClient | None` 会因此炸掉。
# 这里提前导入，让注解在打补丁之前求值，测试单独跑与整套跑结果一致。
from cross_market.modules.market_data.application.minute import (  # noqa: F401
    MinuteHistoryService,
)
from cross_market.shared.config import Settings


def settings(**overrides):
    values = Settings().model_dump()
    values.update(
        market_observation_enabled=True,
        quote_refresh_interval_seconds=0.01,
        quote_max_symbols=50,
        worker_heartbeat_interval_seconds=0.01,
        notification_channels=(),
    )
    values.update(overrides)
    return SimpleNamespace(**values)


@asynccontextmanager
async def session_factory():
    yield object()


def quote(symbol="CN:600000", **overrides):
    values = dict(
        symbol=symbol,
        price="10",
        error=None,
        quality_status="UNKNOWN",
        received_at=datetime.now(UTC),
    )
    values.update(overrides)
    return SimpleNamespace(**values)


async def run_round(redis, worker, targets, quotes, *, refresh_receipts=True):
    async def get_quotes(*args, **kwargs):
        received = [
            SimpleNamespace(**(vars(item) | {"received_at": datetime.now(UTC)}))
            if refresh_receipts
            else item
            for item in quotes
        ]
        return SimpleNamespace(quotes=received)

    service = SimpleNamespace(get_quotes=AsyncMock(side_effect=get_quotes))
    listed = AsyncMock(return_value=targets)
    worker.stop_event.clear()
    original_eval = redis.eval

    async def eval_and_stop(*args):
        result = await original_eval(*args)
        worker.stop_event.set()
        return result

    redis.eval = eval_and_stop
    try:
        await quote_collector(
            worker, session_factory=session_factory, list_targets=listed, quote_service=service
        )
    finally:
        redis.eval = original_eval
    return json.loads(await redis.get(TASK_KEY)), service


async def test_empty_targets_idle_then_success_then_partial_preserves_success():
    async with FakeRedis(decode_responses=True) as redis:
        worker = WorkerRuntime(redis, settings())
        await redis.set(worker.settings.worker_lock_key, worker.owner)
        payload, service = await run_round(redis, worker, [], [])
        assert payload["state"] == "idle"
        assert payload["last_success_at"] is None
        service.get_quotes.assert_not_awaited()
        payload, service = await run_round(redis, worker, ["CN:600000"], [quote()])
        assert payload["state"] == "success"
        last_success = payload["last_success_at"]
        assert last_success
        service.get_quotes.assert_awaited_once_with(
            ["CN:600000"],
            refresh=True,
            publication_guard=(worker.settings.worker_lock_key, worker.owner),
        )
        payload, _ = await run_round(
            redis, worker, ["CN:600000"], [quote(error=SimpleNamespace(code="UPSTREAM"))]
        )
        assert payload["state"] == "partial"
        assert payload["error_count"] == 1
        assert payload["last_success_at"] == last_success
        payload, _ = await run_round(redis, worker, [], [])
        assert payload["last_success_at"] == last_success
        assert 0 < await redis.ttl(TASK_KEY) <= 120


@pytest.mark.parametrize(
    "receipt,expected_errors",
    [
        ("missing", 1),
        ("none", 1),
        ("naive", 1),
        ("before_start", 1),
        ("future", 1),
        ("at_start", 0),
        ("future_boundary", 0),
    ],
)
async def test_collect_once_requires_this_round_aware_receipt(
    monkeypatch, receipt, expected_errors
):
    from cross_market.apps.worker import quote_collector as collector

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed

    fixed = Clock(2026, 1, 5, 2, tzinfo=UTC)
    monkeypatch.setattr(collector, "datetime", Clock)
    receipts = {
        "none": None,
        "naive": fixed.replace(tzinfo=None),
        "before_start": fixed - timedelta(microseconds=1),
        "future": fixed + timedelta(seconds=5, microseconds=1),
        "at_start": fixed,
        "future_boundary": fixed + timedelta(seconds=5),
    }

    async def get_quotes(*args, **kwargs):
        item = quote(source_time=fixed - timedelta(days=1))
        if receipt == "missing":
            del item.received_at
        else:
            item.received_at = receipts[receipt]
        return SimpleNamespace(quotes=[item])

    result = await collect_once(
        session_factory,
        AsyncMock(return_value=["CN:600000"]),
        SimpleNamespace(get_quotes=get_quotes),
        50,
    )
    assert result == (
        "partial" if expected_errors else "success",
        1,
        expected_errors,
        "QUOTE_INCOMPLETE" if expected_errors else "OBSERVATION_UPDATED",
    )


async def test_old_and_mixed_cached_receipts_preserve_last_success():
    async with FakeRedis(decode_responses=True) as redis:
        worker = WorkerRuntime(redis, settings())
        await redis.set(worker.settings.worker_lock_key, worker.owner)
        payload, _ = await run_round(redis, worker, ["CN:600000"], [quote()])
        last_success = payload["last_success_at"]
        old = quote(received_at=datetime.now(UTC) - timedelta(minutes=1))
        for targets, items in [
            (["CN:600000"], [old]),
            (
                ["CN:600000", "HK:00700"],
                [old, quote("HK:00700", received_at=datetime.now(UTC) + timedelta(seconds=1))],
            ),
        ]:
            payload, _ = await run_round(
                redis, worker, targets, items, refresh_receipts=False
            )
            assert payload["state"] == "partial"
            assert payload["error_count"] == 1
            assert payload["last_success_at"] == last_success
            assert payload["detail"] == "QUOTE_INCOMPLETE"


@pytest.mark.parametrize("quality", ["UNKNOWN", "MARKET_CLOSED", "STALE"])
async def test_same_price_and_source_time_can_be_received_again(quality):
    async with FakeRedis(decode_responses=True) as redis:
        worker = WorkerRuntime(redis, settings())
        await redis.set(worker.settings.worker_lock_key, worker.owner)
        item = quote(
            quality_status=quality,
            source_time=datetime.now(UTC) - timedelta(days=1),
        )
        for _ in range(2):
            payload, _ = await run_round(redis, worker, [item.symbol], [item])
            assert payload["state"] == ("partial" if quality == "STALE" else "success")


@pytest.mark.parametrize("price", [None, "0", "-1", "NaN", "Infinity", "wrong"])
async def test_invalid_prices_never_succeed(price):
    async with FakeRedis(decode_responses=True) as redis:
        worker = WorkerRuntime(redis, settings())
        await redis.set(worker.settings.worker_lock_key, worker.owner)
        payload, _ = await run_round(redis, worker, ["CN:600000"], [quote(price=price)])
        assert payload["state"] == "partial"
        assert payload["last_success_at"] is None


async def test_stale_and_missing_quotes_are_partial():
    async with FakeRedis(decode_responses=True) as redis:
        worker = WorkerRuntime(redis, settings())
        await redis.set(worker.settings.worker_lock_key, worker.owner)
        payload, _ = await run_round(
            redis, worker, ["CN:600000", "HK:00700"], [quote(quality_status="STALE")]
        )
        assert payload["error_count"] == 2
        assert payload["state"] == "partial"


async def test_status_write_is_owner_fenced():
    async with FakeRedis(decode_responses=True) as redis:
        worker = WorkerRuntime(redis, settings())
        await redis.set(worker.settings.worker_lock_key, "replacement")
        await redis.set(TASK_KEY, "replacement-status")
        with pytest.raises(RuntimeError, match="所有权"):
            await run_round(redis, worker, [], [])
        assert await redis.get(TASK_KEY) == "replacement-status"


async def test_callback_failure_retries_without_leaking_secrets():
    async with FakeRedis(decode_responses=True) as redis:
        worker = WorkerRuntime(redis, settings())
        await redis.set(worker.settings.worker_lock_key, worker.owner)
        seen = []
        original_eval = redis.eval

        async def capture(*args):
            result = await original_eval(*args)
            seen.append(json.loads(await redis.get(TASK_KEY)))
            if len(seen) == 2:
                worker.stop_event.set()
            return result

        redis.eval = capture
        listed = AsyncMock(side_effect=[RuntimeError("password=secret-value"), []])
        await asyncio.wait_for(
            quote_collector(
                worker, session_factory=session_factory, list_targets=listed, quote_service=None
            ),
            1,
        )
        assert [item["state"] for item in seen] == ["error", "idle"]
        assert seen[0]["detail"] == "COLLECTION_FAILED"
        assert "secret-value" not in json.dumps(seen)


async def test_slow_query_has_deadline_and_closes_session():
    async with FakeRedis(decode_responses=True) as redis:
        worker = WorkerRuntime(redis, settings())
        await redis.set(worker.settings.worker_lock_key, worker.owner)
        closed = asyncio.Event()

        @asynccontextmanager
        async def tracked_session():
            try:
                yield object()
            finally:
                closed.set()

        async def slow(*args, **kwargs):
            await asyncio.Event().wait()

        original_eval = redis.eval

        async def stop(*args):
            result = await original_eval(*args)
            worker.stop_event.set()
            return result

        redis.eval = stop
        await asyncio.wait_for(
            quote_collector(
                worker, session_factory=tracked_session, list_targets=slow, quote_service=None
            ),
            1,
        )
        payload = json.loads(await redis.get(TASK_KEY))
        assert payload["state"] == "error"
        assert payload["detail"] == "COLLECTION_TIMEOUT"
        assert closed.is_set()


async def test_tasks_start_only_after_initial_renew_and_cancel_before_release():
    async with FakeRedis(decode_responses=True) as redis:
        entered = asyncio.Event()
        cancelled = asyncio.Event()
        worker = None

        async def callback(runtime):
            assert await redis.get(runtime.settings.worker_lock_key) == runtime.owner
            assert await redis.get(runtime.settings.worker_heartbeat_key)
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        worker = WorkerRuntime(redis, settings(), tasks=[callback])
        original_release = worker.release

        async def release():
            assert cancelled.is_set()
            await original_release()

        worker.release = release
        task = asyncio.create_task(worker.run())
        await asyncio.wait_for(entered.wait(), 1)
        # callback 阻塞时，心跳仍持续续租。
        renewed = asyncio.Event()
        original_renew = worker.renew

        async def track_renew():
            result = await original_renew()
            renewed.set()
            return result

        worker.renew = track_renew
        await asyncio.wait_for(renewed.wait(), 1)
        assert json.loads(await redis.get(worker.settings.worker_heartbeat_key))["tasks_enabled"]
        await redis.set(worker.settings.worker_lock_key, "replacement")
        assert await asyncio.wait_for(task, 1) == 1
        assert cancelled.is_set()
        assert await redis.get(worker.settings.worker_lock_key) == "replacement"


async def test_contender_and_initial_renew_failure_do_not_start_tasks():
    async with FakeRedis(decode_responses=True) as redis:
        callback = AsyncMock()
        worker = WorkerRuntime(redis, settings(), tasks=[callback])
        await redis.set(worker.settings.worker_lock_key, "other")
        assert await worker.run() == 1
        callback.assert_not_called()
        await redis.delete(worker.settings.worker_lock_key)
        worker.renew = AsyncMock(return_value=False)
        assert await worker.run() == 1
        callback.assert_not_called()


async def test_redis_failure_cancels_callbacks():
    async with FakeRedis(decode_responses=True) as redis:
        entered = asyncio.Event()
        cancelled = asyncio.Event()

        async def callback(runtime):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        worker = WorkerRuntime(redis, settings(), tasks=[callback])
        original_renew = worker.renew

        async def renew():
            if entered.is_set():
                raise ConnectionError("unavailable")
            return await original_renew()

        worker.renew = renew
        with pytest.raises(ConnectionError):
            await asyncio.wait_for(worker.run(), 1)
        assert cancelled.is_set()


@pytest.mark.parametrize("failure", [False, True])
@pytest.mark.parametrize("market_enabled", [False, True])
async def test_main_closes_all_resources_without_real_database(
    monkeypatch, failure, market_enabled
):
    from cross_market.apps.worker import main

    redis = SimpleNamespace(aclose=AsyncMock())
    engine = SimpleNamespace(dispose=AsyncMock())
    client = SimpleNamespace(aclose=AsyncMock())

    @asynccontextmanager
    async def client_context(**kwargs):
        try:
            yield client
        finally:
            await client.aclose()

    monkeypatch.setattr(
        main, "Settings", lambda: settings(market_observation_enabled=market_enabled)
    )
    monkeypatch.setattr(main.Redis, "from_url", lambda *a, **k: redis)
    monkeypatch.setattr(main, "create_engine", lambda *a: engine)
    monkeypatch.setattr(main, "async_sessionmaker", lambda *a, **k: session_factory)
    monkeypatch.setattr(main.httpx, "AsyncClient", client_context)
    monkeypatch.setattr(main.signal, "signal", lambda *a: None)

    async def run(runtime):
        # 邮件由系统设置页管理，渠道投递任务常驻；标的池监控随默认开关常驻。
        # 行情观察域关闭时 quote_collector 与 daily_snapshot 均不注册。
        assert len(runtime.tasks) == (12 if market_enabled else 10)
        assert runtime.tasks[-1].func.__name__ == "notification_channel_dispatcher"
        if failure:
            raise RuntimeError("password=secret-value")
        return 0

    monkeypatch.setattr(main.WorkerRuntime, "run", run)
    assert await main.run() == int(failure)
    # 股票直连 client、CX 独立代理 client 与通知渠道 sender 的 client 均应被释放。
    assert client.aclose.await_count == 3
    engine.dispose.assert_awaited_once()
    redis.aclose.assert_awaited_once()


def test_registry_defaults_empty_and_registers_three_callbacks():
    assert registered_tasks() == ()
    assert (
        len(
            registered_tasks(
                session_factory=session_factory, list_targets=AsyncMock(), quote_service=object()
            )
        )
        == 3
    )
