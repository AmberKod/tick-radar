"""标的池实时监控专项测试：池/成员/规则、条件评估、冷却静默、卡片与 Worker 任务。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import fakeredis.aioredis
import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cross_market.apps.worker.runtime import WorkerRuntime
from cross_market.apps.worker.symbol_pool_task import TASK_NAME, evaluate_pool_once
from cross_market.apps.worker.task_registry import registered_tasks
from cross_market.modules.notifications.infrastructure.models import (
    InboxMessage,
    NotificationChannel,
    NotificationDelivery,
    NotificationOutbox,
)
from cross_market.modules.securities.infrastructure.models import Security
from cross_market.modules.symbol_pools.application import service
from cross_market.modules.symbol_pools.application.monitor import (
    build_pool_event_notification,
    evaluate_pool_rules,
    evaluate_rule_for_quote,
    preview_rule,
)
from cross_market.modules.symbol_pools.application.quotes import (
    PoolQuote,
    collect_quotes,
)
from cross_market.modules.symbol_pools.application.schemas import (
    PoolCreate,
    PoolMemberCreate,
    PoolRuleInput,
    PoolUpdate,
    RuleCondition,
)
from cross_market.modules.symbol_pools.infrastructure.models import (
    SymbolPool,
    SymbolPoolEvent,
    SymbolPoolMember,
    SymbolPoolRule,
    SymbolPoolState,
)
from cross_market.modules.symbol_pools.infrastructure.spot_quotes import (
    CryptoSpotService,
)
from cross_market.modules.symbol_pools.interfaces.router import router as pool_router
from cross_market.modules.system.infrastructure.models import SystemSetting
from cross_market.modules.system.infrastructure.task_status import task_statuses
from cross_market.shared.config import Settings
from cross_market.shared.exceptions import AppError, register_exception_handlers

TABLES = [
    SystemSetting.__table__,
    Security.__table__,
    NotificationChannel.__table__,
    NotificationOutbox.__table__,
    NotificationDelivery.__table__,
    InboxMessage.__table__,
    SymbolPool.__table__,
    SymbolPoolMember.__table__,
    SymbolPoolRule.__table__,
    SymbolPoolState.__table__,
    SymbolPoolEvent.__table__,
]
TOKEN = {"Authorization": "Bearer test-token"}


@pytest.fixture
async def factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'pools.db'}")
    async with engine.begin() as conn:
        for table in TABLES:
            await conn.run_sync(table.create)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _seed_security(session):
    session.add(
        Security(
            id="sec-1",
            symbol="CN:600519",
            name="贵州茅台",
            market="CN",
            exchange="SSE",
            security_type="STOCK",
            currency="CNY",
            status="ACTIVE",
            asset_class="EQUITY",
        )
    )
    await session.flush()


async def _seed_channel(session):
    row = NotificationChannel(
        id="ch-feishu",
        name="飞书告警群",
        channel_type="FEISHU",
        enabled=True,
        is_default=True,
        config={"webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/x"},
    )
    session.add(row)
    await session.flush()
    return row


def _quote(**overrides) -> PoolQuote:
    base = dict(
        item_key="EXCHANGE_CONTRACT:BITGET:BTCUSDT",
        kind="EXCHANGE_CONTRACT",
        venue="BITGET",
        symbol="BTCUSDT",
        display_name="比特币 BTCUSDT",
        price=Decimal("100000"),
        change_5m=Decimal("0.50"),
        change_1h=Decimal("2.40"),
        change_24h=Decimal("5.10"),
        change_7d=Decimal("10.00"),
        funding_rate=Decimal("0.0100"),
        volume_24h=Decimal("500000000"),
        quality_status="OK",
    )
    base.update(overrides)
    return PoolQuote(**base)


def _rule(**overrides) -> SymbolPoolRule:
    base = dict(
        id="rule-1",
        pool_id="pool-1",
        name="1小时异动",
        enabled=True,
        match_mode="ANY",
        conditions=[{"type": "CHANGE_ABOVE", "window": "1h", "threshold": "1"}],
        cooldown_seconds=1800,
        quiet_start=None,
        quiet_end=None,
        channel_ids=[],
        include_in_app=True,
        last_triggered_at=None,
        last_status=None,
    )
    base.update(overrides)
    return SymbolPoolRule(**base)


def _pool() -> SymbolPool:
    return SymbolPool(id="pool-1", name="核心池", description="测试池")


class _FakeCandleService:
    def __init__(self):
        self.calls: list[tuple] = []

    async def get_candles(self, symbol, interval, limit, refresh=False):
        self.calls.append((symbol, interval, limit, refresh))
        t0 = datetime(2026, 12, 19, 0, 0, tzinfo=UTC)
        bars = [
            SimpleNamespace(
                open_time_utc=t0 + timedelta(hours=idx),
                open=100 + idx,
                high=102 + idx,
                low=98 + idx,
                close=101 + idx,
                volume=10 + idx,
            )
            for idx in range(3)
        ]
        return SimpleNamespace(bars=bars)


class _FakeTrendsService:
    def __init__(self, contracts):
        self._contracts = contracts
        self.calls = 0

    async def get_trends(self, refresh=False):
        self.calls += 1
        return SimpleNamespace(quality_status="OK", contracts=self._contracts)

    async def known_symbols(self):
        return {item.symbol for item in self._contracts}


def _contract(symbol: str, **overrides):
    base = dict(
        symbol=symbol,
        last_price="100000",
        change_5m_pct="0.5",
        change_1h_pct="2.4",
        change_24h_pct="5.1",
        change_7d_pct="10",
        funding_rate="0.0001",
        usdt_volume_24h="500000000",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


# ---------- 契约校验 ----------


def test_pool_member_and_rule_input_validation():
    with pytest.raises(ValidationError):
        PoolMemberCreate(kind="SECURITY", venue="BITGET", symbol="CN:600519")
    with pytest.raises(ValidationError):
        PoolMemberCreate(kind="EXCHANGE_CONTRACT", symbol="BTCUSDT")
    member = PoolMemberCreate(kind="CRYPTO_SPOT", venue="BINANCE", symbol=" btcusdt ")
    assert member.symbol == "BTCUSDT"

    with pytest.raises(ValidationError):
        RuleCondition(type="CHANGE_ABOVE", threshold="1")
    with pytest.raises(ValidationError):
        RuleCondition(type="PRICE_ABOVE", window="1h", threshold="1")
    with pytest.raises(ValidationError):
        RuleCondition(type="PRICE_ABOVE", threshold="0")
    with pytest.raises(ValidationError):
        RuleCondition(type="CHANGE_ABOVE", window="1h", threshold="abc")
    condition = RuleCondition(type="CHANGE_ABOVE", window="1h", threshold=" 1.50 ")
    assert condition.threshold == "1.5"

    base = dict(
        pool_id="11111111-1111-1111-1111-111111111111",
        name="规则",
        conditions=[{"type": "PRICE_ABOVE", "threshold": "1"}],
    )
    with pytest.raises(ValidationError):
        PoolRuleInput(**base, quiet_start="01:00")
    with pytest.raises(ValidationError):
        PoolRuleInput(**base, quiet_start="25:00", quiet_end="02:00")
    with pytest.raises(ValidationError):
        PoolRuleInput(**base, quiet_start="01:00", quiet_end="01:00")
    with pytest.raises(ValidationError):
        PoolRuleInput(**base)
    with pytest.raises(ValidationError):
        PoolRuleInput(**{**base, "conditions": []})
    rule = PoolRuleInput(
        **base,
        include_in_app=True,
        channel_ids=["a", "b", "a"],
        quiet_start="01:00",
        quiet_end="08:00",
    )
    assert rule.channel_ids == ["a", "b"]
    assert rule.quiet_start == "01:00" and rule.quiet_end == "08:00"


# ---------- 池 / 成员 / 规则 CRUD ----------


async def test_pool_and_member_crud_and_validation(factory, monkeypatch):
    async with factory() as session:
        async with session.begin():
            await _seed_security(session)
            pool = await service.create_pool(session, PoolCreate(name=" 核心池 ", description=" "))
            assert pool.name == "核心池" and pool.description is None
            pool_id = pool.id

            updated = await service.update_pool(
                session, pool_id, PoolUpdate(name="核心池2", description="混合池")
            )
            assert updated.name == "核心池2" and updated.description == "混合池"

            with pytest.raises(AppError) as unknown_security:
                await service.add_member(
                    session, pool_id, PoolMemberCreate(kind="SECURITY", symbol="CN:000001")
                )
            assert unknown_security.value.code == "SYMBOL_POOL_SYMBOL_UNKNOWN"

            sec_dto, created = await service.add_member(
                session, pool_id, PoolMemberCreate(kind="SECURITY", symbol="cn:600519")
            )
            assert created is True
            assert sec_dto.item_key == "SECURITY:CN:600519"
            assert sec_dto.display_name == "贵州茅台 CN:600519"

            again, created_again = await service.add_member(
                session, pool_id, PoolMemberCreate(kind="SECURITY", symbol="CN:600519")
            )
            assert created_again is False and again.id == sec_dto.id

            with pytest.raises(AppError) as unknown_contract:
                await service.add_member(
                    session,
                    pool_id,
                    PoolMemberCreate(
                        kind="EXCHANGE_CONTRACT", venue="BITGET", symbol="NOPEUSDT"
                    ),
                    known_symbols_by_venue={"BITGET": {"BTCUSDT"}},
                )
            assert unknown_contract.value.code == "SYMBOL_POOL_SYMBOL_UNKNOWN"

            contract_dto, _ = await service.add_member(
                session,
                pool_id,
                PoolMemberCreate(kind="EXCHANGE_CONTRACT", venue="BITGET", symbol="btcusdt"),
                known_symbols_by_venue={"BITGET": {"BTCUSDT"}},
            )
            assert contract_dto.item_key == "EXCHANGE_CONTRACT:BITGET:BTCUSDT"
            assert contract_dto.display_name == "比特币 BTCUSDT"

            spot_dto, _ = await service.add_member(
                session,
                pool_id,
                PoolMemberCreate(kind="CRYPTO_SPOT", venue="BINANCE", symbol="ETHUSDT"),
            )
            assert spot_dto.item_key == "CRYPTO_SPOT:BINANCE:ETHUSDT"
            assert spot_dto.display_name == "以太坊 ETHUSDT"

            members = await service.list_member_rows(session, pool_id)
            assert len(members) == 3
            dto_list = await service.list_members(session, pool_id)
            assert [item.display_name for item in dto_list.items] == [
                "贵州茅台 CN:600519",
                "比特币 BTCUSDT",
                "以太坊 ETHUSDT",
            ]

            monkeypatch.setattr(service, "MAX_POOL_MEMBERS", 3)
            with pytest.raises(AppError) as limit:
                await service.add_member(
                    session,
                    pool_id,
                    PoolMemberCreate(kind="CRYPTO_SPOT", venue="BITGET", symbol="BTCUSDT"),
                )
            assert limit.value.code == "SYMBOL_POOL_MEMBER_LIMIT"
            # 已存在的成员命中幂等分支，不受上限影响
            same, created_same = await service.add_member(
                session, pool_id, PoolMemberCreate(kind="SECURITY", symbol="CN:600519")
            )
            assert created_same is False and same.id == sec_dto.id

            await service.remove_member(session, pool_id, spot_dto.id)
            assert len(await service.list_member_rows(session, pool_id)) == 2
            with pytest.raises(AppError) as missing_member:
                await service.remove_member(session, pool_id, spot_dto.id)
            assert missing_member.value.code == "SYMBOL_POOL_MEMBER_NOT_FOUND"

            pools = await service.list_pools(session)
            assert pools.items[0].member_count == 2
            assert pools.items[0].rule_count == 0

            await service.delete_pool(session, pool_id)
            assert (await service.list_pools(session)).items == []
            with pytest.raises(AppError) as missing_pool:
                await service.delete_pool(session, pool_id)
            assert missing_pool.value.code == "SYMBOL_POOL_NOT_FOUND"


async def test_remove_member_clears_cooldown_state(factory):
    async with factory() as session:
        async with session.begin():
            pool = await service.create_pool(session, PoolCreate(name="冷却状态池"))
            member, _ = await service.add_member(
                session,
                pool.id,
                PoolMemberCreate(kind="CRYPTO_SPOT", venue="BITGET", symbol="BTCUSDT"),
            )
            rule = await service.create_rule(
                session,
                PoolRuleInput(
                    pool_id=pool.id,
                    name="价格异动",
                    enabled=True,
                    conditions=[{"type": "PRICE_ABOVE", "threshold": "1"}],
                    include_in_app=True,
                ),
            )
            session.add(
                SymbolPoolState(
                    rule_id=rule.id,
                    item_key=member.item_key,
                    trigger_count=1,
                )
            )
            await session.flush()
            await service.remove_member(session, pool.id, member.id)
            state = await session.scalar(
                select(SymbolPoolState).where(
                    SymbolPoolState.rule_id == rule.id,
                    SymbolPoolState.item_key == member.item_key,
                )
            )
            assert state is None
            # 其它规则的冷却状态不受影响
            other_rule = await service.create_rule(
                session,
                PoolRuleInput(
                    pool_id=pool.id,
                    name="另一条规则",
                    enabled=True,
                    conditions=[{"type": "PRICE_BELOW", "threshold": "1"}],
                    include_in_app=True,
                ),
            )
            session.add(
                SymbolPoolState(
                    rule_id=other_rule.id,
                    item_key=member.item_key,
                    trigger_count=1,
                )
            )
            await session.flush()
            re_added, _ = await service.add_member(
                session,
                pool.id,
                PoolMemberCreate(kind="CRYPTO_SPOT", venue="BITGET", symbol="BTCUSDT"),
            )
            await service.remove_member(session, pool.id, re_added.id)
            assert (
                await session.scalar(
                    select(SymbolPoolState).where(SymbolPoolState.rule_id == other_rule.id)
                )
            ) is None


async def test_pool_limit_and_rule_crud(factory, monkeypatch):
    async with factory() as session:
        async with session.begin():
            monkeypatch.setattr(service, "MAX_POOLS", 1)
            pool = await service.create_pool(session, PoolCreate(name="A"))
            with pytest.raises(AppError) as limit:
                await service.create_pool(session, PoolCreate(name="B"))
            assert limit.value.code == "SYMBOL_POOL_LIMIT"

            body = PoolRuleInput(
                pool_id=pool.id,
                name=" 价格突破 ",
                enabled=False,
                match_mode="ALL",
                conditions=[
                    {"type": "PRICE_ABOVE", "threshold": "100"},
                    {"type": "CHANGE_ABOVE", "window": "24h", "threshold": "3"},
                ],
                cooldown_seconds=60,
                channel_ids=["ch-1"],
                include_in_app=True,
            )
            created = await service.create_rule(session, body)
            assert created.name == "价格突破"
            assert created.pool_name == "A"
            assert created.conditions[0].type == "PRICE_ABOVE"
            assert created.conditions[0].window is None
            assert created.conditions[0].threshold == "100"
            assert created.channel_ids == ["ch-1"]

            listed = await service.list_rules(session, pool.id)
            assert len(listed.items) == 1 and listed.items[0].id == created.id

            updated = await service.update_rule(
                session,
                created.id,
                PoolRuleInput(
                    pool_id=pool.id,
                    name="价格突破v2",
                    enabled=True,
                    match_mode="ANY",
                    conditions=[{"type": "PRICE_BELOW", "threshold": "50"}],
                    cooldown_seconds=120,
                    include_in_app=True,
                ),
            )
            assert updated.name == "价格突破v2" and updated.enabled is True
            assert updated.conditions[0].type == "PRICE_BELOW"

            other_pool = SymbolPool(name="B")
            session.add(other_pool)
            await session.flush()
            with pytest.raises(AppError) as mismatch:
                await service.update_rule(
                    session,
                    created.id,
                    PoolRuleInput(
                        pool_id=other_pool.id,
                        name="移动到其它池",
                        conditions=[{"type": "PRICE_BELOW", "threshold": "50"}],
                        include_in_app=True,
                    ),
                )
            assert mismatch.value.code == "SYMBOL_POOL_RULE_POOL_MISMATCH"

            session.add(
                SymbolPoolState(
                    rule_id=created.id,
                    item_key="EXCHANGE_CONTRACT:BITGET:BTCUSDT",
                    trigger_count=1,
                )
            )
            await session.flush()
            await service.delete_rule(session, created.id)
            assert (await service.list_rules(session)).items == []
            assert (
                await session.scalar(
                    select(SymbolPoolState).where(SymbolPoolState.rule_id == created.id)
                )
            ) is None
            with pytest.raises(AppError) as missing_rule:
                await service.delete_rule(session, created.id)
            assert missing_rule.value.code == "SYMBOL_POOL_RULE_NOT_FOUND"

            with pytest.raises(AppError) as missing_pool_rule:
                await service.create_rule(
                    session,
                    PoolRuleInput(
                        pool_id="00000000-0000-0000-0000-000000000001",
                        name="x",
                        conditions=[{"type": "PRICE_ABOVE", "threshold": "1"}],
                        include_in_app=True,
                    ),
                )
            assert missing_pool_rule.value.code == "SYMBOL_POOL_NOT_FOUND"


# ---------- 条件评估 ----------


def test_evaluate_rule_for_quote_conditions_and_match_modes():
    quote = _quote()
    change_rule = _rule()
    matched = evaluate_rule_for_quote(change_rule, quote)
    assert matched and matched[0]["type"] == "CHANGE_ABOVE"
    assert matched[0]["window"] == "1h"
    assert matched[0]["value"] == "1小时涨跌幅 +2.40%"
    assert matched[0]["text"] == "1小时涨跌幅 +2.40%（1小时涨跌幅高于 1%）"

    price_above = _rule(
        conditions=[{"type": "PRICE_ABOVE", "window": None, "threshold": "100001"}]
    )
    assert evaluate_rule_for_quote(price_above, quote) is None
    price_below = _rule(conditions=[{"type": "PRICE_BELOW", "threshold": "100001"}])
    assert evaluate_rule_for_quote(price_below, quote)

    funding = _rule(conditions=[{"type": "FUNDING_RATE_BELOW", "threshold": "0.02"}])
    assert evaluate_rule_for_quote(funding, quote)
    volume = _rule(conditions=[{"type": "VOLUME24H_ABOVE", "threshold": "100000000"}])
    assert evaluate_rule_for_quote(volume, quote)

    all_mode = _rule(
        match_mode="ALL",
        conditions=[
            {"type": "CHANGE_ABOVE", "window": "1h", "threshold": "1"},
            {"type": "CHANGE_ABOVE", "window": "5m", "threshold": "1"},
        ],
    )
    assert evaluate_rule_for_quote(all_mode, quote) is None
    any_mode = _rule(
        match_mode="ANY",
        conditions=[
            {"type": "CHANGE_ABOVE", "window": "1h", "threshold": "1"},
            {"type": "CHANGE_ABOVE", "window": "5m", "threshold": "1"},
        ],
    )
    assert len(evaluate_rule_for_quote(any_mode, quote)) == 1

    missing = _quote(change_5m=None)
    no_metric = _rule(conditions=[{"type": "CHANGE_ABOVE", "window": "5m", "threshold": "0"}])
    assert evaluate_rule_for_quote(no_metric, missing) is None
    assert evaluate_rule_for_quote(_rule(conditions=[]), quote) is None


# ---------- 卡片与 K 线 ----------


async def test_build_pool_event_notification_card_and_kline():
    rule = _rule()
    quote = _quote()
    matched = evaluate_rule_for_quote(rule, quote)
    candles = _FakeCandleService()
    now = datetime(2026, 12, 20, 4, 0, tzinfo=UTC)
    notification = await build_pool_event_notification(
        event_id="evt-1",
        rule=rule,
        pool=_pool(),
        triggered=[(quote, matched)],
        now=now,
        candle_service=candles,
    )
    assert notification["title"] == "【TickRadar 标的池触发】1小时异动（比特币 BTCUSDT）"
    assert "标的池：核心池" in notification["body"]
    assert "1小时涨跌幅 +2.40%" in notification["body"]
    assert notification["items"][0]["symbol"] == "BTCUSDT"
    assert notification["items"][0]["display_name"] == "比特币 BTCUSDT"
    assert notification["items"][0]["matched"][0]["type"] == "CHANGE_ABOVE"

    card = notification["card"]
    assert card["schema"] == "2.0"
    assert card["header"]["template"] == "red"
    assert "比特币 BTCUSDT" in card["header"]["title"]["content"]
    card_text = json.dumps(card, ensure_ascii=False)
    assert '"img_key": "__kline__:POOL:evt-1:BITGET:BTCUSDT"' in card_text
    assert "触发条件" in card_text and "现价" in card_text
    assert "▲ +2.40%" in card_text and "+2.40%%" not in card_text
    assert '"text": "▲ +2.40%", "color": "red"' in card_text
    assert '"text": "▲ +5.10%", "color": "red"' in card_text

    charts = notification["kline_charts"]
    assert len(charts) == 1
    assert charts[0]["key"] == "POOL:evt-1:BITGET:BTCUSDT"
    assert charts[0]["title"] == "比特币 BTCUSDT"
    assert charts[0]["interval"] == "1H"
    assert charts[0]["change_pct"] == 2.4
    assert charts[0]["bars"][0] == {
        "t": "12-19 08:00",
        "o": 100.0,
        "h": 102.0,
        "l": 98.0,
        "c": 101.0,
        "v": 10.0,
    }
    assert candles.calls == [("CX:BITGET:PERP:BTCUSDT", "1h", 48, False)]

    # 5 分钟窗口条件使用 5m 周期；无 K 线服务时不出图
    rule_5m = _rule(conditions=[{"type": "CHANGE_ABOVE", "window": "5m", "threshold": "0.1"}])
    matched_5m = evaluate_rule_for_quote(rule_5m, quote)
    fast = _FakeCandleService()
    await build_pool_event_notification(
        event_id="evt-2",
        rule=rule_5m,
        pool=_pool(),
        triggered=[(quote, matched_5m)],
        now=now,
        candle_service=fast,
    )
    assert fast.calls[0][1] == "5m"
    plain = await build_pool_event_notification(
        event_id="evt-3",
        rule=rule,
        pool=_pool(),
        triggered=[(quote, matched)],
        now=now,
    )
    assert plain["kline_charts"] == []
    assert "__kline__" not in json.dumps(plain["card"], ensure_ascii=False)

    # 现货/证券不生成 K 线
    spot_quote = _quote(
        item_key="CRYPTO_SPOT:BINANCE:BTCUSDT",
        kind="CRYPTO_SPOT",
        venue="BINANCE",
        display_name="比特币 BTCUSDT",
    )
    spot = await build_pool_event_notification(
        event_id="evt-4",
        rule=rule,
        pool=_pool(),
        triggered=[(spot_quote, matched)],
        now=now,
        candle_service=candles,
    )
    assert spot["kline_charts"] == []

    # 股票与合约同时命中：同一张卡片既列出股票也列出合约，并为合约生成 K 线
    stock_quote = _quote(
        item_key="SECURITY:US:MU",
        kind="SECURITY",
        venue=None,
        symbol="US:MU",
        display_name="美光科技 US:MU",
        change_5m=None,
        change_1h=None,
        change_24h=Decimal("-6.22"),
    )
    contract_quote = _quote(
        item_key="EXCHANGE_CONTRACT:BITGET:MUUSDT",
        kind="EXCHANGE_CONTRACT",
        venue="BITGET",
        symbol="MUUSDT",
        display_name="美光科技 MUUSDT",
        change_24h=Decimal("-2.10"),
    )
    mixed_candles = _FakeCandleService()
    mixed = await build_pool_event_notification(
        event_id="evt-5",
        rule=rule,
        pool=_pool(),
        triggered=[(stock_quote, matched), (contract_quote, matched)],
        now=now,
        candle_service=mixed_candles,
    )
    assert mixed["title"].startswith("【TickRadar 标的池触发】1小时异动（美光科技 US:MU 等 2 个）")
    mixed_text = json.dumps(mixed["card"], ensure_ascii=False)
    assert "美光科技 US:MU" in mixed_text and "美光科技 MUUSDT" in mixed_text
    assert [c["key"] for c in mixed["kline_charts"]] == [
        "POOL:evt-5:BITGET:MUUSDT"
    ]
    assert mixed["kline_charts"][0]["title"] == "美光科技 MUUSDT"
    assert mixed_candles.calls == [("CX:BITGET:PERP:MUUSDT", "1h", 48, False)]

    # 两个合约同时命中：最多生成 2 张 K 线
    second_contract = _quote(
        item_key="EXCHANGE_CONTRACT:BITGET:AAPLUSDT",
        kind="EXCHANGE_CONTRACT",
        venue="BITGET",
        symbol="AAPLUSDT",
        display_name="苹果 AAPLUSDT",
        change_24h=Decimal("-3.50"),
    )
    both_candles = _FakeCandleService()
    both = await build_pool_event_notification(
        event_id="evt-6",
        rule=rule,
        pool=_pool(),
        triggered=[(contract_quote, matched), (second_contract, matched)],
        now=now,
        candle_service=both_candles,
    )
    assert [c["key"] for c in both["kline_charts"]] == [
        "POOL:evt-6:BITGET:MUUSDT",
        "POOL:evt-6:BITGET:AAPLUSDT",
    ]

    # 仅股票触发时，附带同基础代码的关联合约行情，并为该合约生成 K 线
    related_candles = _FakeCandleService()
    related = await build_pool_event_notification(
        event_id="evt-7",
        rule=rule,
        pool=_pool(),
        triggered=[(stock_quote, matched)],
        related=[contract_quote],
        now=now,
        candle_service=related_candles,
    )
    related_text = json.dumps(related["card"], ensure_ascii=False)
    assert "关联标的（未触发）" in related_text
    assert "美光科技 MUUSDT" in related_text
    assert "794.81" not in related_text  # 使用 fixture 价格 100000
    assert "交易所合约" in related_text
    assert "关联合约/标的行情" in related["body"]
    assert "美光科技 MUUSDT 现价 100000" in related["body"]
    assert [c["key"] for c in related["kline_charts"]] == [
        "POOL:evt-7:BITGET:MUUSDT"
    ]
    assert related_candles.calls == [("CX:BITGET:PERP:MUUSDT", "1h", 48, False)]


def test_select_related_quotes_matches_base_symbol_and_limits():
    from cross_market.modules.symbol_pools.application.monitor import select_related_quotes

    members = [
        SimpleNamespace(item_key="SECURITY:US:MU"),
        SimpleNamespace(item_key="EXCHANGE_CONTRACT:BITGET:MUUSDT"),
        SimpleNamespace(item_key="EXCHANGE_CONTRACT:BINANCE:MUUSDT"),
        SimpleNamespace(item_key="EXCHANGE_CONTRACT:BITGET:AAPLUSDT"),
    ]
    stock = _quote(
        item_key="SECURITY:US:MU",
        kind="SECURITY",
        venue=None,
        symbol="US:MU",
        display_name="美光科技 US:MU",
    )
    bitget = _quote(
        item_key="EXCHANGE_CONTRACT:BITGET:MUUSDT",
        symbol="MUUSDT",
        display_name="美光科技 MUUSDT",
    )
    binance = _quote(
        item_key="EXCHANGE_CONTRACT:BINANCE:MUUSDT",
        venue="BINANCE",
        symbol="MUUSDT",
        display_name="美光科技 MUUSDT",
    )
    aapl = _quote(
        item_key="EXCHANGE_CONTRACT:BITGET:AAPLUSDT",
        symbol="AAPLUSDT",
        display_name="苹果 AAPLUSDT",
    )
    quotes = {q.item_key: q for q in (stock, bitget, binance, aapl)}
    related = select_related_quotes(members, quotes, [stock])
    assert [q.item_key for q in related] == [
        "EXCHANGE_CONTRACT:BITGET:MUUSDT",
        "EXCHANGE_CONTRACT:BINANCE:MUUSDT",
    ]


# ---------- 触发、冷却、静默与渠道 ----------


async def _seed_rule_scene(factory, **rule_overrides):
    async with factory() as session:
        async with session.begin():
            channel = await _seed_channel(session)
            pool = SymbolPool(id="pool-1", name="核心池")
            session.add(pool)
            session.add(
                SymbolPoolMember(
                    id="member-1",
                    pool_id="pool-1",
                    kind="EXCHANGE_CONTRACT",
                    venue="BITGET",
                    symbol="BTCUSDT",
                    item_key="EXCHANGE_CONTRACT:BITGET:BTCUSDT",
                )
            )
            await session.flush()
            fields = dict(
                id="rule-1",
                pool_id="pool-1",
                name="1小时异动",
                enabled=True,
                match_mode="ANY",
                conditions=[{"type": "CHANGE_ABOVE", "window": "1h", "threshold": "1"}],
                cooldown_seconds=1800,
                channel_ids=[channel.id],
                include_in_app=True,
            )
            fields.update(rule_overrides)
            session.add(SymbolPoolRule(**fields))
    return channel.id


async def test_evaluate_pool_rules_triggers_enqueues_and_respects_cooldown(factory):
    await _seed_rule_scene(factory)
    now = datetime(2026, 12, 20, 4, 0, tzinfo=UTC)
    quotes = {"EXCHANGE_CONTRACT:BITGET:BTCUSDT": _quote()}

    async with factory() as session:
        async with session.begin():
            first = await evaluate_pool_rules(session, quotes, now=now)
    assert first == {"evaluated": 1, "triggered": 1, "events": 1, "skipped": 0}

    async with factory() as session:
        outbox = list(await session.scalars(select(NotificationOutbox)))
        assert {row.channel for row in outbox} == {"IN_APP", "FEISHU"}
        payload = outbox[0].payload
        assert payload["kind"] == "SYMBOL_POOL_TRIGGER"
        assert payload["feishu_card"]["schema"] == "2.0"
        assert payload["event_id"] == outbox[0].event_id
        event = await session.get(SymbolPoolEvent, outbox[0].event_id)
        assert event is not None
        assert event.item_count == 1 and event.rule_name == "1小时异动"
        assert event.symbols_summary == "比特币 BTCUSDT"
        state = await session.get(
            SymbolPoolState, ("rule-1", "EXCHANGE_CONTRACT:BITGET:BTCUSDT")
        )
        assert state.trigger_count == 1
        rule = await session.get(SymbolPoolRule, "rule-1")
        assert rule.last_status == "TRIGGERED" and rule.last_triggered_at is not None

    # 冷却期内再次满足条件不重复触发
    async with factory() as session:
        async with session.begin():
            second = await evaluate_pool_rules(session, quotes, now=now + timedelta(minutes=5))
    assert second == {"evaluated": 1, "triggered": 0, "events": 0, "skipped": 1}

    # 冷却结束后再次触发，计数累加
    async with factory() as session:
        async with session.begin():
            third = await evaluate_pool_rules(session, quotes, now=now + timedelta(minutes=31))
    assert third["triggered"] == 1 and third["events"] == 1
    async with factory() as session:
        state = await session.get(
            SymbolPoolState, ("rule-1", "EXCHANGE_CONTRACT:BITGET:BTCUSDT")
        )
        assert state.trigger_count == 2
        assert len(list(await session.scalars(select(SymbolPoolEvent)))) == 2

    # 强制忽略冷却（即时检查/手动触发场景）
    async with factory() as session:
        async with session.begin():
            forced = await evaluate_pool_rules(
                session,
                quotes,
                now=now + timedelta(minutes=32),
                force_rule_id="rule-1",
                ignore_cooldown=True,
            )
    assert forced["triggered"] == 1 and forced["events"] == 1


async def test_evaluate_pool_rules_attaches_related_contract_quotes(factory):
    async with factory() as session:
        async with session.begin():
            channel = await _seed_channel(session)
            session.add(SymbolPool(id="pool-1", name="美股与合约池"))
            session.add(
                SymbolPoolMember(
                    id="member-stock",
                    pool_id="pool-1",
                    kind="SECURITY",
                    venue=None,
                    symbol="US:MU",
                    item_key="SECURITY:US:MU",
                )
            )
            session.add(
                SymbolPoolMember(
                    id="member-contract",
                    pool_id="pool-1",
                    kind="EXCHANGE_CONTRACT",
                    venue="BITGET",
                    symbol="MUUSDT",
                    item_key="EXCHANGE_CONTRACT:BITGET:MUUSDT",
                )
            )
            session.add(
                SymbolPoolMember(
                    id="member-other",
                    pool_id="pool-1",
                    kind="EXCHANGE_CONTRACT",
                    venue="BITGET",
                    symbol="AAPLUSDT",
                    item_key="EXCHANGE_CONTRACT:BITGET:AAPLUSDT",
                )
            )
            session.add(
                SymbolPoolRule(
                    id="rule-1",
                    pool_id="pool-1",
                    name="股票24h异动",
                    enabled=True,
                    match_mode="ANY",
                    conditions=[
                        {"type": "CHANGE_BELOW", "window": "24h", "threshold": "-3"}
                    ],
                    cooldown_seconds=1800,
                    channel_ids=[channel.id],
                    include_in_app=True,
                )
            )
    stock = _quote(
        item_key="SECURITY:US:MU",
        kind="SECURITY",
        venue=None,
        symbol="US:MU",
        display_name="美光科技 US:MU",
        price=Decimal("806.37"),
        change_5m=None,
        change_1h=None,
        change_24h=Decimal("-6.22"),
    )
    contract = _quote(
        item_key="EXCHANGE_CONTRACT:BITGET:MUUSDT",
        symbol="MUUSDT",
        display_name="美光科技 MUUSDT",
        price=Decimal("794.81"),
        change_1h=Decimal("-0.04"),
        change_24h=Decimal("-1.68"),
    )
    other = _quote(
        item_key="EXCHANGE_CONTRACT:BITGET:AAPLUSDT",
        symbol="AAPLUSDT",
        display_name="苹果 AAPLUSDT",
        price=Decimal("339.44"),
        change_24h=Decimal("-0.44"),
    )
    quotes = {q.item_key: q for q in (stock, contract, other)}
    now = datetime(2026, 12, 21, 1, 36, tzinfo=UTC)
    async with factory() as session:
        async with session.begin():
            result = await evaluate_pool_rules(session, quotes, now=now)
    assert result == {"evaluated": 1, "triggered": 1, "events": 1, "skipped": 0}
    async with factory() as session:
        outbox = list(await session.scalars(select(NotificationOutbox)))
        payload = outbox[0].payload
        card_text = json.dumps(payload["feishu_card"], ensure_ascii=False)
        assert "关联标的（未触发）" in card_text
        assert "美光科技 MUUSDT" in card_text and "794.81" in card_text
        assert "苹果 AAPLUSDT" not in card_text
        assert [item["symbol"] for item in payload["items"]] == ["US:MU"]


async def test_evaluate_pool_rules_skips_quiet_window(factory):
    await _seed_rule_scene(factory, quiet_start="00:00", quiet_end="23:59")
    quotes = {"EXCHANGE_CONTRACT:BITGET:BTCUSDT": _quote()}
    now = datetime(2026, 12, 20, 4, 0, tzinfo=UTC)  # 北京时间 12:00
    async with factory() as session:
        async with session.begin():
            result = await evaluate_pool_rules(session, quotes, now=now)
    assert result == {"evaluated": 1, "triggered": 0, "events": 0, "skipped": 1}
    async with factory() as session:
        rule = await session.get(SymbolPoolRule, "rule-1")
        assert rule.last_status == "SKIPPED_QUIET" and rule.last_triggered_at is None
        assert list(await session.scalars(select(SymbolPoolEvent))) == []
        assert list(await session.scalars(select(NotificationOutbox))) == []


async def test_evaluate_pool_rules_channel_unavailable_and_no_members(factory):
    await _seed_rule_scene(
        factory, channel_ids=["missing-channel"], include_in_app=False
    )
    quotes = {"EXCHANGE_CONTRACT:BITGET:BTCUSDT": _quote()}
    now = datetime(2026, 12, 20, 4, 0, tzinfo=UTC)
    async with factory() as session:
        async with session.begin():
            result = await evaluate_pool_rules(session, quotes, now=now)
    assert result["triggered"] == 0 and result["skipped"] == 1
    async with factory() as session:
        rule = await session.get(SymbolPoolRule, "rule-1")
        assert rule.last_status == "CHANNEL_UNAVAILABLE"
        assert list(await session.scalars(select(SymbolPoolEvent))) == []
        assert list(await session.scalars(select(NotificationOutbox))) == []
        assert (
            await session.get(
                SymbolPoolState, ("rule-1", "EXCHANGE_CONTRACT:BITGET:BTCUSDT")
            )
        ) is None

    # 没有行情（价格缺失）时不命中，也不写状态
    async with factory() as session:
        async with session.begin():
            await session.execute(
                SymbolPoolState.__table__.delete()
            )
    async with factory() as session:
        async with session.begin():
            no_price = await evaluate_pool_rules(
                session,
                {"EXCHANGE_CONTRACT:BITGET:BTCUSDT": _quote(price=None)},
                now=now,
            )
    assert no_price == {"evaluated": 1, "triggered": 0, "events": 0, "skipped": 0}


async def test_preview_rule_matches_without_side_effects(factory):
    await _seed_rule_scene(factory)
    trends = _FakeTrendsService([_contract("BTCUSDT")])
    async with factory() as session:
        rule = await session.get(SymbolPoolRule, "rule-1")
        result = await preview_rule(
            session,
            rule,
            services={
                "exchange_trends_bitget": trends,
                "exchange_trends_binance": None,
                "quote_service": None,
                "spot_service": None,
            },
            now=datetime(2026, 12, 20, 4, 0, tzinfo=UTC),
        )
    assert result["rule_id"] == "rule-1"
    assert result["member_count"] == 1
    assert result["matched_count"] == 1
    assert result["items"][0]["symbol"] == "BTCUSDT"
    assert result["items"][0]["change_1h"] == "+2.40%"
    async with factory() as session:
        assert list(await session.scalars(select(SymbolPoolEvent))) == []
        assert list(await session.scalars(select(NotificationOutbox))) == []


# ---------- 行情聚合与现货解析 ----------


async def test_collect_quotes_merges_contracts_securities_and_spots(factory):
    async with factory() as session:
        async with session.begin():
            await _seed_security(session)
    members = [
        SimpleNamespace(
            item_key="EXCHANGE_CONTRACT:BITGET:BTCUSDT",
            kind="EXCHANGE_CONTRACT",
            venue="BITGET",
            symbol="BTCUSDT",
        ),
        SimpleNamespace(
            item_key="EXCHANGE_CONTRACT:BINANCE:ETHUSDT",
            kind="EXCHANGE_CONTRACT",
            venue="BINANCE",
            symbol="ETHUSDT",
        ),
        SimpleNamespace(
            item_key="SECURITY:CN:600519",
            kind="SECURITY",
            venue=None,
            symbol="CN:600519",
        ),
        SimpleNamespace(
            item_key="CRYPTO_SPOT:BINANCE:BTCUSDT",
            kind="CRYPTO_SPOT",
            venue="BINANCE",
            symbol="BTCUSDT",
        ),
    ]

    quote_calls: list[list[str]] = []

    class _QuoteService:
        settings = SimpleNamespace(quote_max_symbols=50)

        async def get_quotes(self, symbols, refresh=False):
            quote_calls.append(list(symbols))
            return SimpleNamespace(
                quotes=[
                    SimpleNamespace(
                        symbol="CN:600519",
                        price="1500.5",
                        change_percent="1.25",
                        name="贵州茅台",
                        quality_status="OK",
                    )
                ]
            )

        async def snapshot(self, symbols):  # pragma: no cover - 不应回退到纯缓存
            raise AssertionError("应优先调用 get_quotes")

    class _SpotService:
        async def snapshot(self, items):
            assert items == [("BINANCE", "BTCUSDT")]
            return {
                "CRYPTO_SPOT:BINANCE:BTCUSDT": SimpleNamespace(
                    price="95000", change_24h="2.5", volume_24h="123456"
                )
            }

    quotes = await collect_quotes(
        members,
        exchange_trends_bitget=_FakeTrendsService([_contract("BTCUSDT")]),
        exchange_trends_binance=_FakeTrendsService(
            [_contract("ETHUSDT", last_price="3400", change_1h_pct="-1.2")]
        ),
        quote_service=_QuoteService(),
        spot_service=_SpotService(),
        names={"BTC": "比特币", "ETH": "以太坊"},
    )
    btc = quotes["EXCHANGE_CONTRACT:BITGET:BTCUSDT"]
    assert btc.display_name == "比特币 BTCUSDT"
    assert btc.price == Decimal("100000")
    assert btc.funding_rate == Decimal("0.0100")  # 原始比率 0.0001 × 100
    assert btc.volume_24h == Decimal("500000000")
    assert btc.quality_status == "OK"

    eth = quotes["EXCHANGE_CONTRACT:BINANCE:ETHUSDT"]
    assert eth.display_name == "以太坊 ETHUSDT"
    assert eth.change_1h == Decimal("-1.2")

    security = quotes["SECURITY:CN:600519"]
    assert security.display_name == "贵州茅台 CN:600519"
    assert security.price == Decimal("1500.5")
    assert security.change_24h == Decimal("1.25")
    assert quote_calls == [["CN:600519"]]

    spot = quotes["CRYPTO_SPOT:BINANCE:BTCUSDT"]
    assert spot.display_name == "比特币 BTCUSDT"
    assert spot.price == Decimal("95000") and spot.change_24h == Decimal("2.5")

    # 服务缺失时仍返回占位行情，不抛错
    empty = await collect_quotes(members, names={})
    assert empty["EXCHANGE_CONTRACT:BITGET:BTCUSDT"].price is None
    assert empty["EXCHANGE_CONTRACT:BITGET:BTCUSDT"].quality_status == "UNAVAILABLE"
    assert empty["SECURITY:CN:600519"].quality_status == "UNAVAILABLE"
    assert "CRYPTO_SPOT:BINANCE:BTCUSDT" not in empty


async def test_crypto_spot_service_parses_binance_and_bitget_with_cache():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.url.host == "api.binance.com":
            return httpx.Response(
                200,
                json={
                    "symbol": "BTCUSDT",
                    "lastPrice": "95000.5",
                    "priceChangePercent": "2.5",
                    "quoteVolume": "123456789",
                    "highPrice": "96000",
                    "lowPrice": "92000",
                },
            )
        if request.url.host == "api.bitget.com":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "lastPr": "3400.2",
                            "change24h": "0.05",
                            "usdtVolume": "987654",
                            "high24h": "3500",
                            "low24h": "3300",
                        }
                    ]
                },
            )
        return httpx.Response(200, json={"data": []})

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client,
        fakeredis.aioredis.FakeRedis(decode_responses=True) as redis,
    ):
        spot = CryptoSpotService(client, redis)
        result = await spot.snapshot(
            [("BINANCE", "BTCUSDT"), ("BITGET", "ETHUSDT"), ("OKX", "BTCUSDT")]
        )
        assert set(result) == {
            "CRYPTO_SPOT:BINANCE:BTCUSDT",
            "CRYPTO_SPOT:BITGET:ETHUSDT",
        }
        btc = result["CRYPTO_SPOT:BINANCE:BTCUSDT"]
        assert btc.price == Decimal("95000.5")
        assert btc.change_24h == Decimal("2.5")
        assert btc.volume_24h == Decimal("123456789")
        eth = result["CRYPTO_SPOT:BITGET:ETHUSDT"]
        assert eth.price == Decimal("3400.2")
        assert eth.change_24h == Decimal("5.0")  # 比率 × 100
        assert eth.volume_24h == Decimal("987654")
        assert len(calls) == 2

        # 第二次读取命中 10 秒缓存，不再请求上游
        again = await spot.snapshot([("BINANCE", "BTCUSDT"), ("BITGET", "ETHUSDT")])
        assert len(calls) == 2
        assert again["CRYPTO_SPOT:BINANCE:BTCUSDT"].price == Decimal("95000.5")

        # 上游报错时按缺失处理
        assert await spot.snapshot([]) == {}


# ---------- Worker 任务与诊断 ----------


async def test_worker_evaluate_pool_once_triggers_and_idle(factory):
    await _seed_rule_scene(
        factory, channel_ids=[], include_in_app=True, cooldown_seconds=60
    )
    trends = _FakeTrendsService([_contract("BTCUSDT")])
    async with fakeredis.aioredis.FakeRedis(decode_responses=True) as redis:
        runtime = WorkerRuntime(redis, Settings())
        await redis.set(runtime.settings.worker_lock_key, runtime.owner)
        result = await evaluate_pool_once(
            runtime,
            session_factory=factory,
            exchange_trends_service=trends,
        )
        assert result == ("success", 1, 0, "POOL_TRIGGERED")
        assert trends.calls == 1

        # 冷却期内不再触发，任务回到 idle
        again = await evaluate_pool_once(
            runtime,
            session_factory=factory,
            exchange_trends_service=trends,
        )
        assert again == ("idle", 1, 0, "NO_POOL_MATCH")

        # 禁用规则后直接空闲
        async with factory() as session:
            async with session.begin():
                rule = await session.get(SymbolPoolRule, "rule-1")
                rule.enabled = False
        idle = await evaluate_pool_once(
            runtime,
            session_factory=factory,
            exchange_trends_service=trends,
        )
        assert idle == ("idle", 0, 0, "NO_ENABLED_POOL_RULES")

    async with factory() as session:
        outbox = list(await session.scalars(select(NotificationOutbox)))
        assert len(outbox) == 1 and outbox[0].channel == "IN_APP"
        assert outbox[0].payload["kind"] == "SYMBOL_POOL_TRIGGER"


def test_symbol_pool_task_registration_conditions():
    def names(tasks):
        return [task.func.__name__ for task in tasks]

    with_trends = registered_tasks(
        session_factory=object(),
        exchange_trends_service=object(),
        settings=Settings(
            market_observation_enabled=False,
            exchange_trends_enabled=False,
            trend_digest_enabled=False,
        ),
    )
    assert names(with_trends) == [
        "notification_dispatcher",
        "symbol_pool_monitor",
    ]

    disabled = registered_tasks(
        session_factory=object(),
        exchange_trends_service=object(),
        settings=Settings(
            market_observation_enabled=False,
            exchange_trends_enabled=False,
            trend_digest_enabled=False,
            symbol_pool_enabled=False,
        ),
    )
    assert names(disabled) == ["notification_dispatcher"]

    no_services = registered_tasks(
        session_factory=object(),
        settings=Settings(
            market_observation_enabled=False,
            exchange_trends_enabled=False,
            trend_digest_enabled=False,
        ),
    )
    assert names(no_services) == ["notification_dispatcher"]

    spot_only = registered_tasks(
        session_factory=object(),
        symbol_pool_spot_service=object(),
        settings=Settings(
            market_observation_enabled=False,
            exchange_trends_enabled=False,
            trend_digest_enabled=False,
        ),
    )
    assert names(spot_only) == ["notification_dispatcher", "symbol_pool_monitor"]


async def test_task_statuses_reports_symbol_pool_monitor():
    redis = SimpleNamespace(get=SimpleNamespace())
    settings = Settings(
        market_observation_enabled=False,
        exchange_quote_enabled=False,
        exchange_account_enabled=False,
        exchange_trends_enabled=False,
        symbol_pool_enabled=True,
    )

    async def fake_get(key):
        if key.endswith(f":{TASK_NAME}"):
            return json.dumps(
                {"state": "success", "checked_at": datetime.now(UTC).isoformat()}
            )
        return None

    redis.get = fake_get
    tasks = await task_statuses(redis, settings)
    pool_task = next(task for task in tasks if task.name == TASK_NAME)
    assert pool_task.status == "success"
    assert "标的池规则触发" in pool_task.detail

    settings.symbol_pool_enabled = False
    tasks = await task_statuses(redis, settings)
    pool_task = next(task for task in tasks if task.name == TASK_NAME)
    assert pool_task.status == "disabled"
    assert pool_task.detail == "标的池实时监控已关闭"


# ---------- HTTP 端点 ----------


async def test_symbol_pools_http_crud_preview_and_events(factory):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    trends = _FakeTrendsService([_contract("BTCUSDT")])
    app = FastAPI()
    app.state.settings = SimpleNamespace(api_token=SecretStr("test-token"))
    app.state.session_factory = factory
    app.state.engine = factory.kw["bind"]
    app.state.redis = redis
    app.state.exchange_trends_service = trends
    app.state.exchange_trends_binance_service = None
    app.state.quote_service = None
    app.state.crypto_spot_service = None
    register_exception_handlers(app)
    app.include_router(pool_router)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post(
            "/api/v1/symbol-pools",
            headers=TOKEN,
            json={"name": "核心池", "description": "混合标的"},
        )
        assert created.status_code == 201
        pool_id = created.json()["id"]

        added = await client.post(
            f"/api/v1/symbol-pools/{pool_id}/members",
            headers=TOKEN,
            json={"kind": "EXCHANGE_CONTRACT", "venue": "BITGET", "symbol": "btcusdt"},
        )
        assert added.status_code == 201
        member = added.json()
        assert member["item_key"] == "EXCHANGE_CONTRACT:BITGET:BTCUSDT"
        assert member["display_name"] == "比特币 BTCUSDT"

        duplicate = await client.post(
            f"/api/v1/symbol-pools/{pool_id}/members",
            headers=TOKEN,
            json={"kind": "EXCHANGE_CONTRACT", "venue": "BITGET", "symbol": "BTCUSDT"},
        )
        assert duplicate.status_code == 200
        assert duplicate.json()["id"] == member["id"]

        unknown = await client.post(
            f"/api/v1/symbol-pools/{pool_id}/members",
            headers=TOKEN,
            json={"kind": "EXCHANGE_CONTRACT", "venue": "BITGET", "symbol": "NOPEUSDT"},
        )
        assert unknown.status_code == 422
        assert unknown.json()["code"] == "SYMBOL_POOL_SYMBOL_UNKNOWN"

        bad_security = await client.post(
            f"/api/v1/symbol-pools/{pool_id}/members",
            headers=TOKEN,
            json={"kind": "SECURITY", "symbol": "CN:600519"},
        )
        assert bad_security.status_code == 422
        assert bad_security.json()["code"] == "SYMBOL_POOL_SYMBOL_UNKNOWN"

        listed_members = await client.get(
            f"/api/v1/symbol-pools/{pool_id}/members", headers=TOKEN
        )
        assert listed_members.status_code == 200
        assert listed_members.json()["items"][0]["quote"]["price"] == "100000"

        rule_body = {
            "pool_id": pool_id,
            "name": "1小时异动",
            "enabled": True,
            "match_mode": "ANY",
            "conditions": [{"type": "CHANGE_ABOVE", "window": "1h", "threshold": "1"}],
            "cooldown_seconds": 1800,
            "channel_ids": [],
            "include_in_app": True,
        }
        rule = await client.post("/api/v1/symbol-pools/rules", headers=TOKEN, json=rule_body)
        assert rule.status_code == 201
        rule_id = rule.json()["id"]

        invalid_channel = await client.post(
            "/api/v1/symbol-pools/rules",
            headers=TOKEN,
            json={**rule_body, "name": "坏渠道", "channel_ids": ["missing-channel"]},
        )
        assert invalid_channel.status_code == 422
        assert invalid_channel.json()["code"] == "NOTIFICATION_CHANNEL_NOT_FOUND"

        rules = await client.get(
            "/api/v1/symbol-pools/rules", headers=TOKEN, params={"pool_id": pool_id}
        )
        assert rules.status_code == 200 and len(rules.json()["items"]) == 1

        preview = await client.post(
            f"/api/v1/symbol-pools/rules/{rule_id}/preview", headers=TOKEN
        )
        assert preview.status_code == 200
        body = preview.json()
        assert body["member_count"] == 1 and body["matched_count"] == 1
        assert body["items"][0]["symbol"] == "BTCUSDT"

        updated_rule = await client.put(
            f"/api/v1/symbol-pools/rules/{rule_id}",
            headers=TOKEN,
            json={**rule_body, "name": "1小时异动v2", "enabled": False},
        )
        assert updated_rule.status_code == 200
        assert updated_rule.json()["enabled"] is False

        events = await client.get("/api/v1/symbol-pools/events", headers=TOKEN)
        assert events.status_code == 200
        assert events.json() == {"items": [], "total": 0}

        removed = await client.delete(
            f"/api/v1/symbol-pools/{pool_id}/members/{member['id']}", headers=TOKEN
        )
        assert removed.status_code == 204
        deleted_rule = await client.delete(
            f"/api/v1/symbol-pools/rules/{rule_id}", headers=TOKEN
        )
        assert deleted_rule.status_code == 204
        deleted_pool = await client.delete(
            f"/api/v1/symbol-pools/{pool_id}", headers=TOKEN
        )
        assert deleted_pool.status_code == 204
        assert (await client.get("/api/v1/symbol-pools", headers=TOKEN)).json() == {
            "items": []
        }
    await redis.aclose()
