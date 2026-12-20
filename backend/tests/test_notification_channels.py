"""0014 外部通知渠道专项：所有 HTTP 都走 MockTransport，不访问真实渠道。"""

import asyncio
import base64
import hashlib
import hmac
import json
import sys
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cross_market.apps.worker.alert_tasks import (
    OwnerLost,
    dispatch_channels_once,
    refresh_channel_configs,
)
from cross_market.apps.worker.task_registry import registered_tasks
from cross_market.modules.notifications.application import service
from cross_market.modules.notifications.infrastructure import channels
from cross_market.modules.notifications.infrastructure.models import (
    InboxMessage,
    NotificationDelivery,
    NotificationOutbox,
)
from cross_market.modules.notifications.interfaces.router import router
from cross_market.modules.system.application import channel_settings
from cross_market.modules.system.infrastructure.models import SystemSetting
from cross_market.modules.system.interfaces.settings import router as settings_router
from cross_market.shared.exceptions import AppError, register_exception_handlers

TABLES = [
    NotificationOutbox.__table__,
    NotificationDelivery.__table__,
    InboxMessage.__table__,
    SystemSetting.__table__,
]
TOKEN = {"Authorization": "Bearer test-token"}
PREFIX = "/api/v1/notifications"
FEISHU_URL = "https://open.feishu.cn/open-apis/bot/v2/hook/qa-token"
BARK_URL = "https://bark.example.com"
TG_TOKEN = "123456789:AAaaBBbbCCccDDddEEeeFFffGGggHHhhIIii"
TG_CHAT = "-1001234567890"
SECRET = "qa-sign-secret"


def sender_configs(**overrides):
    """渠道运行时配置；传 None 移除某渠道，模拟未配置。"""
    values = {
        "FEISHU": {"webhook_url": FEISHU_URL, "secret": SECRET},
        "BARK": {"server_url": BARK_URL, "device_key": "qa-device-key"},
        "TELEGRAM": {"bot_token": TG_TOKEN, "chat_id": TG_CHAT, "proxy_url": ""},
    }
    values.update(overrides)
    return {name: value for name, value in values.items() if value is not None}


def transport(handler):
    return httpx.MockTransport(handler)


def code_of(error):
    return error.value.code


@pytest.fixture
async def factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'channels.db'}")
    async with engine.begin() as connection:
        for table in TABLES:
            await connection.run_sync(table.create)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
