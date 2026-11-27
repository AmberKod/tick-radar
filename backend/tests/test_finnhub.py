"""Finnhub 美股 REST + WebSocket 实时行情与降级链路专项测试。"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

import fakeredis.aioredis
import httpx
import pytest

from cross_market.apps.worker.finnhub_ws_collector import TASK_KEY, finnhub_ws_collector
from cross_market.apps.worker.runtime import WorkerRuntime
from cross_market.apps.worker.task_registry import registered_tasks
from cross_market.modules.market_data.application.service import QuoteService
from cross_market.modules.market_data.domain.quotes import (
    finnhub_symbol_key,
    parse_finnhub_quote,
    parse_finnhub_trade_update,
)
from cross_market.modules.market_data.infrastructure.cache import QUOTE_CHANNEL
from cross_market.modules.market_data.infrastructure.finnhub import FinnhubRestSource
from cross_market.modules.market_data.infrastructure.finnhub_ws import extract_latest_trades
from cross_market.modules.system.infrastructure.task_status import task_statuses
from cross_market.shared.config import Settings

TENCENT_HOST = "qt.gtimg.cn"
SINA_HOST = "hq.sinajs.cn"
FINNHUB_HOST = "finnhub.io"


def tencent_us(ticker="AAPL", price="228.50", previous="225.00"):
    parts = [""] * 31
    parts[0:5] = ["200", "Apple Inc.", f"{ticker}.OQ", price, previous]
    parts[30] = "2026-11-27 10:30:00"
    return f'v_us{ticker}="{"~".join(parts)}";'


def tencent_cn(ticker="600519", price="1520.00", previous="1500.00"):
    parts = [""] * 31
    parts[0:5] = ["1", "贵州茅台", ticker, price, previous]
    parts[30] = "20261127150000"
    return f'v_sh{ticker}="{"~".join(parts)}";'


# --- 领域解析与配置校验 -----------------------------------------------------


@pytest.mark.parametrize(
    "symbol,expected",
    [
        ("US:AAPL", "AAPL"),
        ("US:BRK.B", "BRK.B"),
        ("US:BF-B", "BF-B"),
        ("CN:600519", None),
        ("HK:00700", None),
        ("US:aapl", None),
    ],
)
def test_finnhub_symbol_key(symbol, expected):
    assert finnhub_symbol_key(symbol) == expected


def test_parse_finnhub_quote_valid_and_invalid():
    raw = json.dumps(
        {"c": 230.25, "pc": 225.0, "h": 231.0, "l": 226.5, "o": 227.0, "t": 1764255600}
    )
    fields = parse_finnhub_quote("US:AAPL", raw)
    assert fields["price"] == "230.25"
    assert fields["prev_close"] == "225"
    assert fields["change"] == "5.25"
    assert fields["change_percent"] == "2.3333"
    assert fields["timestamp_timezone_basis"] == "UTC_EXPLICIT"
    assert fields["market_timestamp"] == datetime.fromtimestamp(1764255600, tz=UTC)

    # Finnhub 未知标的返回 c=0, t=0，必须判无效以便降级
    with pytest.raises(ValueError):
        parse_finnhub_quote("US:AAPL", json.dumps({"c": 0, "pc": 0, "t": 0}))


def test_parse_finnhub_trade_update_and_extract_latest():
    frame = json.dumps(
        {
            "type": "trade",
            "data": [
                {"s": "AAPL", "p": 230.1, "t": 1764255601000, "v": 10},
                {"s": "AAPL", "p": 230.5, "t": 1764255602000, "v": 25},
                {"s": "NVDA", "p": 141.25, "t": 1764255601500, "v": 50},
            ],
        }
    )
    ticks = {t.ticker: t for t in extract_latest_trades(frame)}
    assert set(ticks) == {"AAPL", "NVDA"}
    assert ticks["AAPL"].price == 230.5
    assert ticks["AAPL"].trade_ms == 1764255602000

    fields = parse_finnhub_trade_update(
        "US:AAPL",
        ticks["AAPL"].price,
        ticks["AAPL"].trade_ms,
        existing_prev_close="225.00",
        existing_name="Apple Inc.",
        existing_exchange="NASDAQ",
    )
    assert fields["price"] == "230.5"
    assert fields["prev_close"] == "225.00"
    assert fields["change"] == "5.50"
    assert fields["change_percent"] == "2.4444"
    assert fields["name"] == "Apple Inc."
    assert fields["provider_exchange"] == "NASDAQ"
    assert fields["timestamp_timezone_basis"] == "UTC_EXPLICIT"


def test_finnhub_proxy_validation():
    ok = Settings(finnhub_proxy_url="http://host.docker.internal:7890")
    assert ok.finnhub_proxy_url.get_secret_value() == "http://host.docker.internal:7890"
    with pytest.raises(ValueError):
        Settings(finnhub_proxy_url="socks5://127.0.0.1:1080")
    with pytest.raises(ValueError):
        Settings(finnhub_proxy_url="http://127.0.0.1:7890/path?x=1")


# --- QuoteService 美股优先 Finnhub REST + 失败降级腾讯/新浪 ------------------


async def test_us_prefers_finnhub_while_cn_uses_tencent():
    seen_headers: list[str | None] = []
    called_hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_hosts.append(request.url.host)
        if request.url.host == FINNHUB_HOST:
            seen_headers.append(request.headers.get("X-Finnhub-Token"))
            assert "token" not in request.url.params  # Key 不得进入 URL
            symbol = request.url.params.get("symbol")
            if symbol == "AAPL":
                return httpx.Response(
                    200,
                    json={"c": 231.5, "pc": 225.0, "t": int(datetime.now(UTC).timestamp()) - 3},
                )
            return httpx.Response(404)
        if request.url.host == TENCENT_HOST:
            assert "usAAPL" not in request.url.params.get("q", "")
            return httpx.Response(200, content=tencent_cn().encode("gb18030"))
        raise AssertionError(f"未预期请求: {request.url}")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        svc = QuoteService(
            client,
            redis,
            Settings(finnhub_api_key="test-key-123"),
            finnhub_client=client,
        )
        res = await svc.get_quotes(["US:AAPL", "CN:600519"], refresh=True)
        by_symbol = {q.symbol: q for q in res.quotes}
        assert by_symbol["US:AAPL"].source == "finnhub_rest"
        assert by_symbol["US:AAPL"].fallback_used is False
        assert by_symbol["US:AAPL"].price == "231.5"
        assert by_symbol["US:AAPL"].timestamp_timezone_basis == "UTC_EXPLICIT"
        assert by_symbol["US:AAPL"].source_age_seconds is not None
        assert by_symbol["CN:600519"].source == "tencent_public"
        assert by_symbol["CN:600519"].price == "1520.00"
        assert seen_headers == ["test-key-123"]
        assert FINNHUB_HOST in called_hosts and TENCENT_HOST in called_hosts


async def test_us_falls_back_to_tencent_when_finnhub_rate_limited():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == FINNHUB_HOST:
            return httpx.Response(429, json={"error": "API limit reached"})
        if request.url.host == TENCENT_HOST:
            return httpx.Response(200, content=tencent_us().encode("gb18030"))
        raise AssertionError(f"未预期请求: {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        svc = QuoteService(
            client,
            redis,
            Settings(finnhub_api_key="test-key-123"),
            finnhub_client=client,
        )
        res = await svc.get_quotes(["US:AAPL"], refresh=True)
        quote = res.quotes[0]
        assert quote.source == "tencent_public"
        assert quote.fallback_used is True
        assert quote.price == "228.50"
        assert any("Finnhub 美股主源暂不可用" in w for w in quote.warnings)


async def test_finnhub_rest_poll_does_not_regress_newer_ws_price():
    newer_ts = int(datetime.now(UTC).timestamp())
    older_ts = newer_ts - 20

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == FINNHUB_HOST
        return httpx.Response(200, json={"c": 270.0, "pc": 268.0, "t": older_ts})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        svc = QuoteService(
            client,
            redis,
            Settings(finnhub_api_key="test-key-123"),
            finnhub_client=client,
        )
        # 先写入一笔更新的 WS 实时成交（缺昨收）
        await svc.publish_finnhub_trade("US:IWM", 272.5, newer_ts * 1000)
        # 随后 REST 轮询返回较旧的 t，但带来昨收 268.0
        res = await svc.get_quotes(["US:IWM"], refresh=True)
        q = res.quotes[0]
        assert q.source == "finnhub_ws"
        assert q.price == "272.5"
        assert q.prev_close == "268"
        assert q.change == "4.5"
        assert q.market_timestamp == datetime.fromtimestamp(newer_ts, tz=UTC)


async def test_finnhub_rest_source_partial_success():
    def handler(request: httpx.Request) -> httpx.Response:
        symbol = request.url.params.get("symbol")
        if symbol == "AAPL":
            return httpx.Response(200, json={"c": 230.0, "pc": 225.0, "t": 1764255600})
        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        src = FinnhubRestSource(client, "test-key")
        records, _ = await src.fetch(["US:AAPL", "US:AMD"])
        assert "AAPL" in records and "AMD" not in records


# --- Worker WebSocket 推流 + PubSub + 任务注册/诊断 --------------------------


class _FakeWs:
    def __init__(self, messages: list[str], stop_event: asyncio.Event):
        self._messages = list(messages)
        self._stop = stop_event
        self.sent: list[dict] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def send(self, payload: str):
        self.sent.append(json.loads(payload))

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


async def test_finnhub_ws_collector_updates_cache_and_notifies_pubsub():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    settings = Settings(finnhub_api_key="ws-key", finnhub_ws_enabled=True)
    runtime = WorkerRuntime(redis, settings)
    # 模拟 Worker 已持有主锁
    await redis.set(settings.worker_lock_key, runtime.owner, ex=60)

    async with httpx.AsyncClient() as client:
        svc = QuoteService(client, redis, settings, finnhub_client=client)
        # 预置一条含昨收的旧快照，验证 WS 成交能继承昨收算出涨跌幅
        seed = svc.empty("US:AMD", "", "").model_copy(
            update={"name": "AMD", "prev_close": "140.00", "price": "140.50", "error": None}
        )
        await svc.cache.write("US:AMD", seed.model_dump_json())

        pubsub = redis.pubsub()
        await pubsub.subscribe(QUOTE_CHANNEL)
        await pubsub.get_message(timeout=0.5)  # 消费 subscribe 确认帧

        trade_ms = int(datetime.now(UTC).timestamp() * 1000)
        ws_msg = json.dumps(
            {
                "type": "trade",
                "data": [{"s": "AMD", "p": 143.5, "t": trade_ms, "v": 20}],
            }
        )
        fake_ws = _FakeWs([ws_msg], runtime.stop_event)

        async def list_targets(_session, limit=50):
            return ["CN:600519", "US:AMD"]

        await finnhub_ws_collector(
            runtime,
            session_factory=_DummySessionCtx,
            list_targets=list_targets,
            quote_service=svc,
            connector=lambda _key, proxy=None: fake_ws,
            target_sync_seconds=5.0,
            min_publish_interval=0.0,
        )

        # 仅订阅美股 AMD，不订阅 CN:600519
        assert fake_ws.sent == [{"type": "subscribe", "symbol": "AMD"}]

        # Redis 共享快照已实时更新为 finnhub_ws 且重算了涨跌幅
        snap = await svc.snapshot(["US:AMD"])
        quote = snap.quotes[0]
        assert quote.source == "finnhub_ws"
        assert quote.price == "143.5"
        assert quote.prev_close == "140.00"
        assert quote.change == "3.50"
        assert quote.change_percent == "2.5000"
        assert quote.name == "AMD"
        assert quote.timestamp_timezone_basis == "UTC_EXPLICIT"

        # PubSub 已广播给 SSE
        notice = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.5)
        assert notice is not None and notice["data"] == "market:quote:US:AMD"
        await pubsub.aclose()

        # 任务诊断状态已写入并可通过 task_statuses 读取
        raw_status = await redis.get(TASK_KEY)
        assert raw_status is not None
        statuses = {t.name: t for t in await task_statuses(redis, settings)}
        assert "finnhub_ws_collector" in statuses
        assert statuses["finnhub_ws_collector"].status == "success"
        assert statuses["finnhub_ws_collector"].symbol_count == 1


def test_task_registry_only_registers_finnhub_ws_when_configured():
    base_tasks = registered_tasks(
        session_factory=object(),
        list_targets=object(),
        quote_service=object(),
        settings=Settings(),
    )
    assert all(getattr(t.func, "__name__", "") != "finnhub_ws_collector" for t in base_tasks)

    with_key = registered_tasks(
        session_factory=object(),
        list_targets=object(),
        quote_service=object(),
        settings=Settings(finnhub_api_key="test-key", finnhub_ws_enabled=True),
    )
    assert any(getattr(t.func, "__name__", "") == "finnhub_ws_collector" for t in with_key)

    ws_off = registered_tasks(
        session_factory=object(),
        list_targets=object(),
        quote_service=object(),
        settings=Settings(finnhub_api_key="test-key", finnhub_ws_enabled=False),
    )
    assert all(getattr(t.func, "__name__", "") != "finnhub_ws_collector" for t in ws_off)
