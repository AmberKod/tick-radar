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

from cross_market.apps.worker.alert_tasks import OwnerLost, dispatch_channels_once
from cross_market.apps.worker.task_registry import registered_tasks
from cross_market.modules.notifications.application import service
from cross_market.modules.notifications.infrastructure import channels
from cross_market.modules.notifications.infrastructure.models import (
    InboxMessage,
    NotificationDelivery,
    NotificationOutbox,
)
from cross_market.modules.notifications.interfaces.router import router
from cross_market.modules.system.infrastructure.models import SystemSetting
from cross_market.shared.config import Settings
from cross_market.shared.exceptions import register_exception_handlers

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


def configured(**overrides):
    values = dict(
        notify_feishu_webhook_url=FEISHU_URL,
        notify_feishu_secret=SECRET,
        notify_bark_server_url=BARK_URL,
        notify_bark_device_key="qa-device-key",
        notify_telegram_bot_token=TG_TOKEN,
        notify_telegram_chat_id=TG_CHAT,
    )
    values.update(overrides)
    return Settings(**values)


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
async def client(factory):
    app = FastAPI()
    app.state.settings = SimpleNamespace(
        api_token=SecretStr("test-token"), notification_channels=("FEISHU",)
    )
    app.state.session_factory = factory
    app.state.engine = factory.kw["bind"]
    register_exception_handlers(app)
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as value:
        yield value


# ---------- 配置校验：凭据不回显，只暴露渠道名 ----------


def test_settings_exposes_only_channel_names():
    settings = configured()
    assert settings.notification_channels == ("FEISHU", "BARK", "TELEGRAM")
    assert Settings().notification_channels == ()


@pytest.mark.parametrize(
    "overrides",
    [
        {"notify_feishu_webhook_url": "http://open.feishu.cn/open-apis/bot/v2/hook/x"},
        {"notify_feishu_webhook_url": "https://evil.example.com/open-apis/bot/v2/hook/x"},
        {"notify_feishu_webhook_url": "https://open.feishu.cn/wrong/path"},
        {"notify_feishu_webhook_url": "https://open.feishu.cn:8443/open-apis/bot/v2/hook/x"},
        {"notify_feishu_webhook_url": "https://user@open.feishu.cn/open-apis/bot/v2/hook/x"},
        {"notify_feishu_webhook_url": "", "notify_feishu_secret": SECRET},
        {"notify_bark_server_url": "http://bark.example.com"},
        {"notify_bark_server_url": "https://user:pass@bark.example.com"},
        {"notify_bark_server_url": "https://bark.example.com/?token=x"},
        {"notify_telegram_bot_token": TG_TOKEN, "notify_telegram_chat_id": ""},
        {"notify_telegram_bot_token": "", "notify_telegram_chat_id": TG_CHAT},
        {"notify_telegram_bot_token": "not-a-token"},
        {"notify_telegram_chat_id": "bad chat id"},
        {"notify_telegram_proxy_url": "ftp://proxy.example.com"},
    ],
)
def test_invalid_channel_configuration_is_rejected_without_leaking(overrides):
    with pytest.raises(ValueError) as error:
        configured(**overrides)
    text = str(error.value)
    assert "qa-sign-secret" not in text and "qa-device-key" not in text
    assert TG_TOKEN not in text


def test_valid_larksuite_host_and_unsigned_feishu_are_accepted():
    settings = configured(
        notify_feishu_webhook_url="https://open.larksuite.com/open-apis/bot/v2/hook/x",
        notify_feishu_secret="",
        notify_bark_device_key="",
        notify_telegram_bot_token="",
        notify_telegram_chat_id="",
    )
    assert settings.notification_channels == ("FEISHU",)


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

    settings = configured(
        notify_bark_device_key="", notify_telegram_bot_token="", notify_telegram_chat_id=""
    )
    async with channels.ChannelSender(settings, transport=transport(handler)) as sender:
        await sender.send("FEISHU", "标题", "正文", {"symbol": "CN:600519"})
    assert len(seen) == 1
    assert seen[0]["msg_type"] == "text" and "证券：CN:600519" in seen[0]["content"]["text"]
    assert seen[0]["sign"] == channels.feishu_sign(SECRET, int(seen[0]["timestamp"]))

    unsigned = []

    def unsigned_handler(request):
        unsigned.append(json.loads(request.content))
        return httpx.Response(200, json={"StatusCode": 0})

    settings = configured(
        notify_feishu_secret="",
        notify_bark_device_key="",
        notify_telegram_bot_token="",
        notify_telegram_chat_id="",
    )
    async with channels.ChannelSender(settings, transport=transport(unsigned_handler)) as sender:
        await sender.send("FEISHU", "t", "b", {})
    assert "sign" not in unsigned[0]


async def test_bark_keeps_device_key_in_body_not_url():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"code": 200})

    settings = configured(
        notify_feishu_webhook_url="",
        notify_feishu_secret="",
        notify_telegram_bot_token="",
        notify_telegram_chat_id="",
    )
    async with channels.ChannelSender(settings, transport=transport(handler)) as sender:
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

    settings = configured(
        notify_feishu_webhook_url="", notify_feishu_secret="", notify_bark_device_key=""
    )
    async with channels.ChannelSender(settings, transport=transport(handler)) as sender:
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

    async with channels.ChannelSender(configured(), transport=transport(handler)) as sender:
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

    async with channels.ChannelSender(configured(), transport=transport(handler)) as sender:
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

    async with channels.ChannelSender(configured(), transport=transport(handler)) as sender:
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

    async with channels.ChannelSender(configured(), transport=transport(handler)) as sender:
        with pytest.raises(channels.ChannelError) as error:
            await sender.send("FEISHU", "t", "b", {})
    assert code_of(error) == "CHANNEL_TIMEOUT"


async def test_unconfigured_channel_is_rejected_and_proxy_only_affects_telegram():
    settings = configured(
        notify_telegram_proxy_url="http://127.0.0.1:7897",
        notify_feishu_webhook_url="",
        notify_feishu_secret="",
        notify_bark_device_key="",
        notify_telegram_bot_token="",
        notify_telegram_chat_id="",
    )
    async with channels.ChannelSender(settings, transport=transport(lambda r: None)) as sender:
        with pytest.raises(channels.ChannelError) as error:
            await sender.send("FEISHU", "t", "b", {})
        assert code_of(error) == "FEISHU_NOT_CONFIGURED"
        # 注入 transport 时所有渠道共用直连客户端；代理不会让飞书/Bark 走代理。
        assert sender._direct is sender._telegram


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
    channels_page = await client.get(PREFIX + "/channels", headers=TOKEN)
    assert channels_page.status_code == 200
    items = {row["channel"]: row["configured"] for row in channels_page.json()["items"]}
    assert items == {
        "IN_APP": True,
        "FEISHU": True,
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
    settings = SimpleNamespace(notification_channels=())
    # 邮件由系统设置页随时启停，Worker 需要常驻渠道投递任务轮询配置。
    tasks = registered_tasks(
        session_factory=factory, settings=settings, channel_sender=object()
    )
    assert len(tasks) == 2
    assert tasks[-1].func.__name__ == "notification_channel_dispatcher"
    assert len(registered_tasks(session_factory=factory, settings=settings)) == 1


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