async def client(factory, tmp_path):
    app = FastAPI()
    app.state.settings = SimpleNamespace(
        api_token=SecretStr("test-token"),
        system_settings_key_file=str(tmp_path / "settings.key"),
    )
    app.state.session_factory = factory
    app.state.engine = factory.kw["bind"]
    register_exception_handlers(app)
    app.include_router(router)
    app.include_router(settings_router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as value:
        yield value


# ---------- 配置校验：凭据不回显，只暴露渠道名 ----------


@pytest.mark.parametrize(
    "url",
    [
        "http://open.feishu.cn/open-apis/bot/v2/hook/x",
        "https://evil.example.com/open-apis/bot/v2/hook/x",
        "https://open.feishu.cn/wrong/path",
        "https://open.feishu.cn:8443/open-apis/bot/v2/hook/x",
        "https://user@open.feishu.cn/open-apis/bot/v2/hook/x",
    ],
)
def test_invalid_feishu_url_is_rejected_without_leaking(url):
    with pytest.raises(AppError) as error:
        channel_settings._validate_feishu_url(url)
    assert error.value.code == "CHANNEL_CONFIG_INVALID"
    assert "qa-sign-secret" not in error.value.message and url not in error.value.message


@pytest.mark.parametrize(
    "url",
    [
        "http://bark.example.com",
        "https://user:pass@bark.example.com",
        "https://bark.example.com/?token=x",
    ],
)
def test_invalid_bark_url_is_rejected_without_leaking(url):
    with pytest.raises(AppError) as error:
        channel_settings._validate_bark_url(url)
    assert error.value.code == "CHANNEL_CONFIG_INVALID"
    assert "qa-device-key" not in error.value.message and url not in error.value.message


@pytest.mark.parametrize(
    ("token", "chat_id", "proxy"),
    [
        (TG_TOKEN, "", ""),
        ("", TG_CHAT, ""),
        ("not-a-token", TG_CHAT, ""),
        (TG_TOKEN, "bad chat id", ""),
        (TG_TOKEN, TG_CHAT, "ftp://proxy.example.com"),
    ],
)
def test_invalid_telegram_configuration_is_rejected_without_leaking(token, chat_id, proxy):
    with pytest.raises(AppError) as error:
        channel_settings._validate_telegram(token, chat_id, proxy)
    assert error.value.code == "CHANNEL_CONFIG_INVALID"
    text = error.value.message
    for secret in (TG_TOKEN, "not-a-token", "bad chat id", "ftp://proxy.example.com"):
        assert secret not in text


def test_valid_larksuite_host_is_accepted():
    url = "https://open.larksuite.com/open-apis/bot/v2/hook/x"
    assert channel_settings._validate_feishu_url(url) == url


async def test_channel_settings_endpoints_encrypt_and_mask_secrets(client, factory, tmp_path):
    saved = await client.put(
        "/api/v1/system/settings/channels/FEISHU",
        json={"webhook_url": FEISHU_URL, "secret": SECRET},
        headers=TOKEN,
    )
    assert saved.status_code == 200
    body = saved.json()
    assert body["configured"] is True and body["webhook_url_configured"] is True
    assert body["secret_configured"] is True
    assert FEISHU_URL not in saved.text and SECRET not in saved.text

    bark = await client.put(
        "/api/v1/system/settings/channels/BARK",
        json={"server_url": BARK_URL + "/", "device_key": "qa-device-key"},
        headers=TOKEN,
    )
    assert bark.status_code == 200 and bark.json()["server_url"] == BARK_URL
    assert "qa-device-key" not in bark.text

    telegram = await client.put(
        "/api/v1/system/settings/channels/TELEGRAM",
        json={
            "bot_token": TG_TOKEN,
            "chat_id": TG_CHAT,
            "proxy_url": "http://127.0.0.1:7897",
        },
        headers=TOKEN,
    )
    assert telegram.status_code == 200 and telegram.json()["proxy_configured"] is True
    assert TG_TOKEN not in telegram.text and "127.0.0.1" not in telegram.text

    listing = await client.get("/api/v1/system/settings/channels", headers=TOKEN)
    assert listing.status_code == 200
    items = {item["channel"]: item for item in listing.json()["items"]}
    assert set(items) == {"FEISHU", "FEISHU_APP", "BARK", "TELEGRAM"}
    assert all(items[name]["configured"] for name in ("FEISHU", "BARK", "TELEGRAM"))
    assert items["FEISHU_APP"]["configured"] is False

    # 凭据以密文落库，密钥留空时沿用已保存值。
    async with factory() as session:
        rows = {
            row.key: row.value
            for row in await session.scalars(select(SystemSetting))
        }
    assert FEISHU_URL not in json.dumps(rows) and SECRET not in json.dumps(rows)
    assert TG_TOKEN not in json.dumps(rows) and "qa-device-key" not in json.dumps(rows)
    updated = await client.put(
        "/api/v1/system/settings/channels/FEISHU",
        json={"webhook_url": "", "secret": "", "clear_secret": True},
        headers=TOKEN,
    )
    assert updated.status_code == 200
    assert updated.json()["webhook_url_configured"] is True
    assert updated.json()["secret_configured"] is False

    removed = await client.delete("/api/v1/system/settings/channels/BARK", headers=TOKEN)
    assert removed.status_code == 204
    one = await client.get("/api/v1/system/settings/channels/BARK", headers=TOKEN)
    assert one.status_code == 200 and one.json()["configured"] is False
    assert (await client.put(
        "/api/v1/system/settings/channels/FEISHU",
        json={"webhook_url": "https://evil.example.com/open-apis/bot/v2/hook/x"},
        headers=TOKEN,
    )).status_code == 422
    assert (
        await client.get("/api/v1/system/settings/channels/UNKNOWN", headers=TOKEN)
    ).status_code == 422
    assert (await client.get("/api/v1/system/settings/channels")).status_code == 401


# ---------- 渠道适配器 ----------


def test_render_includes_known_fields_and_truncates():
    text = channels.render("标题", "正文", {"symbol": "CN:600519", "value": "10.5"})
    assert "标题\n正文\n证券：CN:600519\n观察值：10.5" == text
    assert channels.render("t", "b", {"symbol": 1, "value": None}) == "t\nb"
    assert len(channels.render("t", "b" * 5000, {})) == 3500


def test_feishu_sign_matches_algorithm_and_is_deterministic():
    timestamp = 1_700_000_000
    expected = base64.b64encode(
        hmac.new(f"{timestamp}\n{SECRET}".encode(), digestmod=hashlib.sha256).digest()
    ).decode()
    assert channels.feishu_sign(SECRET, timestamp) == expected
    assert channels.feishu_sign(SECRET, timestamp) == channels.feishu_sign(SECRET, timestamp)
    assert channels.feishu_sign(SECRET, timestamp + 1) != expected


def test_code_only_exposes_integer_codes():
    assert channels._code(400) == "400"
    assert channels._code(True) == "UNKNOWN"
    assert channels._code("secret") == "UNKNOWN"


async def test_feishu_success_with_signature_and_no_secret():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"code": 0})

    sender = channels.ChannelSender(transport=transport(handler))
    sender.configs = sender_configs(BARK=None, TELEGRAM=None)
    async with sender:
        await sender.send("FEISHU", "标题", "正文", {"symbol": "CN:600519"})
    assert len(seen) == 1
    assert seen[0]["msg_type"] == "text" and "证券：CN:600519" in seen[0]["content"]["text"]
    assert seen[0]["sign"] == channels.feishu_sign(SECRET, int(seen[0]["timestamp"]))

    unsigned = []

    def unsigned_handler(request):
        unsigned.append(json.loads(request.content))
        return httpx.Response(200, json={"StatusCode": 0})

    sender = channels.ChannelSender(transport=transport(unsigned_handler))
    sender.configs = sender_configs(
        FEISHU={"webhook_url": FEISHU_URL, "secret": ""}, BARK=None, TELEGRAM=None
    )
    async with sender:
        await sender.send("FEISHU", "t", "b", {})
    assert "sign" not in unsigned[0]


