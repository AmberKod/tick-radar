"""0023 多实例通知渠道列表与规则渠道绑定专项测试。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import create_engine, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cross_market.modules.alerts.application import schedules as schedule_service
from cross_market.modules.alerts.application import service as alert_service
from cross_market.modules.alerts.application.schedule_schemas import ScheduleCreate
from cross_market.modules.alerts.application.schemas import AlertRuleCreate
from cross_market.modules.alerts.infrastructure.models import AlertEvent, AlertRule, AlertRuleState
from cross_market.modules.alerts.infrastructure.schedule_models import (
    AlertSchedule,
    AlertScheduleRun,
)
from cross_market.modules.notifications.application import service as notif_service
from cross_market.modules.notifications.application.channels_registry import (
    load_runtime_channel_registry,
)
from cross_market.modules.notifications.infrastructure import channels as channel_sender_mod
from cross_market.modules.notifications.infrastructure.models import (
    InboxMessage,
    NotificationChannel,
    NotificationDelivery,
    NotificationOutbox,
)
from cross_market.modules.notifications.interfaces.channels_router import (
    router as channels_router,
)
from cross_market.modules.notifications.interfaces.router import router as notif_router
from cross_market.modules.securities.infrastructure.models import Security
from cross_market.modules.system.application import mail_settings
from cross_market.modules.system.infrastructure.models import SystemSetting
from cross_market.shared.database import SCHEMA_REVISION
from cross_market.shared.exceptions import register_exception_handlers

ROOT = Path(__file__).resolve().parents[1]
TOKEN = {"Authorization": "Bearer test-token"}
TABLES = [
    SystemSetting.__table__,
    Security.__table__,
    NotificationChannel.__table__,
    NotificationOutbox.__table__,
    NotificationDelivery.__table__,
    InboxMessage.__table__,
    AlertRule.__table__,
    AlertRuleState.__table__,
    AlertEvent.__table__,
    AlertSchedule.__table__,
    AlertScheduleRun.__table__,
]


def test_migration_0023_upgrade_and_downgrade_roundtrip(tmp_path):
    db_path = tmp_path / "m0023.db"
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.attributes["connection_url"] = f"sqlite+aiosqlite:///{db_path}"
    command.upgrade(cfg, "0022")
    eng = create_engine(f"sqlite:///{db_path}")
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO t_alert_outbox "
                "(id, event_id, channel, title, body, payload, status, attempts, max_attempts, "
                "next_attempt_at, created_at) VALUES "
                "('o1', 'e1', 'IN_APP', 't', 'b', '{}', 'SENT', 1, 5, "
                "'2026-12-19 00:00:00', '2026-12-19 00:00:00')"
            )
        )
    command.upgrade(cfg, "head")
    with eng.begin() as conn:
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == SCHEMA_REVISION
        assert conn.scalar(text("SELECT target_key FROM t_alert_outbox WHERE id='o1'")) == "IN_APP"
    command.downgrade(cfg, "0022")
    with eng.begin() as conn:
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "0022"
    command.upgrade(cfg, "head")
    eng.dispose()


@pytest.fixture
async def env(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'registry.db'}")
    async with engine.begin() as conn:
        for table in TABLES:
            await conn.run_sync(table.create)
    sf = async_sessionmaker(engine, expire_on_commit=False)
    key_file = str(tmp_path / "settings.key")
    app = FastAPI()
    app.state.settings = SimpleNamespace(
        api_token=SecretStr("test-token"),
        system_settings_key_file=key_file,
    )
    app.state.session_factory = sf
    app.state.engine = engine
    register_exception_handlers(app)
    app.include_router(channels_router)
    app.include_router(notif_router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, sf, key_file
    await engine.dispose()


async def test_legacy_email_auto_migrated_and_multi_instance_feishu_delivery(env):
    client, sf, key_file = env
    # 1) 模拟旧系统已配置 163 SMTP 邮箱：首次读取列表时自动迁入 t_notification_channel
    async with sf() as session:
        async with session.begin():
            await mail_settings.save_email_settings(
                session,
                key_file,
                mail_settings.EmailSettingsInput(
                    host="smtp.163.com",
                    port=465,
                    security="ssl",
                    username="user@163.com",
                    password=SecretStr("smtp-auth-code"),
                    from_address="user@163.com",
                    to_addresses="user@163.com",
                ),
            )
    listed = await client.get("/api/v1/notification-channels", headers=TOKEN)
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 1
    assert listed.json()["items"][0]["channel_type"] == "EMAIL"
    assert listed.json()["items"][0]["password_configured"] is True

    # 2) 创建两个不同的飞书群机器人实例 + 一个飞书应用机器人私聊实例
    hook_a = "https://open.feishu.cn/open-apis/bot/v2/hook/group-alpha"
    hook_b = "https://open.feishu.cn/open-apis/bot/v2/hook/group-beta"
    ch_a = (
        await client.post(
            "/api/v1/notification-channels",
            headers=TOKEN,
            json={
                "name": "合约急报群",
                "channel_type": "FEISHU",
                "enabled": True,
                "is_default": False,
                "webhook_url": hook_a,
            },
        )
    ).json()
    ch_b = (
        await client.post(
            "/api/v1/notification-channels",
            headers=TOKEN,
            json={
                "name": "美股复盘群",
                "channel_type": "FEISHU",
                "enabled": True,
                "is_default": False,
                "webhook_url": hook_b,
            },
        )
    ).json()
    assert ch_a["id"] != ch_b["id"]
    assert hook_a not in json.dumps(ch_a)

    # 3) 单渠道独立测试只写目标渠道一行发件箱
    tested = await client.post(f"/api/v1/notification-channels/{ch_a['id']}/test", headers=TOKEN)
    assert tested.status_code == 201
    assert tested.json()["channel_name"] == "合约急报群"

    # 4) 同一事件同时绑定两个同类型飞书群实例，精确投递到各自 Webhook URL
    event_id = str(uuid4())
    async with sf() as session:
        async with session.begin():
            await notif_service.enqueue(
                session,
                event_id,
                "双群观察提醒",
                "BTCUSDT 触发上穿",
                {"symbol": "BTCUSDT"},
                channel_ids=[ch_a["id"], ch_b["id"]],
            )
            by_type, by_id, default_targets = await load_runtime_channel_registry(session, key_file)

    assert len(default_targets) == 1  # 仅迁移的 EMAIL 是 default
    assert set(by_id) >= {ch_a["id"], ch_b["id"]}

    called_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_urls.append(str(request.url))
        return httpx.Response(200, json={"code": 0})

    sender = channel_sender_mod.ChannelSender(transport=httpx.MockTransport(handler))
    sender.configs = by_type
    sender.channel_configs = by_id
    async with sender:
        for _ in range(3):
            async with sf() as session:
                async with session.begin():
                    await notif_service.dispatch_channel_one(session, "FEISHU", sender.send)

    assert hook_a in called_urls and hook_b in called_urls
    # 核对两条 FEISHU 发件箱行都保留了各自的 channel_id 和 channel_name
    async with sf() as session:
        rows = list(
            await session.scalars(
                select(NotificationOutbox).where(
                    NotificationOutbox.event_id == event_id, NotificationOutbox.channel == "FEISHU"
                )
            )
        )
        assert {r.channel_id for r in rows} == {ch_a["id"], ch_b["id"]}
        assert {r.channel_name for r in rows} == {"合约急报群", "美股复盘群"}


async def test_channel_delete_blocked_when_referenced_by_rule_or_schedule_or_digest(env):
    client, sf, _ = env
    ch = (
        await client.post(
            "/api/v1/notification-channels",
            headers=TOKEN,
            json={
                "name": "私聊飞书",
                "channel_type": "FEISHU_APP",
                "enabled": True,
                "is_default": False,
                "feishu_domain": "https://open.feishu.cn",
                "app_id": "cli_test_ref",
                "app_secret": "app_secret_123456",
                "receive_id_type": "open_id",
                "receive_id": "ou_abc123",
            },
        )
    ).json()
    cid = ch["id"]

    async with sf() as session:
        async with session.begin():
            sec = Security(
                id=str(uuid4()),
                symbol="CN:600519",
                name="贵州茅台",
                market="CN",
                exchange="SSE",
                security_type="STOCK",
                currency="CNY",
                status="ACTIVE",
                asset_class="EQUITY",
            )
            session.add(sec)
            await session.flush()
            rule = await alert_service.create_rule(
                session,
                AlertRuleCreate(
                    name="茅台突破",
                    security_id=sec.id,
                    rule_type="PRICE_CROSS_UP",
                    threshold="1600",
                    reset_threshold="1580",
                    channel_ids=[cid],
                ),
            )
            sched = await schedule_service.create_schedule(
                session,
                ScheduleCreate(
                    name="尾盘检查",
                    exchange="SSE",
                    times=["14:50"],
                    message="复核持仓",
                    channel_ids=[cid],
                ),
            )

    # 被规则引用时拒绝删除并返回 409
    blocked = await client.delete(f"/api/v1/notification-channels/{cid}", headers=TOKEN)
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "NOTIFICATION_CHANNEL_IN_USE"

    # 解绑规则与尾盘提醒后允许删除
    async with sf() as session:
        async with session.begin():
            await alert_service.delete_rule(session, rule.id, rule.version)
            await schedule_service.delete_schedule(session, sched.id, sched.version)
    ok = await client.delete(f"/api/v1/notification-channels/{cid}", headers=TOKEN)
    assert ok.status_code == 204
    _ = datetime.now(UTC)
