"""Bitget 币股永续 WebSocket 实时推流与反乱序保护测试。"""

from __future__ import annotations

import asyncio
import json

import fakeredis.aioredis
import httpx

from cross_market.apps.worker.exchange_ws_collector import TASK_KEY, exchange_ws_collector
from cross_market.apps.worker.runtime import WorkerRuntime
from cross_market.apps.worker.task_registry import registered_tasks
from cross_market.modules.exchange_quotes.application.service import ExchangeQuoteService
from cross_market.modules.exchange_quotes.infrastructure.bitget_ws import (
    extract_bitget_ticker_records,
)
from cross_market.modules.system.infrastructure.task_status import task_statuses
from cross_market.shared.config import Settings


class _FakeBitgetWs:
    def __init__(self, messages: list[str], stop_event: asyncio.Event):
        self._messages = list(messages)
        self._stop = stop_event
        self.sent: list[object] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def send(self, payload: str):
        self.sent.append(json.loads(payload) if payload.startswith("{") else payload)

    async def recv(self) -> str:
        if self._messages:
            return self._messages.pop(0)
        self._stop.set()
        await asyncio.sleep(0.05)
        raise TimeoutError


class _DummySessionCtx:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, exc_type, exc, tb):
        return False


def test_extract_bitget_ticker_records_ignores_pong_and_events():
    assert extract_bitget_ticker_records("pong") == []
    assert extract_bitget_ticker_records(json.dumps({"event": "subscribe"})) == []
    frame = json.dumps(
        {
            "action": "snapshot",
            "arg": {"instType": "USDT-FUTURES", "channel": "ticker", "instId": "NVDAUSDT"},
            "data": [{"instId": "NVDAUSDT", "lastPr": "142.50", "ts": "1764300000123"}],
        }
    )
    rows = extract_bitget_ticker_records(frame)
    assert len(rows) == 1 and rows[0]["instId"] == "NVDAUSDT"


async def test_exchange_ws_collector_updates_cache_and_guards_monotonic_ts():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    settings = Settings(exchange_quote_enabled=True, exchange_quote_ws_enabled=True)
    runtime = WorkerRuntime(redis, settings)
    await redis.set(settings.worker_lock_key, runtime.owner, ex=60)

    async with httpx.AsyncClient() as client:
        svc = ExchangeQuoteService(client, redis, settings)
        newer = json.dumps(
            {
                "action": "update",
                "arg": {"instType": "USDT-FUTURES", "channel": "ticker", "instId": "NVDAUSDT"},
                "data": [
                    {
                        "instId": "NVDAUSDT",
                        "lastPr": "145.20",
                        "indexPrice": "145.10",
                        "markPrice": "145.15",
                        "fundingRate": "0.0001",
                        "change24h": "0.025",
                        "high24h": "146.00",
                        "low24h": "141.00",
                        "ts": "1764300005000",
                    }
                ],
            }
        )
        # 一条更旧的时间戳推送，应该被反乱序逻辑丢弃
        older = json.dumps(
            {
                "action": "update",
                "arg": {"instType": "USDT-FUTURES", "channel": "ticker", "instId": "NVDAUSDT"},
                "data": [{"instId": "NVDAUSDT", "lastPr": "140.00", "ts": "1764300001000"}],
            }
        )
        fake_ws = _FakeBitgetWs([newer, older], runtime.stop_event)

        async def list_targets(_session, limit=20):
            # 混入 BINANCE 标的，WS 采集器仅订阅 BITGET
            return ["CX:BINANCE:PERP:AAPLUSDT", "CX:BITGET:PERP:NVDAUSDT"]

        await exchange_ws_collector(
            runtime,
            session_factory=_DummySessionCtx,
            list_targets=list_targets,
            exchange_quote_service=svc,
            connector=lambda proxy=None: fake_ws,
            target_sync_seconds=5.0,
            min_publish_interval=0.0,
        )

        assert fake_ws.sent == [
            {
                "op": "subscribe",
                "args": [
                    {"instType": "USDT-FUTURES", "channel": "ticker", "instId": "NVDAUSDT"}
                ],
            }
        ]
        snap = await svc.snapshot(["CX:BITGET:PERP:NVDAUSDT"])
        assert len(snap.quotes) == 1
        quote = snap.quotes[0]
        assert quote.price == "145.20"
        assert quote.source_time_raw == "1764300005000"
        assert quote.funding_rate_raw == "0.0001"
        assert await redis.get(TASK_KEY) is not None

        statuses = {t.name: t for t in await task_statuses(redis, settings)}
        assert statuses["exchange_ws_collector"].status == "success"
        assert statuses["exchange_ws_collector"].symbol_count == 1


def test_task_registry_respects_exchange_ws_enabled_flag():
    on_tasks = registered_tasks(
        session_factory=object(),
        exchange_list_targets=object(),
        exchange_quote_service=object(),
        settings=Settings(exchange_quote_enabled=True, exchange_quote_ws_enabled=True),
    )
    assert any(getattr(t.func, "__name__", "") == "exchange_ws_collector" for t in on_tasks)

    off_tasks = registered_tasks(
        session_factory=object(),
        exchange_list_targets=object(),
        exchange_quote_service=object(),
        settings=Settings(exchange_quote_enabled=True, exchange_quote_ws_enabled=False),
    )
    assert all(getattr(t.func, "__name__", "") != "exchange_ws_collector" for t in off_tasks)