async def test_bark_keeps_device_key_in_body_not_url():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"code": 200})

    sender = channels.ChannelSender(transport=transport(handler))
    sender.configs = sender_configs(FEISHU=None, TELEGRAM=None)
    async with sender:
        await sender.send("BARK", "标题", "正文", {})
    request = seen[0]
    body = json.loads(request.content)
    assert body["device_key"] == "qa-device-key" and body["group"] == "TickRadar"
    assert "qa-device-key" not in str(request.url)
    assert str(request.url) == BARK_URL + "/push"


async def test_telegram_success_and_token_absent_from_error():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    sender = channels.ChannelSender(transport=transport(handler))
    sender.configs = sender_configs(FEISHU=None, BARK=None)
    async with sender:
        await sender.send("TELEGRAM", "标题", "正文", {})
    assert f"/bot{TG_TOKEN}/sendMessage" in str(seen[0].url)
    assert json.loads(seen[0].content)["chat_id"] == TG_CHAT


@pytest.mark.parametrize(
    ("channel_name", "overrides", "response", "expected"),
    [
        ("FEISHU", {}, httpx.Response(200, json={"code": 1}), "FEISHU_HTTP_200_CODE_1"),
        ("FEISHU", {}, httpx.Response(500, json={"code": 0}), "FEISHU_HTTP_500_CODE_0"),
        ("BARK", {}, httpx.Response(200, json={"code": 500}), "BARK_HTTP_200_CODE_500"),
        (
            "TELEGRAM",
            {},
            httpx.Response(400, json={"ok": False, "error_code": 403}),
            "TELEGRAM_HTTP_400_CODE_403",
        ),
    ],
)
async def test_channel_business_failures_use_fixed_codes(
    channel_name, overrides, response, expected
):
    def handler(request):
        return response

    sender = channels.ChannelSender(transport=transport(handler))
    sender.configs = sender_configs()
    async with sender:
        with pytest.raises(channels.ChannelError) as error:
            await sender.send(channel_name, "t", "b", {})
    assert code_of(error) == expected
    assert FEISHU_URL not in code_of(error) and TG_TOKEN not in code_of(error)


@pytest.mark.parametrize(
    ("make", "expected"),
    [
        (lambda: httpx.Response(200, content=b"not json"), "BAD_RESPONSE"),
        (lambda: httpx.Response(200, content=b"x" * 70_000), "RESPONSE_TOO_LARGE"),
    ],
)
async def test_bad_or_oversized_response_has_no_raw_content(make, expected):
    def handler(request):
        return make()

    sender = channels.ChannelSender(transport=transport(handler))
    sender.configs = sender_configs()
    async with sender:
        with pytest.raises(channels.ChannelError) as error:
            await sender.send("FEISHU", "t", "b", {})
    assert expected in code_of(error)
    assert "x" * 100 not in code_of(error)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (httpx.ReadTimeout("timed out"), "CHANNEL_TIMEOUT"),
        (httpx.ConnectError("dns failed"), "CHANNEL_NETWORK"),
    ],
)
async def test_network_errors_are_redacted(error, expected):
    def handler(request):
        raise error

    sender = channels.ChannelSender(transport=transport(handler))
    sender.configs = sender_configs()
    async with sender:
        with pytest.raises(channels.ChannelError) as caught:
            await sender.send("FEISHU", "t", "b", {})
    assert code_of(caught) == expected
    assert "dns failed" not in code_of(caught) and "timed out" not in code_of(caught)


