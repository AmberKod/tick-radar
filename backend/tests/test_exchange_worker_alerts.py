"""ADR-023 第三批专项回归：CX 独立 Worker 采集与 CX 观察级告警适配。

覆盖：
1. ExchangeQuoteService.snapshot 纯读缓存（绝不发上游网络请求）、SPOT 跳过不扣预算、
   失败结果写回缓存、publication_guard 失锁防覆盖；
2. exchange_quote_collector 独立目标排序（已启用规则优先，仅 ACTIVE PERP，跳过 SPOT/INACTIVE）、
   独立键空间与状态写入、失锁退出、股票 list_collection_targets 严排除 CX；
3. alerts 规则准入（CX 仅允许 PRICE_CROSS_UP/DOWN，拒 DAY_CHANGE_*/POSITION_PNL_*/TOKEN_SPOT，
   REALTIME 仍拒启）；
4. CX 评估按接收龄与独立缓存质量判定（不查日历/source_time_age，STALE/错误清基线不触发），
   触发后落库 AlertEvent（含 ExchangeQuoteDTO 快照）并入站内 Outbox；
5. API preview / events 正常序列化 CX 快照；/health/ready 暴露 exchange_quote_collector。
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import fakeredis.aioredis
import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cross_market.apps.api.main import create_app
from cross_market.apps.worker.alert_tasks import evaluate_once
from cross_market.apps.worker.exchange_quote_collector import (
    TASK_KEY,
    collect_exchange_once,
    exchange_quote_collector,
    list_exchange_targets,
)
from cross_market.apps.worker.main import list_collection_targets
from cross_market.apps.worker.runtime import WorkerRuntime
from cross_market.apps.worker.task_registry import registered_tasks
from cross_market.modules.alerts.application import service as alert_service
from cross_market.modules.alerts.application.evaluation import evaluate_rules
from cross_market.modules.alerts.application.schemas import AlertRuleCreate
from cross_market.modules.exchange_quotes.application.schemas import ExchangeQuoteDTO
from cross_market.modules.exchange_quotes.application.service import ExchangeQuoteService
from cross_market.modules.exchange_quotes.infrastructure.cache import ExchangeQuoteCache
from cross_market.modules.exchange_quotes.infrastructure.sources import BINANCE_HOST, BITGET_HOST
from cross_market.modules.notifications.application.service import dispatch_pending, list_inbox
from cross_market.modules.securities.application.schemas import SecurityCreate
from cross_market.modules.securities.application.service import create_security, update_security
from cross_market.modules.system.infrastructure.task_status import task_statuses
from cross_market.shared.config import Settings

ROOT = Path(__file__).resolve().parents[1]
TOKEN = {"Authorization": "Bearer test-token"}
BITGET_PERP = "CX:BITGET:PERP:NVDAUSDT"
BINANCE_PERP = "CX:BINANCE:PERP:TSLAUSDT"
BITGET_SPOT = "CX:BITGET:SPOT:NVDABUSDT"


def bitget_ticker(symbol="NVDAUSDT", price="145.50"):
    return {
        "code": "00000",
        "msg": "success",
        "requestTime": 1795608175339,
        "data": [
            {
                "symbol": symbol,
                "lastPr": price,
                "ts": "1795608175340",
                "change24h": "0.012",
                "fundingRate": "0.0001",
                "indexPrice": price,
                "markPrice": price,
                "high24h": "150.00",
                "low24h": "140.00",
            }
        ],
    }


def make_handler(price_by_symbol=None, *, seen=None, status=200):
    prices = price_by_symbol or {"NVDAUSDT": "145.50", "TSLAUSDT": "374.64000"}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if seen is not None:
            seen.append(url)
        symbol = request.url.params.get("symbol", "")
        if BITGET_HOST in url:
            if status != 200:
                return httpx.Response(status, json={"code": "50000", "msg": "fail"})
            return httpx.Response(200, json=bitget_ticker(symbol, prices.get(symbol, "145.50")))
        if BINANCE_HOST in url:
            if status != 200:
                return httpx.Response(status, json={"code": 0, "msg": "restricted"})
            return httpx.Response(
                200,
                json={
                    "symbol": symbol,
                    "price": prices.get(symbol, "374.64000"),
                    "time": 1795606234498,
                },
            )
        return httpx.Response(404)

    return handler


@pytest.fixture
def db_url(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'cx-worker-alerts.db'}"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = url
    command.upgrade(config, "head")
    return url


@pytest.fixture
async def db_factory(db_url):
    engine = create_async_engine(db_url)

    @event.listens_for(engine.sync_engine, "connect")
    def foreign_keys(connection, record):
        connection.execute("PRAGMA foreign_keys=ON")

    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


@pytest.fixture
def api_client(tmp_path, monkeypatch):
    url = f"sqlite+aiosqlite:///{tmp_path / 'cx-api-alerts.db'}"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = url
    command.upgrade(config, "head")

    def engine_factory(settings):
        engine = create_async_engine(url)

        @event.listens_for(engine.sync_engine, "connect")
        def foreign_keys(connection, record):
            connection.execute("PRAGMA foreign_keys=ON")

        return engine

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr("cross_market.apps.api.main.create_engine", engine_factory)
    monkeypatch.setattr("cross_market.apps.api.main.Redis.from_url", lambda *a, **kw: fake_redis)
    app = create_app(Settings(api_token="test-token"))
    with TestClient(app) as client:
        yield client, fake_redis


# ---------------------------------------------------------------- 缓存快照与写保护


async def test_snapshot_is_cache_only_and_spot_spares_budget():
    seen: list[str] = []
    async with fakeredis.aioredis.FakeRedis(decode_responses=True) as redis:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(make_handler(seen=seen))
        ) as client:
            service = ExchangeQuoteService(client, redis, Settings())
            # 缓存为空时 snapshot 绝不发请求。
            empty = await service.snapshot([BITGET_PERP])
            assert empty.quotes == [] and seen == []
            # SPOT 直接短路，不占租约也不扣预算。
            spot = (await service.get_quotes([BITGET_SPOT])).quotes[0]
            assert spot.error is not None and spot.error.code == "ENDPOINT_UNVERIFIED"
            assert seen == []
            assert await redis.keys("*") == []
            # 正常拉取后再 snapshot，不重复请求上游。
            fresh = (await service.get_quotes([BITGET_PERP])).quotes[0]
            assert fresh.price == "145.50" and len(seen) == 1
            snap = await service.snapshot([BITGET_PERP])
            assert len(snap.quotes) == 1 and snap.quotes[0].price == "145.50" and len(seen) == 1


async def test_publication_guard_blocks_lost_owner_and_persists_failure():
    async with fakeredis.aioredis.FakeRedis(decode_responses=True) as redis:
        await redis.set("lock:worker:main", "new-owner")
        async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler())) as client:
            service = ExchangeQuoteService(client, redis, Settings())
            await service.get_quotes(
                [BITGET_PERP], refresh=True, publication_guard=("lock:worker:main", "stale-owner")
            )
            # 失锁旧实例不得覆盖缓存。
            assert await redis.get(f"exchange:quote:{BITGET_PERP}") is None
            await redis.delete(f"exchange:refresh:{BITGET_PERP}")
            await service.get_quotes(
                [BITGET_PERP], refresh=True, publication_guard=("lock:worker:main", "new-owner")
            )
            assert await redis.get(f"exchange:quote:{BITGET_PERP}") is not None
        # 上游失败（如 451）应写回带 error 的 STALE 快照，让评估端立即感知。
        await redis.delete(f"exchange:refresh:{BITGET_PERP}")
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(make_handler(status=451))
        ) as fail_client:
            fail_service = ExchangeQuoteService(fail_client, redis, Settings())
            await fail_service.get_quotes(
                [BITGET_PERP], refresh=True, publication_guard=("lock:worker:main", "new-owner")
            )
            snap = (await fail_service.snapshot([BITGET_PERP])).quotes[0]
            assert snap.quality_status == "STALE"
            assert snap.error is not None and snap.error.code == "LOCATION_RESTRICTED"


# ---------------------------------------------------------------- Worker 目标隔离与独立任务


async def test_exchange_targets_prioritize_alerts_skip_spot_and_isolate_equity_slots(db_factory):
    async with db_factory() as session, session.begin():
        eq = await create_security(
            session,
            SecurityCreate(symbol="CN:600519", exchange="SSE", security_type="STOCK", name="茅台"),
        )
        cx_alert = await create_security(
            session,
            SecurityCreate(
                symbol=BITGET_PERP, exchange="BITGET", security_type="STOCK_PERP", name="NVDA永续"
            ),
        )
        await create_security(
            session,
            SecurityCreate(
                symbol=BINANCE_PERP, exchange="BINANCE", security_type="STOCK_PERP", name="TSLA永续"
            ),
        )
        await create_security(
            session,
            SecurityCreate(
                symbol=BITGET_SPOT, exchange="BITGET", security_type="TOKEN_SPOT", name="NVDA现货"
            ),
        )
        inactive = await create_security(
            session,
            SecurityCreate(
                symbol="CX:BITGET:PERP:AAPLUSDT",
                exchange="BITGET",
                security_type="STOCK_PERP",
                name="AAPL停用",
            ),
        )
        await update_security(
            session, inactive.id, SimpleNamespace(model_dump=lambda **kw: {"status": "INACTIVE"})
        )
        await alert_service.create_rule(
            session,
            AlertRuleCreate(
                name="股票观察",
                security_id=eq.id,
                rule_type="PRICE_CROSS_UP",
                threshold="1500",
                reset_threshold="1400",
                enabled=True,
            ),
        )
        await alert_service.create_rule(
            session,
            AlertRuleCreate(
                name="币股观察",
                security_id=cx_alert.id,
                rule_type="PRICE_CROSS_UP",
                threshold="150",
                reset_threshold="140",
                enabled=True,
            ),
        )

    async with db_factory() as session:
        # 股票 50 槽位绝不含 CX 标的。
        equity_targets = await list_collection_targets(session, limit=50)
        assert equity_targets == ["CN:600519"]
        # CX 目标仅含 ACTIVE STOCK_PERP，且已启用规则的 NVDAUSDT 排在前面，不含 SPOT/INACTIVE。
        cx_targets = await list_exchange_targets(session, limit=20)
        assert cx_targets == [BITGET_PERP, BINANCE_PERP]
        assert await list_exchange_targets(session, limit=1) == [BITGET_PERP]


async def test_exchange_quote_collector_writes_status_and_respects_lock(db_factory):
    async with db_factory() as session, session.begin():
        await create_security(
            session,
            SecurityCreate(
                symbol=BITGET_PERP, exchange="BITGET", security_type="STOCK_PERP", name="NVDA永续"
            ),
        )

    async with fakeredis.aioredis.FakeRedis(decode_responses=True) as redis:
        settings = Settings(exchange_quote_refresh_interval_seconds=30)
        worker = WorkerRuntime(redis, settings)
        await redis.set(settings.worker_lock_key, worker.owner)
        async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler())) as client:
            service = ExchangeQuoteService(client, redis, settings)
            state, count, errors, code = await collect_exchange_once(
                db_factory,
                list_exchange_targets,
                service,
                20,
                publication_guard=(settings.worker_lock_key, worker.owner),
            )
            assert (state, count, errors, code) == ("success", 1, 0, "CX_OBSERVATION_UPDATED")

            # 运行一轮任务循环并在写状态后停止，验证任务状态写入与 /health/ready 解析。
            await redis.delete(f"exchange:refresh:{BITGET_PERP}")
            original_eval = redis.eval

            async def stop_after_status(*args):
                result = await original_eval(*args)
                if len(args) >= 4 and args[3] == TASK_KEY:
                    worker.stop_event.set()
                return result

            redis.eval = stop_after_status
            await exchange_quote_collector(
                worker,
                session_factory=db_factory,
                list_targets=list_exchange_targets,
                exchange_quote_service=service,
            )
            raw = await redis.get(TASK_KEY)
            assert raw is not None
            payload = json.loads(raw)
            assert payload["state"] == "success" and payload["symbol_count"] == 1
            tasks = await task_statuses(redis, settings)
            cx_task = next(item for item in tasks if item.name == "exchange_quote_collector")
            assert cx_task.status == "success" and cx_task.symbol_count == 1
            assert "7×24" in cx_task.detail


def test_worker_registers_exchange_collector_independently():
    tasks = registered_tasks(
        session_factory=object(),
        list_targets=object(),
        quote_service=object(),
        exchange_list_targets=object(),
        exchange_quote_service=object(),
        settings=Settings(market_observation_enabled=False, exchange_quote_enabled=True),
    )
    names = [task.func.__name__ for task in tasks]
    assert "quote_collector" not in names
    assert "exchange_quote_collector" in names
    assert "alert_engine" in names


# ---------------------------------------------------------------- 告警准入、评估、试算与事件


def test_api_cx_rule_admission_preview_and_event_serialization(api_client):
    client, fake_redis = api_client
    perp = client.post(
        "/api/v1/securities",
        headers=TOKEN,
        json={
            "symbol": BITGET_PERP,
            "exchange": "BITGET",
            "security_type": "STOCK_PERP",
            "name": "NVDA股票永续",
        },
    )
    assert perp.status_code == 201, perp.text
    perp_id = perp.json()["id"]
    spot = client.post(
        "/api/v1/securities",
        headers=TOKEN,
        json={
            "symbol": BITGET_SPOT,
            "exchange": "BITGET",
            "security_type": "TOKEN_SPOT",
            "name": "NVDA代币化现货",
        },
    )
    assert spot.status_code == 201, spot.text
    spot_id = spot.json()["id"]
    account = client.post(
        "/api/v1/portfolio/accounts", headers=TOKEN, json={"name": "美元账户", "currency": "USD"}
    )
    assert account.status_code == 201
    account_id = account.json()["id"]

    # SPOT 拒建规则；CX 永续拒 DAY_CHANGE_*、POSITION_PNL_* 与 REALTIME 启用。
    rejects = [
        (
            {
                "name": "现货规则",
                "security_id": spot_id,
                "rule_type": "PRICE_CROSS_UP",
                "threshold": "150",
                "reset_threshold": "140",
                "enabled": False,
            },
            "CX_RULE_UNSUPPORTED",
        ),
        (
            {
                "name": "日涨跌幅",
                "security_id": perp_id,
                "rule_type": "DAY_CHANGE_ABOVE",
                "threshold": "5",
                "reset_threshold": "2",
                "enabled": False,
            },
            "CX_RULE_TYPE_UNSUPPORTED",
        ),
        (
            {
                "name": "持仓盈亏",
                "security_id": perp_id,
                "account_id": account_id,
                "rule_type": "POSITION_PNL_ABOVE",
                "threshold": "10",
                "reset_threshold": "5",
                "enabled": False,
            },
            "CX_RULE_TYPE_UNSUPPORTED",
        ),
        (
            {
                "name": "实时拒启",
                "security_id": perp_id,
                "rule_type": "PRICE_CROSS_UP",
                "mode": "REALTIME",
                "threshold": "150",
                "reset_threshold": "140",
                "enabled": True,
            },
            "REALTIME_NOT_VERIFIED",
        ),
    ]
    for body, expected_code in rejects:
        resp = client.post("/api/v1/alerts/rules", headers=TOKEN, json=body)
        assert resp.status_code == 422, resp.text
        assert resp.json()["code"] == expected_code

    # 合法的 CX 永续价格穿越观察规则可创建并试算（读取独立 exchange:quote 缓存）。
    created = client.post(
        "/api/v1/alerts/rules",
        headers=TOKEN,
        json={
            "name": "NVDA 永续上穿 150",
            "security_id": perp_id,
            "rule_type": "PRICE_CROSS_UP",
            "threshold": "150",
            "reset_threshold": "145",
            "enabled": True,
        },
    )
    assert created.status_code == 201, created.text
    rule_id = created.json()["id"]

    # 缓存尚无报价时，试算返回 SKIPPED 且不触发网络请求。
    empty_preview = client.post(f"/api/v1/alerts/rules/{rule_id}/preview", headers=TOKEN)
    assert empty_preview.status_code == 200, empty_preview.text
    assert empty_preview.json()["status"] == "SKIPPED"
    assert empty_preview.json()["quote"] is None

    # 写入新鲜 ExchangeQuoteDTO 到独立缓存，试算应成功序列化 ExchangeQuoteDTO 并建立基线。
    now = datetime.now(UTC)
    cached_quote = ExchangeQuoteDTO(
        symbol=BITGET_PERP,
        venue="BITGET",
        product="PERP",
        venue_symbol="NVDAUSDT",
        asset_class="EXCHANGE_DERIVATIVE",
        source="bitget_usdt_futures_public",
        price="148.20",
        source_time_raw="1795608175340",
        source_time_field="ts",
        field_availability={"price": "AVAILABLE"},
        received_at=now,
        quality_status="UNKNOWN",
    )
    client.portal.call(
        ExchangeQuoteCache(fake_redis).preload, BITGET_PERP, cached_quote.model_dump_json()
    )
    preview = client.post(f"/api/v1/alerts/rules/{rule_id}/preview", headers=TOKEN)
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["eligible"] is True and body["status"] == "BASELINE"
    assert body["quote"]["source"] == "bitget_usdt_futures_public"
    assert body["quote"]["market_status"] == "ALWAYS_OPEN"


async def test_cx_alert_evaluation_lifecycle_stale_and_inbox_delivery(db_factory):
    async with db_factory() as session, session.begin():
        sec = await create_security(
            session,
            SecurityCreate(
                symbol=BITGET_PERP, exchange="BITGET", security_type="STOCK_PERP", name="NVDA永续"
            ),
        )
        rule = await alert_service.create_rule(
            session,
            AlertRuleCreate(
                name="NVDA 永续价格上穿 150",
                security_id=sec.id,
                rule_type="PRICE_CROSS_UP",
                threshold="150",
                reset_threshold="145",
                enabled=True,
            ),
        )

    def make_quote(price: str, received_at: datetime, *, quality="UNKNOWN", error=None):
        return ExchangeQuoteDTO(
            symbol=BITGET_PERP,
            venue="BITGET",
            product="PERP",
            venue_symbol="NVDAUSDT",
            asset_class="EXCHANGE_DERIVATIVE",
            source="bitget_usdt_futures_public",
            price=price,
            source_time_raw=str(int(received_at.timestamp() * 1000)),
            source_time_field="ts",
            field_availability={"price": "AVAILABLE"},
            received_at=received_at,
            quality_status=quality,
            error=error,
        )

    t0 = datetime.now(UTC) - timedelta(seconds=30)
    # 1. 首笔 148 建立基线，不触发。
    async with db_factory() as session, session.begin():
        res1 = await evaluate_rules(session, [make_quote("148.00", t0)], t0 + timedelta(seconds=1))
        assert res1 == {"evaluated": 1, "triggered": 0, "skipped": 0}
    # 2. STALE 报价（超过接收龄）跳过并清空基线，不触发。
    t_stale = t0 + timedelta(seconds=200)
    async with db_factory() as session, session.begin():
        res_stale = await evaluate_rules(session, [make_quote("155.00", t0)], t_stale)
        assert res_stale == {"evaluated": 1, "triggered": 0, "skipped": 1}
    # 3. 恢复后首笔 149 重建基线，再上一笔 151 触发事件并写入站内 Outbox。
    t1 = t_stale + timedelta(seconds=5)
    t2 = t1 + timedelta(seconds=10)
    async with db_factory() as session, session.begin():
        res2 = await evaluate_rules(session, [make_quote("149.00", t1)], t1 + timedelta(seconds=1))
        assert res2["triggered"] == 0
    async with db_factory() as session, session.begin():
        res3 = await evaluate_rules(session, [make_quote("151.00", t2)], t2 + timedelta(seconds=1))
        assert res3 == {"evaluated": 1, "triggered": 1, "skipped": 0}
    # 4. 事件与站内通知均可正常读取和序列化。
    async with db_factory() as session, session.begin():
        events = await alert_service.list_events(session, rule_id=rule.id)
        assert events.total == 1
        assert events.items[0].symbol == BITGET_PERP
        assert events.items[0].quote.source == "bitget_usdt_futures_public"
        assert events.items[0].quote.market_status == "ALWAYS_OPEN"
        dispatched = await dispatch_pending(session, limit=10)
        assert dispatched["sent"] == 1
        inbox = await list_inbox(session, page=1, page_size=10)
        assert inbox["total"] == 1 and "NVDA 永续价格上穿 150" in inbox["items"][0].title


async def test_worker_evaluate_once_routes_cx_only_to_exchange_cache(db_factory):
    async with db_factory() as session, session.begin():
        sec = await create_security(
            session,
            SecurityCreate(
                symbol=BITGET_PERP, exchange="BITGET", security_type="STOCK_PERP", name="NVDA永续"
            ),
        )
        await alert_service.create_rule(
            session,
            AlertRuleCreate(
                name="分流测试",
                security_id=sec.id,
                rule_type="PRICE_CROSS_UP",
                threshold="150",
                reset_threshold="145",
                enabled=True,
            ),
        )
    async with fakeredis.aioredis.FakeRedis(decode_responses=True) as redis:
        settings = Settings()
        worker = WorkerRuntime(redis, settings)
        await redis.set(settings.worker_lock_key, worker.owner)
        equity_snapshot = AsyncMock()
        async with httpx.AsyncClient(transport=httpx.MockTransport(make_handler())) as client:
            exchange_service = ExchangeQuoteService(client, redis, settings)
            await exchange_service.get_quotes([BITGET_PERP])
            result = await evaluate_once(
                worker,
                session_factory=db_factory,
                quote_service=SimpleNamespace(snapshot=equity_snapshot),
                exchange_quote_service=exchange_service,
            )
        assert result == ("success", 1, 0, "RULES_EVALUATED")
        # CX 规则绝不调用股票 QuoteService.snapshot。
        assert equity_snapshot.await_count == 0
