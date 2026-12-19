"""代码审计 P1 批次回归测试集。"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import fakeredis.aioredis
import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cross_market.modules.alerts.application.evaluation import sample_for
from cross_market.modules.alerts.domain.engine import Rule, Sample, State, evaluate
from cross_market.modules.exchange_quotes.application.service import ExchangeQuoteService
from cross_market.modules.exchange_trends.domain.trends import (
    parse_binance_premium_index,
    update_anchor,
)
from cross_market.modules.market_data.application.ports import ProviderFailure
from cross_market.modules.market_data.application.schemas import QuoteDTO
from cross_market.modules.market_data.application.service import QuoteService
from cross_market.modules.market_data.infrastructure.futu_token import FutuTokenStore
from cross_market.modules.market_data.infrastructure.tdx_quote import TdxQuoteSource
from cross_market.modules.market_data.infrastructure.usmart import UsmartRestSource, UsmartSession
from cross_market.modules.portfolio.application.accounts import create_account
from cross_market.modules.portfolio.application.ledger import create_batch
from cross_market.modules.portfolio.application.opening import create_opening
from cross_market.modules.portfolio.application.opening_schemas import (
    OpeningPosition,
    PortfolioOpeningCreate,
)
from cross_market.modules.portfolio.application.schemas import (
    EntryFields,
    PortfolioAccountCreate,
    PortfolioBatchCreate,
)
from cross_market.modules.portfolio.infrastructure import models as portfolio_models
from cross_market.modules.portfolio.infrastructure import transfer_models as _transfer_models
from cross_market.modules.securities.infrastructure import models as security_models
from cross_market.modules.system.application.channel_settings import (
    AADS,
    KEYS,
    load_runtime_configs,
)
from cross_market.modules.system.application.settings_crypto import (
    decrypt_secret,
    encrypt_secret,
)
from cross_market.modules.system.infrastructure import models as system_models
from cross_market.shared.config import Settings
from cross_market.shared.database import Base
from cross_market.shared.exceptions import AppError


async def test_tdx_cn_5s_delay_is_not_marked_stale():
    """通达信 A 股实测 5 秒延迟（RECENT）不应被 present() 误降为 STALE。"""
    now = datetime(2026, 12, 18, 2, 0, tzinfo=UTC)
    quote = QuoteDTO(
        symbol="CN:600519",
        market="CN",
        currency="CNY",
        provider_symbol="1:600519",
        price="1520.00",
        prev_close="1510.00",
        source="tdx",
        fallback_used=True,
        market_timestamp=now - timedelta(seconds=5),
        timestamp_timezone_basis="SOURCE_DECLARED_DELAY",
        received_at=now,
        quality_status="UNKNOWN",
    )
    svc = QuoteService(None, None, Settings(quote_fallback_source="tdx"))
    presented = svc.present(quote, now)
    assert presented.source_time_status == "RECENT"
    assert presented.quality_status == "UNKNOWN"
    assert TdxQuoteSource([]).declared_delay_seconds("CN") == 5


def test_settings_crypto_fast_path_avoids_mkstemp_when_key_exists(tmp_path):
    """密钥文件已存在时加解密走只读快路径，不得每次调用 mkstemp。"""
    key_file = str(tmp_path / "settings.key")
    aad = b"test-aad"
    token = encrypt_secret(key_file, "secret-value", aad)
    with patch("cross_market.modules.system.application.settings_crypto.tempfile.mkstemp") as m:
        assert decrypt_secret(key_file, token, aad) == "secret-value"
        token2 = encrypt_secret(key_file, "another", aad)
        assert decrypt_secret(key_file, token2, aad) == "another"
        assert m.call_count == 0


async def test_load_runtime_configs_isolates_corrupted_channel(tmp_path):
    """单个外部渠道密文损坏时只跳过该渠道，健康渠道正常返回。"""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, expire_on_commit=False)
    key_file = str(tmp_path / "settings.key")
    async with sf() as session:
        session.add(
            system_models.SystemSetting(
                key=KEYS["FEISHU"],
                value={"webhook_url_ciphertext": "corrupted-not-hex"},
            )
        )
        session.add(
            system_models.SystemSetting(
                key=KEYS["BARK"],
                value={
                    "server_url": "https://api.day.app",
                    "device_key_ciphertext": encrypt_secret(key_file, "good-key", AADS["BARK"]),
                },
            )
        )
        await session.commit()
    async with sf() as session:
        configs = await load_runtime_configs(session, key_file)
    await engine.dispose()
    assert "FEISHU" not in configs
    assert configs["BARK"]["device_key"] == "good-key"


def test_us_regular_session_rejects_stale_source_timestamp_in_alert_sample():
    """美股常规时段报价带 UTC_EXPLICIT 且源端超 180 秒时，告警门禁必须拒绝。"""
    now = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)
    sec = SimpleNamespace(
        symbol="US:AAPL",
        market="US",
        exchange="NASDAQ",
        currency="USD",
        status="ACTIVE",
        asset_class="EQUITY",
    )
    quote = QuoteDTO(
        symbol="US:AAPL",
        market="US",
        currency="USD",
        provider_symbol="AAPL",
        price="338.00",
        prev_close="335.00",
        source="finnhub_rest",
        market_state="REGULAR_SESSION",
        market_timestamp=now - timedelta(seconds=300),
        timestamp_timezone_basis="UTC_EXPLICIT",
        received_at=now - timedelta(seconds=5),
        quality_status="UNKNOWN",
    )
    sample, reason = sample_for(quote, sec, "PRICE_CROSS_UP", now)
    assert sample is None
    assert "180秒" in reason


def test_once_rule_allows_trigger_after_manual_reset_but_blocks_auto_reset():
    """once=True 自动复位仍拦住，但人工重置（last_reset_at > last_triggered_at）后允许再触发。"""
    t0 = datetime(2026, 12, 18, 1, 0, tzinfo=UTC)
    rule = Rule("PRICE_CROSS_UP", Decimal("100"), Decimal("99"), cooldown_seconds=0, once=True)
    # 自动复位进入 ARMED，但 last_reset_at 未晚于 last_triggered_at -> 仍拦截
    auto_armed = State(
        phase="ARMED",
        last_value="98",
        last_sample_key="k0",
        last_received_at=t0,
        last_triggered_at=t0,
        last_reset_at=None,
        trigger_count=1,
    )
    t1 = t0 + timedelta(seconds=10)
    blocked = evaluate(rule, auto_armed, Sample(Decimal("101"), "k1", t1), t1)
    assert blocked.triggered is False
    assert blocked.state.evaluation_status == "ONCE_REACHED"

    # 人工重置（last_reset_at > last_triggered_at）后重新建立基线并穿越 -> 允许再次触发
    manually_reset = State(
        phase="ARMED",
        last_value="98",
        last_sample_key="k1",
        last_received_at=t0 + timedelta(seconds=20),
        last_triggered_at=t0,
        last_reset_at=t0 + timedelta(seconds=15),
        trigger_count=1,
    )
    retriggered = evaluate(
        rule,
        manually_reset,
        Sample(Decimal("101"), "k2", t0 + timedelta(seconds=30)),
        t0 + timedelta(seconds=30),
    )
    assert retriggered.triggered is True
    assert retriggered.state.trigger_count == 2


async def test_opening_fractional_rounding_and_batch_length_idempotency():
    """零现金多笔美股碎股建仓不因逐笔舍入透支；批量入账改变长度须报 409 冲突。"""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)

    async with sf() as session:
        s1 = security_models.Security(
            id=str(uuid4()),
            symbol="US:AAPL",
            name="Apple",
            market="US",
            exchange="NASDAQ",
            security_type="STOCK",
            currency="USD",
            status="ACTIVE",
            asset_class="EQUITY",
        )
        s2 = security_models.Security(
            id=str(uuid4()),
            symbol="US:MSFT",
            name="Microsoft",
            market="US",
            exchange="NASDAQ",
            security_type="STOCK",
            currency="USD",
            status="ACTIVE",
            asset_class="EQUITY",
        )
        session.add_all([s1, s2])
        await session.flush()

        # 1) 两笔未舍入乘积均为 0.100000006（总和 0.200000012→0.20000001，逐笔舍入之和 0.20000002）
        acc1 = await create_account(
            session, PortfolioAccountCreate(name="US Opening", currency="USD")
        )
        opening = await create_opening(
            session,
            acc1.id,
            PortfolioOpeningCreate(
                request_id=str(uuid4()),
                occurred_at=now,
                cash="0",
                positions=[
                    OpeningPosition(security_id=s1.id, quantity="1.00000006", price="0.1"),
                    OpeningPosition(security_id=s2.id, quantity="1.00000006", price="0.1"),
                ],
            ),
        )
        assert opening.positions[0].symbol == "US:AAPL"
        assert opening.deposit.amount == "0.20000002"

        # 2) 批量入账同 request_id 传更长或更短明细必须 409 IDEMPOTENCY_CONFLICT
        acc2 = await create_account(
            session, PortfolioAccountCreate(name="US Batch", currency="USD")
        )
        batch_id = str(uuid4())
        entry_a = EntryFields(kind="DEPOSIT", occurred_at=now, amount="100", note="a")
        entry_b = EntryFields(kind="DEPOSIT", occurred_at=now, amount="200", note="b")
        entry_c = EntryFields(kind="DEPOSIT", occurred_at=now, amount="300", note="c")
        first = await create_batch(
            session,
            acc2.id,
            PortfolioBatchCreate(request_id=batch_id, entries=[entry_a, entry_b]),
        )
        assert first["count"] == 2 and first["replayed"] is False
        with pytest.raises(AppError) as longer_err:
            await create_batch(
                session,
                acc2.id,
                PortfolioBatchCreate(request_id=batch_id, entries=[entry_a, entry_b, entry_c]),
            )
        assert longer_err.value.code == "IDEMPOTENCY_CONFLICT"
        with pytest.raises(AppError) as shorter_err:
            await create_batch(
                session,
                acc2.id,
                PortfolioBatchCreate(request_id=batch_id, entries=[entry_a]),
            )
        assert shorter_err.value.code == "IDEMPOTENCY_CONFLICT"
        _ = (portfolio_models, _transfer_models)  # ensure models loaded
    await engine.dispose()


async def test_exchange_quotes_releases_lease_immediately_after_refresh():
    """币股刷新完成后应立即释放 20 秒租约，紧接着强制刷新不得报 REFRESH_IN_PROGRESS。"""
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "code": "00000",
                "msg": "success",
                "data": [
                    {
                        "symbol": "TSLAUSDT",
                        "lastPr": "350.00",
                        "ts": str(1797000000000 + calls * 1000),
                    }
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        svc = ExchangeQuoteService(client, redis, Settings())
        r1 = await svc.get_quotes(["CX:BITGET:PERP:TSLAUSDT"], refresh=True)
        assert r1.quotes[0].error is None
        r2 = await svc.get_quotes(["CX:BITGET:PERP:TSLAUSDT"], refresh=True)
        assert r2.quotes[0].error is None
        assert calls == 2


def test_binance_premium_index_filters_non_catalog_zero_price_and_anchor_rebootstraps():
    """币安 premiumIndex 按目录过滤 0 价预上线合约；停机超 1 小时后锚点清除 bootstrapped_at。"""
    premium = parse_binance_premium_index(
        [
            {
                "symbol": "BTCUSDT",
                "markPrice": "95000.0",
                "indexPrice": "95010.0",
                "lastFundingRate": "0.0001",
            },
            {"symbol": "PRELAUNCHUSDT", "markPrice": "0.00000000", "indexPrice": "0.00000000"},
        ],
        symbols={"BTCUSDT": "PERPETUAL"},
    )
    assert list(premium) == ["BTCUSDT"]

    t0 = datetime(2026, 12, 18, 10, 30, tzinfo=UTC)
    anchor = {
        "prev_hour_close": "94000",
        "hour_bucket": "2026-12-18T10:00:00+00:00",
        "daily_closes": [],
        "last_price": "95000",
        "last_price_at": t0.isoformat(),
        "bootstrapped_at": t0.isoformat(),
    }
    after_outage = update_anchor(anchor, "96000", t0 + timedelta(hours=3))
    assert after_outage["prev_hour_close"] is None
    assert after_outage["bootstrapped_at"] is None


async def test_futu_token_reloads_on_mtime_change_and_usmart_checks_expiry(tmp_path):
    """富途检测到跨进程写盘自动热加载；uSMART 令牌过期在请求前直接抛 PROVIDER_AUTH_FAILED。"""
    token_file = tmp_path / "futu_token.json"
    token_file.write_text(json.dumps({"access_token": "tok-1"}), encoding="utf-8")
    async with httpx.AsyncClient() as client:
        store = FutuTokenStore(client, path=token_file)
        assert store.current == "tok-1"
        token_file.write_text(json.dumps({"access_token": "tok-2"}), encoding="utf-8")
        stat = token_file.stat()
        os.utime(token_file, (stat.st_atime + 5, stat.st_mtime + 5))
        assert store.current == "tok-2"

        private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        expired_session = UsmartSession(
            token="jwt",
            channel="1234567890",
            env="prod",
            private_key=private_key,
            expires_at=1000.0,
        )
        usmart = UsmartRestSource(client, expired_session, clock=lambda: 2000.0)
        with pytest.raises(ProviderFailure) as exc:
            await usmart.fetch(["HK:00700"])
        assert exc.value.code == "PROVIDER_AUTH_FAILED"