async def test_slow_channel_is_cut_off_by_total_deadline(monkeypatch):
    # 总时限独立于 httpx 的单次读写超时：慢渠道必须记为失败，而不是拖到 Worker 整轮被取消。
    monkeypatch.setattr(channels, "SEND_DEADLINE_SECONDS", 0.05)

    async def handler(request):
        await asyncio.sleep(1)
        return httpx.Response(200, json={"code": 0})

    sender = channels.ChannelSender(transport=transport(handler))
    sender.configs = sender_configs()
    async with sender:
        with pytest.raises(channels.ChannelError) as error:
            await sender.send("FEISHU", "t", "b", {})
    assert code_of(error) == "CHANNEL_TIMEOUT"


async def test_unconfigured_channel_is_rejected_and_proxy_only_affects_telegram():
    sender = channels.ChannelSender(transport=transport(lambda r: None))
    sender.configs = sender_configs(
        FEISHU=None,
        BARK=None,
        TELEGRAM={
            "bot_token": TG_TOKEN,
            "chat_id": TG_CHAT,
            "proxy_url": "http://127.0.0.1:7897",
        },
    )
    async with sender:
        with pytest.raises(channels.ChannelError) as error:
            await sender.send("FEISHU", "t", "b", {})
        assert code_of(error) == "FEISHU_NOT_CONFIGURED"
        # 注入 transport 时所有渠道共用直连客户端；代理只影响 Telegram 的独立客户端。
        assert sender._direct is not None


# ---------- 服务层：派生、投递、重试、过期 ----------


async def add(factory, payload=None):
    async with factory() as session, session.begin():
        return await service.enqueue(
            session, uuid4(), "测试", "正文", payload or {"kind": "DELIVERY_TEST"}
        )


async def create_channel_row(factory, channel_name, *, payload=None, event_id=None, due=None):
    """独立事务写入一条外部渠道待发行，避免与派生逻辑共用事务。"""
    event_id = event_id or str(uuid4())
    async with factory() as session, session.begin():
        session.add(
            NotificationOutbox(
                event_id=event_id,
                channel=channel_name,
                title="测试",
                body="正文",
                payload=payload or {"kind": "DELIVERY_TEST"},
                next_attempt_at=due or datetime.now(UTC) - timedelta(seconds=1),
            )
        )
    return event_id


async def channels_of(factory, event_id):
    async with factory() as session:
        return sorted(
            await session.scalars(
                select(NotificationOutbox.channel).where(NotificationOutbox.event_id == event_id)
            )
        )


async def test_fan_out_only_on_first_dispatch_and_never_backfills(factory):
    oid = await add(factory)
    async with factory() as session:
        event_id = (await service.get_outbox(session, oid)).event_id
    # 生产唯一入口：首次站内投递派生两个渠道。
    async with factory() as session, session.begin():
        assert (await service.dispatch_pending(session, channels=("FEISHU", "BARK")))["sent"] == 1
    assert await channels_of(factory, event_id) == ["BARK", "FEISHU", "IN_APP"]
    # 站内行已 SENT、attempts=1：配置新增 TELEGRAM 或人工重试都不会追溯补发。
    async with factory() as session, session.begin():
        assert (await service.dispatch_pending(session, channels=("FEISHU", "BARK", "TELEGRAM")))[
            "sent"
        ] == 0
    assert await channels_of(factory, event_id) == ["BARK", "FEISHU", "IN_APP"]
    async with factory() as session:
        in_app = await service.get_outbox(session, oid)
        assert in_app.status == "SENT" and in_app.attempts == 1
    # 直接调用内部函数时，已存在的渠道仍不重复；这是纯函数契约，不代表生产会补发。
    async with factory() as session, session.begin():
        await service._fan_out(session, in_app, ("FEISHU", "BARK"))
    assert await channels_of(factory, event_id) == ["BARK", "FEISHU", "IN_APP"]
    async with factory() as session, session.begin():
        with pytest.raises(ValueError):
            await service._fan_out(session, in_app, ("UNKNOWN",))


async def test_dispatch_channel_one_sent_failed_and_none(factory):
    await create_channel_row(factory, "FEISHU")
    sent = AsyncMock()
    async with factory() as session, session.begin():
        assert await service.dispatch_channel_one(session, "FEISHU", sent) == "sent"
    sent.assert_awaited_once()
    args = sent.await_args.args
    assert args[0] == "FEISHU" and args[1] == "测试" and args[2] == "正文"

    async def fail(channel, title, body, payload):
        raise channels.ChannelError("FEISHU_HTTP_500_CODE_1")

    await create_channel_row(factory, "FEISHU")
    async with factory() as session, session.begin():
        assert await service.dispatch_channel_one(session, "FEISHU", fail) == "failed"
        failed = await session.scalar(
            select(NotificationOutbox).where(
                NotificationOutbox.channel == "FEISHU", NotificationOutbox.status == "RETRY"
            )
        )
        assert failed.status == "RETRY" and failed.last_error == "FEISHU_HTTP_500_CODE_1"
        assert failed.next_attempt_at > datetime.now(UTC)
    # 没有到期的 TELEGRAM 记录时不发送、不写投递记录。
    async with factory() as session, session.begin():
        assert await service.dispatch_channel_one(session, "TELEGRAM", sent) is None
    assert sent.await_count == 1


async def test_external_row_expires_without_sending(factory):
    now = datetime.now(UTC)
    payload = {
        "kind": "SCHEDULE_REMINDER",
        "scheduled_at": (now - timedelta(minutes=10)).isoformat(),
        "expires_at": (now - timedelta(minutes=5)).isoformat(),
    }
    await create_channel_row(factory, "FEISHU", payload=payload, due=now - timedelta(seconds=1))
    send = AsyncMock()
    async with factory() as session, session.begin():
        assert await service.dispatch_channel_one(session, "FEISHU", send, now=now) == "expired"
    send.assert_not_awaited()
    async with factory() as session:
        row = (
            await session.scalars(
                select(NotificationOutbox).where(NotificationOutbox.channel == "FEISHU")
            )
        ).one()
        assert row.status == "EXPIRED" and row.last_error == "SCHEDULE_EXPIRED"
        assert await session.scalar(select(func.count()).select_from(NotificationDelivery)) == 1


async def test_external_five_failures_reach_dead_and_retry_extends_cap(factory):
    oid = await add(factory)
    async with factory() as session:
        event_id = (await service.get_outbox(session, oid)).event_id
    now = datetime.now(UTC) + timedelta(seconds=1)

    async def fail(channel, title, body, payload):
        raise channels.ChannelError("BARK_HTTP_500_CODE_500")

    async with factory() as session, session.begin():
        session.add(
            NotificationOutbox(
                event_id=event_id,
                channel="BARK",
                title="测试",
                body="正文",
                payload={"kind": "DELIVERY_TEST"},
            )
        )
        await session.flush()
    for attempt in range(1, 6):
        async with factory() as session, session.begin():
            assert await service.dispatch_channel_one(session, "BARK", fail, now=now) == "failed"
            row = await session.scalar(
                select(NotificationOutbox).where(NotificationOutbox.channel == "BARK")
            )
            assert row.attempts == attempt and row.last_error == "BARK_HTTP_500_CODE_500"
            now = row.next_attempt_at
    async with factory() as session, session.begin():
        row = await session.scalar(
            select(NotificationOutbox).where(NotificationOutbox.channel == "BARK")
        )
        assert row.status == "DEAD"
        recovered = await service.retry_outbox(session, row.id)
        assert recovered.status == "PENDING" and recovered.max_attempts == 10


async def test_outbox_channel_filter_and_reject_unknown_channel(factory):
    await add(factory)
    async with factory() as session, session.begin():
        await service.dispatch_pending(session, channels=("FEISHU",))
    async with factory() as session:
        page = await service.list_outbox(session, 1, 20, channel="FEISHU")
        assert page["total"] == 1 and page["items"][0].channel == "FEISHU"
        assert (await service.list_outbox(session, 1, 20, channel="BARK"))["total"] == 0
        assert (await service.list_outbox(session, 1, 20, status="SENT"))["total"] == 1
    with pytest.raises(ValueError):
        await service.dispatch_channel_one(None, "UNKNOWN", AsyncMock())


# ---------- 接口 ----------


async def test_http_channels_hides_credentials_and_filters_outbox(client):
    saved = await client.put(
        "/api/v1/system/settings/channels/FEISHU",
        json={"webhook_url": FEISHU_URL, "secret": SECRET},
        headers=TOKEN,
    )
    assert saved.status_code == 200
    channels_page = await client.get(PREFIX + "/channels", headers=TOKEN)
    assert channels_page.status_code == 200
    items = {row["channel"]: row["configured"] for row in channels_page.json()["items"]}
    assert items == {
        "IN_APP": True,
        "FEISHU": True,
        "FEISHU_APP": False,
        "BARK": False,
        "TELEGRAM": False,
        "EMAIL": False,
    }
    assert FEISHU_URL not in channels_page.text and TG_TOKEN not in channels_page.text

    request = {"request_id": str(uuid4())}
    created = await client.post(PREFIX + "/test", json=request, headers=TOKEN)
    assert created.status_code == 201 and created.json()["channel"] == "IN_APP"
    assert (await client.get(PREFIX + "/outbox?channel=FEISHU", headers=TOKEN)).json()["total"] == 0
    assert (await client.get(PREFIX + "/outbox?channel=UNKNOWN", headers=TOKEN)).status_code == 422
    assert (await client.get(PREFIX + "/channels")).status_code == 401


# ---------- Worker 注册与并发 ----------


def test_channel_task_registered_whenever_sender_available():
    factory = object()
    settings = SimpleNamespace()
    # 渠道均由系统设置页随时启停，Worker 需要常驻渠道投递任务轮询配置。
    tasks = registered_tasks(
        session_factory=factory, settings=settings, channel_sender=object()
    )
    assert len(tasks) == 2
    assert tasks[-1].func.__name__ == "notification_channel_dispatcher"
    assert len(registered_tasks(session_factory=factory, settings=settings)) == 1


async def test_refresh_channel_configs_loads_saved_channels(factory, tmp_path):
    key_file = str(tmp_path / "settings.key")
    async with factory() as session, session.begin():
        await channel_settings.save_channel_settings(
            session,
            key_file,
            "FEISHU",
            channel_settings.ChannelSettingsInput(
                webhook_url=FEISHU_URL, secret=SECRET
            ),
        )
        await channel_settings.save_channel_settings(
            session,
            key_file,
            "TELEGRAM",
            channel_settings.ChannelSettingsInput(
                bot_token=TG_TOKEN, chat_id=TG_CHAT
            ),
        )
    sender = SimpleNamespace(configs={})
    runtime = SimpleNamespace(
        settings=SimpleNamespace(system_settings_key_file=key_file)
    )
    await refresh_channel_configs(runtime, session_factory=factory, sender=sender)
    assert set(sender.configs) == {"FEISHU", "TELEGRAM"}
    assert sender.configs["FEISHU"] == {"webhook_url": FEISHU_URL, "secret": SECRET}
    assert sender.configs["TELEGRAM"]["bot_token"] == TG_TOKEN
    assert runtime.notification_channels == ("FEISHU", "TELEGRAM")


async def test_dispatch_channels_once_aggregates_and_propagates_owner_loss(monkeypatch):
    from cross_market.apps.worker import alert_tasks

    calls = []

    async def fake_dispatch(session, channel, send):
        calls.append(channel)
        return "sent" if channel == "FEISHU" else "failed"

    monkeypatch.setitem(
        sys.modules,
        "cross_market.modules.notifications.application.service",
        SimpleNamespace(dispatch_channel_one=fake_dispatch),
    )
    runtime = SimpleNamespace(
        redis=SimpleNamespace(get=AsyncMock(return_value="owner")),
        settings=SimpleNamespace(worker_lock_key="lock", notification_channels=("FEISHU", "BARK")),
        owner="owner",
        stop_event=SimpleNamespace(is_set=lambda: False),
    )

    def session_factory():
        return _NullTransaction()

    sender = SimpleNamespace(send=AsyncMock())
    outcome = await dispatch_channels_once(
        runtime, session_factory=session_factory, sender=sender, channels=("FEISHU", "BARK")
    )
    assert sorted(calls) == ["BARK", "FEISHU"]
    assert outcome[:3] == ("partial", 1, 1)

    async def lost(session, channel, send):
        raise OwnerLost("失锁")

    monkeypatch.setitem(
        sys.modules,
        "cross_market.modules.notifications.application.service",
        SimpleNamespace(dispatch_channel_one=lost),
    )
    with pytest.raises(OwnerLost):
        await dispatch_channels_once(
            runtime, session_factory=session_factory, sender=sender, channels=("FEISHU",)
        )
    assert asyncio.iscoroutinefunction(fake_dispatch)
    assert alert_tasks.OwnerLost is OwnerLost


class _NullTransaction:
    """模拟 session_factory() / session.begin() 两级异步上下文。"""

    def __init__(self):
        self.committed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.committed = True
        return None

    def begin(self):
        return self


async def test_feishu_app_settings_crud_and_secret_protection(client, factory):
    app_id = "cli_a1b2c3d4e5f6"
    app_secret = "feishu-app-super-secret-value"
    saved = await client.put(
        "/api/v1/system/settings/channels/FEISHU_APP",
        json={
            "feishu_domain": "https://open.feishu.cn",
            "app_id": app_id,
            "app_secret": app_secret,
            "receive_id_type": "open_id",
            "receive_id": "ou_1234567890abcdef",
        },
        headers=TOKEN,
    )
    assert saved.status_code == 200
    body = saved.json()
    assert body["configured"] is True
    assert body["app_id"] == app_id
    assert body["app_secret_configured"] is True
    assert body["receive_id_type"] == "open_id"
    assert body["receive_id"] == "ou_1234567890abcdef"
    assert app_secret not in saved.text

    updated = await client.put(
        "/api/v1/system/settings/channels/FEISHU_APP",
        json={
            "feishu_domain": "https://open.larksuite.com",
            "app_id": app_id,
            "app_secret": "",
            "receive_id_type": "chat_id",
            "receive_id": "oc_abcdef123456",
        },
        headers=TOKEN,
    )
    assert updated.status_code == 200
    assert updated.json()["receive_id_type"] == "chat_id"
    assert updated.json()["feishu_domain"] == "https://open.larksuite.com"

    async with factory() as session:
        rows = {
            row.key: row.value
            for row in await session.scalars(select(SystemSetting))
        }
        assert app_secret not in json.dumps(rows)
        runtime_configs = await channel_settings.load_runtime_configs(
            session, client._transport.app.state.settings.system_settings_key_file
        )
    assert runtime_configs["FEISHU_APP"]["app_secret"] == app_secret
    assert runtime_configs["FEISHU_APP"]["receive_id"] == "oc_abcdef123456"

    bad = await client.put(
        "/api/v1/system/settings/channels/FEISHU_APP",
        json={
            "feishu_domain": "https://evil.example.com",
            "app_id": app_id,
            "app_secret": app_secret,
            "receive_id_type": "open_id",
            "receive_id": "ou_123",
        },
        headers=TOKEN,
    )
    assert bad.status_code == 422


async def test_feishu_app_sender_caches_token_refreshes_on_99991663_and_sends_card():
    auth_calls = 0
    msg_calls: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal auth_calls
        url = str(request.url)
        if url.endswith("/open-apis/auth/v3/tenant_access_token/internal"):
            auth_calls += 1
            return httpx.Response(
                200,
                json={"code": 0, "tenant_access_token": f"t-token-{auth_calls}", "expire": 7200},
            )
        if "/open-apis/im/v1/messages" in url:
            payload = json.loads(request.content)
            auth_header = request.headers.get("Authorization", "")
            msg_calls.append((url, auth_header, payload))
            if len(msg_calls) == 2:
                return httpx.Response(200, json={"code": 99991663, "msg": "token invalid"})
            return httpx.Response(200, json={"code": 0, "data": {"message_id": "om_1"}})
        raise AssertionError(f"未预期请求: {url}")

    sender = channels.ChannelSender(transport=transport(handler), clock=lambda: 1_700_000_000.0)
    sender.configs = {
        "FEISHU_APP": {
            "domain": "https://open.feishu.cn",
            "app_id": "cli_test123",
            "app_secret": "sec_test123456",
            "receive_id_type": "open_id",
            "receive_id": "ou_user_1",
        }
    }
    card = {
        "header": {"title": {"tag": "plain_text", "content": "趋势卡片"}, "template": "red"},
        "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": "**BTCUSDT** +2%"}}],
    }
    async with sender:
        await sender.send("FEISHU_APP", "预警标题", "预警正文", {"symbol": "CN:600519"})
        await sender.send("FEISHU_APP", "卡片标题", "简报", {"feishu_card": card})

    assert auth_calls == 2
    assert len(msg_calls) == 3
    assert "receive_id_type=open_id" in msg_calls[0][0]
    assert msg_calls[0][1] == "Bearer t-token-1"
    assert msg_calls[0][2]["msg_type"] == "text"
    assert "CN:600519" in json.loads(msg_calls[0][2]["content"])["text"]
    assert msg_calls[2][1] == "Bearer t-token-2"
    assert msg_calls[2][2]["msg_type"] == "interactive"
    assert json.loads(msg_calls[2][2]["content"]) == card


async def test_feishu_app_resolves_kline_placeholder_images_and_degrades_failures():
    uploads = 0
    msg_contents: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal uploads
        url = str(request.url)
        if url.endswith("/open-apis/auth/v3/tenant_access_token/internal"):
            return httpx.Response(
                200, json={"code": 0, "tenant_access_token": "t-token", "expire": 7200}
            )
        if url.endswith("/open-apis/im/v1/images"):
            uploads += 1
            assert request.headers.get("Authorization") == "Bearer t-token"
            assert b"image/png" in request.content
            assert b"\x89PNG\r\n\x1a\n" in request.content
            return httpx.Response(200, json={"code": 0, "data": {"image_key": f"img_v3_{uploads}"}})
        if "/open-apis/im/v1/messages" in url:
            msg_contents.append(json.loads(json.loads(request.content)["content"]))
            return httpx.Response(200, json={"code": 0, "data": {"message_id": "om_1"}})
        raise AssertionError(f"未预期请求: {url}")

    bars = [
        {"t": "12-19 08:00", "o": 100.0, "h": 102.0, "l": 98.0, "c": 101.0, "v": 10.0},
        {"t": "12-19 09:00", "o": 101.0, "h": 103.0, "l": 99.0, "c": 102.0, "v": 12.0},
    ]
    payload = {
        "feishu_card": {
            "schema": "2.0",
            "body": {
                "elements": [
                    {
                        "tag": "column_set",
                        "columns": [
                            {
                                "tag": "column",
                                "elements": [
                                    {
                                        "tag": "img",
                                        "img_key": "__kline__:BITGET:BTCUSDT",
                                        "alt": {"tag": "plain_text", "content": "BTCUSDT"},
                                    }
                                ],
                            },
                            {
                                "tag": "column",
                                "elements": [
                                    {
                                        "tag": "img",
                                        "img_key": "__kline__:BITGET:ETHUSDT",
                                        "alt": {"tag": "plain_text", "content": "ETHUSDT"},
                                    }
                                ],
                            },
                        ],
                    }
                ]
            },
        },
        "feishu_kline_charts": [
            {"key": "BITGET:BTCUSDT", "symbol": "BTCUSDT", "interval": "1H", "bars": bars},
            {"key": "BITGET:ETHUSDT", "symbol": "ETHUSDT", "interval": "1H", "bars": []},
        ],
    }
    sender = channels.ChannelSender(transport=transport(handler), clock=lambda: 1_700_000_000.0)
    sender.configs = {
        "FEISHU_APP": {
            "domain": "https://open.feishu.cn",
            "app_id": "cli_test123",
            "app_secret": "sec_test123456",
            "receive_id_type": "open_id",
            "receive_id": "ou_user_1",
        }
    }
    async with sender:
        await sender.send("FEISHU_APP", "趋势卡片", "简报", payload)

    assert uploads == 1
    assert len(msg_contents) == 1
    columns = msg_contents[0]["body"]["elements"][0]["columns"]
    first_img = columns[0]["elements"][0]
    assert first_img["tag"] == "img"
    assert first_img["img_key"] == "img_v3_1"
    second = columns[1]["elements"][0]
    assert second == {"tag": "markdown", "content": "*K线图暂不可用*"}


async def test_feishu_webhook_strips_kline_placeholder_images():
    posted: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        posted.append(json.loads(request.content))
        return httpx.Response(200, json={"code": 0, "StatusCode": 0})

    sender = channels.ChannelSender(transport=transport(handler), clock=lambda: 1_700_000_000.0)
    sender.configs = {
        "FEISHU": {"webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/test"}
    }
    payload = {
        "feishu_card": {
            "schema": "2.0",
            "body": {
                "elements": [
                    {
                        "tag": "img",
                        "img_key": "__kline__:BITGET:BTCUSDT",
                        "alt": {"tag": "plain_text", "content": "BTCUSDT"},
                    }
                ]
            },
        },
        "feishu_kline_charts": [
            {"key": "BITGET:BTCUSDT", "symbol": "BTCUSDT", "interval": "1H", "bars": []}
        ],
    }
    async with sender:
        await sender.send("FEISHU", "趋势卡片", "简报", payload)

    assert len(posted) == 1
    elem = posted[0]["card"]["body"]["elements"][0]
    assert elem == {"tag": "markdown", "content": "*K线图仅支持飞书应用机器人渠道*"}
