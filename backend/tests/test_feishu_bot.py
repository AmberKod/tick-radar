"""飞书交互机器人专项测试：渠道类型、卡片、API/LLM 客户端、运行时与只读数据工具。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import fakeredis.aioredis
import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cross_market.modules.feishu_bot.application import cards
from cross_market.modules.feishu_bot.application.bot import FeishuBotRuntime
from cross_market.modules.feishu_bot.application.tools import (
    TOOL_SPECS,
    BotDataProvider,
    BotToolExecutor,
)
from cross_market.modules.feishu_bot.infrastructure.feishu_api import FeishuApiError, FeishuBotApi
from cross_market.modules.feishu_bot.infrastructure.llm import LlmError, OllamaClient
from cross_market.modules.notifications.application.channels_registry import (
    load_feishu_bot_channels,
    load_runtime_channel_registry,
    validate_channel_ids,
)
from cross_market.modules.notifications.infrastructure.models import (
    NotificationChannel,
    NotificationDelivery,
    NotificationOutbox,
)
from cross_market.modules.notifications.interfaces.channels_router import (
    router as channels_router,
)
from cross_market.modules.securities.infrastructure.models import Security
from cross_market.modules.symbol_pools.infrastructure.models import (
    SymbolPool,
    SymbolPoolEvent,
    SymbolPoolMember,
    SymbolPoolRule,
)
from cross_market.modules.system.infrastructure.models import SystemSetting
from cross_market.shared.exceptions import AppError, register_exception_handlers

TOKEN = {"Authorization": "Bearer test-token"}
TABLES = [
    SystemSetting.__table__,
    Security.__table__,
    NotificationChannel.__table__,
    NotificationOutbox.__table__,
    NotificationDelivery.__table__,
    SymbolPool.__table__,
    SymbolPoolMember.__table__,
    SymbolPoolRule.__table__,
    SymbolPoolEvent.__table__,
]
BOT_PAYLOAD = {
    "name": "飞书交互机器人",
    "channel_type": "FEISHU_BOT",
    "enabled": True,
    "is_default": False,
    "feishu_domain": "https://open.feishu.cn",
    "app_id": "cli_interactive_bot",
    "app_secret": "secret-interactive-123",
}


@pytest.fixture
async def channel_env(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'bot_channels.db'}")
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
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, sf, key_file
    await engine.dispose()


async def test_feishu_bot_channel_is_encrypted_and_not_push_target(channel_env):
    client, sf, key_file = channel_env
    created = await client.post("/api/v1/notification-channels", json=BOT_PAYLOAD, headers=TOKEN)
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["channel_type"] == "FEISHU_BOT"
    assert body["app_id"] == "cli_interactive_bot"
    assert body["app_secret_configured"] is True
    assert "长连接交互机器人" in body["summary"]
    assert "secret-interactive-123" not in created.text
    bot_id = body["id"]

    async with sf() as session:
        stored = await session.get(NotificationChannel, bot_id)
        assert "secret-interactive-123" not in json.dumps(stored.config)
        bots = await load_feishu_bot_channels(session, key_file)
        assert [item["channel_id"] for item in bots] == [bot_id]
        assert bots[0]["app_secret"] == "secret-interactive-123"
        by_type, by_id, defaults = await load_runtime_channel_registry(session, key_file)
        assert "FEISHU_BOT" not in by_type
        assert bot_id not in by_id
        assert all(item[0] != "FEISHU_BOT" for item in defaults)
        with pytest.raises(AppError) as exc:
            await validate_channel_ids(session, [bot_id])
        assert exc.value.code == "NOTIFICATION_CHANNEL_NOT_PUSHABLE"

    # 编辑时留空 Secret 保留原值；停用后不再下发给机器人进程
    updated = await client.put(
        f"/api/v1/notification-channels/{bot_id}",
        json={**BOT_PAYLOAD, "app_secret": "", "enabled": False, "name": "交互机器人-改"},
        headers=TOKEN,
    )
    assert updated.status_code == 200, updated.text
    async with sf() as session:
        assert await load_feishu_bot_channels(session, key_file) == []
    enabled = await client.put(
        f"/api/v1/notification-channels/{bot_id}",
        json={**BOT_PAYLOAD, "app_secret": "", "enabled": True},
        headers=TOKEN,
    )
    assert enabled.status_code == 200, enabled.text
    async with sf() as session:
        bots = await load_feishu_bot_channels(session, key_file)
        assert bots[0]["app_secret"] == "secret-interactive-123"

    # 交互机器人不支持推送测试
    tested = await client.post(f"/api/v1/notification-channels/{bot_id}/test", headers=TOKEN)
    assert tested.status_code == 422
    assert tested.json()["code"] == "NOTIFICATION_CHANNEL_TEST_UNSUPPORTED"

    # 非法域名被拒绝
    bad = await client.post(
        "/api/v1/notification-channels",
        json={**BOT_PAYLOAD, "name": "bad", "feishu_domain": "https://evil.example.com"},
        headers=TOKEN,
    )
    assert bad.status_code == 422


def test_cards_are_schema_2_and_button_carries_regen_value():
    thinking = cards.thinking_card("苹果现在走势如何？")
    assert thinking["schema"] == "2.0"
    assert "苹果现在走势如何？" in json.dumps(thinking, ensure_ascii=False)

    answer = cards.answer_card(
        "q", "<think>内部推理</think>最终答案", ask_id="ask123", model="qwen3.5:9b"
    )
    assert answer["schema"] == "2.0"
    rendered = json.dumps(answer, ensure_ascii=False)
    assert "内部推理" not in rendered
    assert "最终答案" in rendered
    buttons = [
        element
        for element in answer["body"]["elements"]
        if isinstance(element, dict) and element.get("tag") == "button"
    ]
    assert buttons and buttons[0]["behaviors"][0]["value"] == {"a": "regen", "id": "ask123"}

    long_answer = cards.clean_answer("a" * 5000)
    assert "已截断" in long_answer
    assert len(long_answer) < 5000

    help_card = cards.help_card()
    assert "/quote" in json.dumps(help_card, ensure_ascii=False)


def test_ws_ignores_unregistered_subscribed_events():
    from lark_oapi import EventDispatcherHandler

    from cross_market.modules.feishu_bot.interfaces.feishu_ws import (
        _ignore_unregistered_events,
        extract_message_payload,
    )

    received: list[dict] = []
    handler = (
        EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(
            lambda data: received.append(extract_message_payload(data))
        )
        .build()
    )
    _ignore_unregistered_events(handler)

    def payload(event_type: str) -> bytes:
        return json.dumps(
            {
                "schema": "2.0",
                "header": {"event_id": "e1", "event_type": event_type, "token": "t"},
                "event": {},
            }
        ).encode()

    # 已订阅但未注册处理器的已读回执事件：静默忽略，不抛异常（否则长连接会回 500）
    assert handler._do_without_validation(payload("im.message.message_read_v1")) is None
    entered = payload("im.chat.access_event.bot_p2p_chat_entered_v1")
    assert handler._do_without_validation(entered) is None
    assert received == []

    # 已注册的消息事件仍正常分发
    message_payload = {
        "schema": "2.0",
        "header": {"event_id": "e2", "event_type": "im.message.receive_v1", "token": "t"},
        "event": {
            "sender": {"sender_id": {"open_id": "ou_1"}, "sender_type": "user"},
            "message": {
                "message_id": "om_1",
                "chat_id": "oc_1",
                "chat_type": "p2p",
                "message_type": "text",
                "content": '{"text":"hi"}',
                "mentions": [],
            },
        },
    }
    assert handler._do_without_validation(json.dumps(message_payload).encode()) is None
    assert received and received[0]["message_id"] == "om_1"


async def test_feishu_api_reply_patch_and_token_refresh():
    calls: list[dict] = []
    auth_count = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        calls.append({"method": request.method, "path": request.url.path, "body": body})
        if request.url.path.endswith("/tenant_access_token/internal"):
            auth_count["n"] += 1
            return httpx.Response(
                200,
                json={"code": 0, "tenant_access_token": f"tok-{auth_count['n']}", "expire": 7200},
            )
        if request.method == "POST" and request.url.path.endswith("/reply"):
            return httpx.Response(200, json={"code": 0, "data": {"message_id": "om_bot_1"}})
        if request.method == "PATCH":
            if request.headers.get("Authorization") == "Bearer tok-1":
                return httpx.Response(401, json={"code": 99991663, "msg": "token invalid"})
            return httpx.Response(200, json={"code": 0, "data": {}})
        return httpx.Response(404, json={"code": 404})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    api = FeishuBotApi(
        domain="https://open.feishu.cn",
        app_id="cli_x",
        app_secret="secret-x",
        client=client,
    )
    message_id = await api.reply_card("om_user_1", {"schema": "2.0"})
    assert message_id == "om_bot_1"
    reply_call = next(c for c in calls if c["path"].endswith("/reply"))
    assert reply_call["body"]["msg_type"] == "interactive"
    assert json.loads(reply_call["body"]["content"]) == {"schema": "2.0"}

    # PATCH 首次 401 后自动刷新 token 重试成功
    await api.patch_card("om_bot_1", {"schema": "2.0", "body": {"elements": []}})
    assert auth_count["n"] == 2
    patch_calls = [c for c in calls if c["method"] == "PATCH"]
    assert len(patch_calls) == 2
    assert patch_calls[-1]["path"] == "/open-apis/im/v1/messages/om_bot_1"
    assert "content" in patch_calls[-1]["body"]

    await client.aclose()

    def failing(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/tenant_access_token/internal"):
            return httpx.Response(200, json={"code": 10003, "msg": "app secret invalid"})
        return httpx.Response(500, json={"code": 1})

    bad_client = httpx.AsyncClient(transport=httpx.MockTransport(failing))
    bad_api = FeishuBotApi(
        domain="https://open.feishu.cn",
        app_id="cli_x",
        app_secret="very-secret-value",
        client=bad_client,
    )
    with pytest.raises(FeishuApiError) as exc:
        await bad_api.reply_card("om_1", {"schema": "2.0"})
    assert "very-secret-value" not in exc.value.code
    assert exc.value.code.startswith("FEISHU_BOT_AUTH_HTTP_200_CODE_10003")
    await bad_client.aclose()


async def test_ollama_client_disables_thinking_and_runs_tool_loop():
    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        has_tool_result = any(item.get("role") == "tool" for item in body["messages"])
        if not has_tool_result:
            return httpx.Response(
                200,
                json={
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "get_quote",
                                    "arguments": {"symbol": "BTCUSDT"},
                                }
                            }
                        ],
                    }
                },
            )
        return httpx.Response(
            200,
            json={"message": {"role": "assistant", "content": "BTCUSDT 现价 90000"}},
        )

    class Executor:
        def __init__(self):
            self.calls: list[tuple[str, dict]] = []

        async def execute(self, name: str, arguments: dict) -> dict:
            self.calls.append((name, arguments))
            return {"symbol": "BTCUSDT", "price": "90000"}

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    llm = OllamaClient(
        base_url="http://127.0.0.1:11434",
        model="qwen3.5:9b",
        timeout_seconds=30,
        client=client,
    )
    executor = Executor()
    answer = await llm.answer(
        question="BTC 现在多少钱？",
        history=[{"role": "user", "content": "你好"}, {"role": "assistant", "content": "你好！"}],
        tools=TOOL_SPECS,
        tool_executor=executor,
    )
    assert answer == "BTCUSDT 现价 90000"
    assert executor.calls == [("get_quote", {"symbol": "BTCUSDT"})]
    assert requests[0]["think"] is False
    assert requests[0]["stream"] is False
    assert requests[0]["tools"] == TOOL_SPECS
    assert [item["role"] for item in requests[0]["messages"]] == [
        "system",
        "user",
        "assistant",
        "user",
    ]
    tool_messages = [item for item in requests[1]["messages"] if item["role"] == "tool"]
    assert tool_messages and "90000" in tool_messages[0]["content"]
    await client.aclose()

    def error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    error_client = httpx.AsyncClient(transport=httpx.MockTransport(error_handler))
    failing_llm = OllamaClient(
        base_url="http://127.0.0.1:11434",
        model="qwen3.5:9b",
        timeout_seconds=30,
        client=error_client,
    )
    with pytest.raises(LlmError) as exc:
        await failing_llm.answer(question="hi")
    assert exc.value.code == "LLM_HTTP_500"
    await error_client.aclose()


async def test_ollama_client_requires_tool_call_for_data_questions():
    """模型跳过工具直接复用历史数字时必须再催一轮，不能把旧行情与旧时段发给用户。"""
    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        has_tool = any(item.get("role") == "tool" for item in body["messages"])
        nudged = any("请先调用工具" in str(item.get("content")) for item in body["messages"])
        if not has_tool and not nudged:
            return httpx.Response(
                200,
                json={
                    "message": {
                        "role": "assistant",
                        "content": "旧答案：341.05，常规交易时段之外",
                    }
                },
            )
        if not has_tool:
            return httpx.Response(
                200,
                json={
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "get_quote",
                                    "arguments": {"symbol": "US:AAPL"},
                                }
                            }
                        ],
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": "最新：340.66，常规交易时段（盘中）",
                }
            },
        )

    class Executor:
        def __init__(self):
            self.calls: list[tuple[str, dict]] = []

        async def execute(self, name: str, arguments: dict) -> dict:
            self.calls.append((name, arguments))
            return {
                "symbol": "US:AAPL",
                "price": "340.66",
                "market_state_label": "常规交易时段（盘中）",
            }

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    llm = OllamaClient(
        base_url="http://127.0.0.1:11434",
        model="qwen3.5:9b",
        timeout_seconds=30,
        client=client,
    )
    executor = Executor()
    answer = await llm.answer(
        question="苹果现在什么走势？",
        tools=TOOL_SPECS,
        tool_executor=executor,
        require_tool=True,
    )
    assert answer == "最新：340.66，常规交易时段（盘中）"
    assert executor.calls == [("get_quote", {"symbol": "US:AAPL"})]
    assert len(requests) == 3
    assert any("请先调用工具" in str(item.get("content")) for item in requests[1]["messages"])
    await client.aclose()


class FakeApi:
    def __init__(self):
        self.replies: list[tuple[str, dict]] = []
        self.patches: list[tuple[str, dict]] = []
        self.texts: list[tuple[str, str]] = []
        self.uploads: list[bytes] = []

    async def reply_card(self, message_id: str, card: dict) -> str:
        self.replies.append((message_id, card))
        return f"om_bot_{len(self.replies)}"

    async def reply_text(self, message_id: str, text: str) -> str:
        self.texts.append((message_id, text))
        return "om_text"

    async def patch_card(self, message_id: str, card: dict) -> None:
        self.patches.append((message_id, card))

    async def upload_image(self, png: bytes, *, filename: str = "kline.png") -> str:
        self.uploads.append(png)
        return f"img_key_{len(self.uploads)}"


class FakeLlm:
    model = "qwen3.5:9b"

    def __init__(self, answer: str = "这是模型回答"):
        self.answer_text = answer
        self.calls: list[dict] = []

    async def answer(
        self,
        *,
        question,
        history=None,
        tools=None,
        tool_executor=None,
        system_prompt=None,
        require_tool=False,
        required_tools=(),
    ) -> str:
        self.calls.append(
            {
                "question": question,
                "history": history,
                "tools": tools,
                "require_tool": require_tool,
                "required_tools": tuple(required_tools),
            }
        )
        return self.answer_text


class FakeProvider:
    async def get_quote(self, symbol: str, *, market_type: str = "AUTO") -> dict:
        if symbol.upper() != "BTCUSDT":
            return {"error": "QUOTE_NOT_FOUND", "message": f"未找到 {symbol}"}
        return {
            "kind": "EXCHANGE_CONTRACT",
            "venue": "BITGET",
            "symbol": "BTCUSDT",
            "price": "90000",
            "change_5m_pct": "1.2",
            "change_1h_pct": "-0.5",
            "change_24h_pct": "3.4",
            "change_7d_pct": None,
            "funding_rate": "0.01",
            "quality_status": "OK",
            "source_time": "2026-12-21T10:00:00Z",
        }

    async def search_symbols(self, keyword: str, *, limit: int = 12) -> dict:
        if keyword not in ("苹果", "AAPL"):
            return {"error": "SYMBOL_NOT_FOUND", "message": f"未找到与「{keyword}」匹配的标的"}
        return {
            "items": [
                {
                    "kind": "SECURITY",
                    "symbol": "US:AAPL",
                    "name": "苹果",
                    "price": "210",
                },
                {
                    "kind": "EXCHANGE_CONTRACT",
                    "venue": "BITGET",
                    "symbol": "AAPLUSDT",
                    "name": "苹果",
                    "price": "209.5",
                },
            ]
        }

    async def list_pools(self) -> list[dict]:
        return [
            {
                "name": "苹果 & 美光监控",
                "description": "",
                "rules": [{"name": "异动监控", "enabled": True, "match_mode": "ANY"}],
                "members": [
                    {
                        "kind": "SECURITY",
                        "venue": None,
                        "symbol": "US:MU",
                        "name": "美光科技",
                        "quote": {"kind": "SECURITY", "price": "803.9", "change_percent": "-6.2"},
                    }
                ],
            }
        ]

    async def get_pool_events(self, pool_name: str = "", limit: int = 5) -> dict:
        if pool_name and "不存在" in pool_name:
            return {"error": "POOL_NOT_FOUND", "message": "未找到标的池"}
        return {
            "items": [
                {
                    "title": "触发",
                    "pool_name": "苹果 & 美光监控",
                    "rule_name": "异动监控",
                    "symbols_summary": "美光科技 -6.2%",
                    "body": "",
                    "created_at": "2026-12-21T10:00:00+00:00",
                }
            ]
        }

    async def list_positions(self) -> dict:
        return {"items": []}

    async def get_kline_analysis(
        self, symbol: str, *, interval: str = "", limit=60, market_type: str = "AUTO"
    ) -> dict:
        return {
            "symbol": symbol,
            "kind": "SECURITY",
            "analysis": {"summary_text": "趋势：上升趋势"},
            "chart_attached": True,
            "_chart": {
                "key": f"BOT:{symbol}:1d",
                "symbol": symbol.split(":")[-1],
                "title": "苹果 AAPL",
                "interval": "日K",
                "change_pct": 1.2,
                "bars": [
                    {"t": "12-18", "o": 100, "h": 105, "l": 99, "c": 104, "v": 10},
                    {"t": "12-19", "o": 104, "h": 106, "l": 102, "c": 105, "v": 12},
                ],
                "caption": f"{symbol} · 日K",
            },
        }


def _runtime(redis, *, allowed: str = ""):
    settings = SimpleNamespace(
        feishu_bot_allowed_open_ids=allowed,
        feishu_bot_dedupe_ttl_seconds=86400,
        llm_context_turns=4,
    )
    api = FakeApi()
    llm = FakeLlm()
    runtime = FeishuBotRuntime(
        channel={"channel_id": "c1", "name": "test"},
        settings=settings,
        redis=redis,
        api=api,
        llm=llm,
        provider=FakeProvider(),
        tool_executor=BotToolExecutor(FakeProvider()),
    )
    return runtime, api, llm


async def _drain(runtime: FeishuBotRuntime) -> None:
    for _ in range(5):
        tasks = list(runtime._tasks)
        if not tasks:
            return
        await asyncio.gather(*tasks, return_exceptions=True)


def _message_payload(**overrides) -> dict:
    payload = {
        "message_id": "om_msg_1",
        "chat_id": "oc_chat_1",
        "chat_type": "p2p",
        "message_type": "text",
        "content": json.dumps({"text": "苹果和美光现在什么走势？"}),
        "sender_type": "user",
        "open_id": "ou_user_1",
        "mentions": [],
    }
    payload.update(overrides)
    return payload


async def test_bot_message_dedupe_placeholder_answer_and_regenerate():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    runtime, api, llm = _runtime(redis)

    await runtime.handle_message(_message_payload())
    await _drain(runtime)

    assert len(api.replies) == 1
    thinking = api.replies[0][1]
    assert "正在思考" in json.dumps(thinking, ensure_ascii=False)
    assert len(api.patches) == 1
    patch_message_id, answer_card = api.patches[0]
    assert patch_message_id == "om_bot_1"
    rendered = json.dumps(answer_card, ensure_ascii=False)
    assert "这是模型回答" in rendered
    assert llm.calls[0]["question"] == "苹果和美光现在什么走势？"
    assert llm.calls[0]["tools"] == TOOL_SPECS
    assert llm.calls[0]["history"] == []
    assert llm.calls[0]["require_tool"] is True
    assert llm.calls[0]["required_tools"] == ("get_kline_analysis",)

    # 同一 message_id 重复推送只处理一次
    await runtime.handle_message(_message_payload())
    await _drain(runtime)
    assert len(api.replies) == 1
    assert len(llm.calls) == 1

    # 会话历史已写入，供下一轮追问使用
    history = await runtime._load_history("oc_chat_1")
    assert [item["role"] for item in history] == ["user", "assistant"]

    # 第二轮追问携带历史
    await runtime.handle_message(
        _message_payload(
            message_id="om_msg_2",
            content=json.dumps({"text": "那美光呢？"}),
        )
    )
    await _drain(runtime)
    assert len(llm.calls) == 2
    assert len(llm.calls[1]["history"]) == 2

    # 点击「重新生成」：先更新为思考中，再异步替换为新回答
    button = next(
        element
        for element in answer_card["body"]["elements"]
        if isinstance(element, dict) and element.get("tag") == "button"
    )
    ask_id = button["behaviors"][0]["value"]["id"]
    llm.answer_text = "重新生成的回答"
    await runtime.handle_card_action(
        {"open_id": "ou_user_1", "message_id": "om_bot_1", "value": {"a": "regen", "id": ask_id}}
    )
    await _drain(runtime)
    assert len(llm.calls) == 3
    assert llm.calls[2]["question"] == "苹果和美光现在什么走势？"
    assert llm.calls[2]["history"] == []
    assert "重新生成的回答" in json.dumps(api.patches[-1][1], ensure_ascii=False)
    assert api.patches[-1][0] == "om_bot_1"

    await runtime.close()
    await redis.aclose()


async def test_bot_commands_whitelist_group_and_non_text():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    runtime, api, llm = _runtime(redis, allowed="ou_allowed")

    # 白名单外用户被忽略
    await runtime.handle_message(_message_payload(open_id="ou_stranger"))
    await _drain(runtime)
    assert api.replies == [] and api.texts == [] and llm.calls == []

    # 白名单内用户 /quote 命令不调用模型
    await runtime.handle_message(
        _message_payload(
            open_id="ou_allowed",
            message_id="om_cmd_1",
            content=json.dumps({"text": "/quote BTCUSDT"}),
        )
    )
    await _drain(runtime)
    assert len(api.replies) == 1
    rendered = json.dumps(api.replies[0][1], ensure_ascii=False)
    assert "BTCUSDT" in rendered and "90,000" in rendered
    assert llm.calls == []

    # /pools 与 /help
    await runtime.handle_message(
        _message_payload(
            open_id="ou_allowed",
            message_id="om_cmd_2",
            content=json.dumps({"text": "/pools"}),
        )
    )
    await runtime.handle_message(
        _message_payload(
            open_id="ou_allowed",
            message_id="om_cmd_3",
            content=json.dumps({"text": "/help"}),
        )
    )
    await _drain(runtime)
    pools_rendered = json.dumps(api.replies[-2][1], ensure_ascii=False)
    assert "苹果 & 美光监控" in pools_rendered and "美光科技" in pools_rendered
    help_rendered = json.dumps(api.replies[-1][1], ensure_ascii=False)
    assert "/positions" in help_rendered

    # 群聊未 @ 机器人不响应
    before = len(api.replies)
    await runtime.handle_message(
        _message_payload(
            open_id="ou_allowed",
            message_id="om_group_1",
            chat_type="group",
            mentions=[],
        )
    )
    await _drain(runtime)
    assert len(api.replies) == before

    # 群聊 @ 机器人：去掉 mention 占位符后正常响应
    await runtime.handle_message(
        _message_payload(
            open_id="ou_allowed",
            message_id="om_group_2",
            chat_type="group",
            content=json.dumps({"text": "@_user_1 你好"}),
            mentions=[{"key": "@_user_1", "name": "TickRadar"}],
        )
    )
    await _drain(runtime)
    assert llm.calls[-1]["question"] == "你好"
    assert llm.calls[-1]["require_tool"] is False
    assert llm.calls[-1]["required_tools"] == ()

    # 非文本消息直接提示
    await runtime.handle_message(
        _message_payload(open_id="ou_allowed", message_id="om_img_1", message_type="image")
    )
    await _drain(runtime)
    assert api.texts and "只支持文本" in api.texts[-1][1]

    await runtime.close()
    await redis.aclose()


async def test_bot_llm_failure_shows_error_card_and_llm_error_code():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    runtime, api, llm = _runtime(redis)

    async def boom(**kwargs):
        raise LlmError("LLM_UNREACHABLE")

    llm.answer = boom
    await runtime.handle_message(_message_payload())
    await _drain(runtime)
    rendered = json.dumps(api.patches[-1][1], ensure_ascii=False)
    assert "无法连接本地大模型服务" in rendered
    await runtime.close()
    await redis.aclose()


async def test_bot_data_provider_reads_caches_and_pools(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'bot_data.db'}")
    async with engine.begin() as conn:
        for table in TABLES:
            await conn.run_sync(table.create)
    sf = async_sessionmaker(engine, expire_on_commit=False)
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    await redis.set(
        "exchange_trends:bitget:v1",
        json.dumps(
            {
                "venue": "BITGET",
                "quality_status": "OK",
                "received_at": "2026-12-21T10:00:00Z",
                "contracts": [
                    {
                        "symbol": "BTCUSDT",
                        "last_price": "90000",
                        "change_5m_pct": "1.2",
                        "change_1h_pct": "-0.5",
                        "change_24h_pct": "3.4",
                        "change_7d_pct": "10",
                        "funding_rate": "0.01",
                        "source_time_raw": "2026-12-21T10:00:00Z",
                    }
                ],
            }
        ),
    )
    await redis.set(
        "market:quote:US:AAPL",
        json.dumps(
            {
                "symbol": "US:AAPL",
                "name": "苹果",
                "price": "200.5",
                "change_percent": "1.23",
                "currency": "USD",
                "source": "finnhub_rest",
                "source_time_status": "RECENT",
                "market_status": "MARKET_CLOSED",
                "market_state": "CLOSED",
                "received_at": "2026-12-21T10:00:00Z",
            }
        ),
    )
    await redis.set(
        "symbol_pools:spot:BITGET:BTC",
        json.dumps({"price": "90000", "change_24h": "1.5", "volume_24h": "1000"}),
    )
    async with sf() as session:
        pool = SymbolPool(id=str(uuid4()), name="苹果 & 美光监控", description="测试池")
        session.add(pool)
        session.add(
            SymbolPoolMember(
                id=str(uuid4()),
                pool_id=pool.id,
                kind="SECURITY",
                venue=None,
                symbol="US:AAPL",
                item_key="SECURITY:US:AAPL",
            )
        )
        session.add(
            SymbolPoolMember(
                id=str(uuid4()),
                pool_id=pool.id,
                kind="EXCHANGE_CONTRACT",
                venue="BITGET",
                symbol="BTCUSDT",
                item_key="EXCHANGE_CONTRACT:BITGET:BTCUSDT",
            )
        )
        session.add(
            SymbolPoolMember(
                id=str(uuid4()),
                pool_id=pool.id,
                kind="CRYPTO_SPOT",
                venue="BITGET",
                symbol="BTC",
                item_key="CRYPTO_SPOT:BITGET:BTC",
            )
        )
        session.add(
            SymbolPoolRule(
                id=str(uuid4()),
                pool_id=pool.id,
                name="异动监控",
                enabled=True,
                match_mode="ANY",
                conditions=[{"type": "CHANGE_ABOVE", "window": "24h", "threshold": "3"}],
                cooldown_seconds=1800,
                channel_ids=[],
                include_in_app=True,
            )
        )
        session.add(
            SymbolPoolEvent(
                id=str(uuid4()),
                pool_id=pool.id,
                pool_name="苹果 & 美光监控",
                rule_id="r1",
                rule_name="异动监控",
                item_count=1,
                symbols_summary="苹果 +1.23%",
                title="苹果异动",
                body="苹果 24h 涨 1.23%",
                items=[],
            )
        )
        await session.commit()

    provider = BotDataProvider(session_factory=sf, redis=redis)

    contract = await provider.get_quote("BTCUSDT")
    assert contract["kind"] == "EXCHANGE_CONTRACT"
    assert contract["venue"] == "BITGET"
    assert contract["price"] == "90000"
    assert contract["quality_status"] == "OK"
    assert contract["market_status"] == "ALWAYS_OPEN"
    assert contract["market_state"] == "ALWAYS_OPEN"
    assert contract["market_state_label"] == "7×24 小时连续交易"
    assert contract["received_at_beijing"] == "2026-12-21 18:00:00 GMT+8"
    # 只写基础代码时补 USDT 后缀再查合约
    assert (await provider.get_quote("BTC"))["symbol"] == "BTCUSDT"
    stock = await provider.get_quote("AAPL")
    assert stock["kind"] == "SECURITY" and stock["symbol"] == "US:AAPL"
    assert stock["price"] == "200.5"
    # 缓存记录不完整（缺 market/provider_symbol）时退回原始字段，不抛错
    assert stock["market_state"] == "CLOSED"
    assert (await provider.get_quote("US:AAPL"))["name"] == "苹果"
    assert (await provider.get_quote("NOPE"))["error"] == "QUOTE_NOT_FOUND"

    pools = await provider.list_pools()
    assert pools[0]["name"] == "苹果 & 美光监控"
    assert pools[0]["rules"][0]["name"] == "异动监控"
    by_symbol = {member["symbol"]: member for member in pools[0]["members"]}
    assert by_symbol["US:AAPL"]["quote"]["price"] == "200.5"
    assert by_symbol["BTCUSDT"]["quote"]["price"] == "90000"
    assert by_symbol["BTC"]["quote"]["kind"] == "CRYPTO_SPOT"
    assert by_symbol["BTC"]["quote"]["market_status"] == "ALWAYS_OPEN"

    events = await provider.get_pool_events(pool_name="苹果")
    assert events["items"][0]["rule_name"] == "异动监控"
    assert (await provider.get_pool_events(pool_name="不存在的池"))["error"] == "POOL_NOT_FOUND"

    executor = BotToolExecutor(provider)
    assert (await executor.execute("get_quote", {"symbol": "AAPL"}))["price"] == "200.5"
    assert (await executor.execute("unknown_tool", {}))["error"] == "UNKNOWN_TOOL"

    await redis.aclose()
    await engine.dispose()


async def test_bot_stock_quote_computes_live_market_state_from_calendar():
    """缓存里的时段是写入瞬间的默认值；机器人读取时必须按当前时刻用交易日历重算。"""
    from datetime import UTC, datetime

    from cross_market.modules.market_calendar.application.service import CalendarService

    calendar = CalendarService()
    await calendar.warmup()
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    await redis.set(
        "market:quote:US:AAPL",
        json.dumps(
            {
                "symbol": "US:AAPL",
                "name": "苹果",
                "market": "US",
                "currency": "USD",
                "provider_symbol": "usAAPL",
                "source": "futu_openapi",
                "price": "200.5",
                "prev_close": "198",
                "change": "2.5",
                "change_percent": "1.2626",
                "market_timestamp": "2026-03-06T14:59:30Z",
                "timestamp_timezone_basis": "UTC_EXPLICIT",
                "received_at": "2026-03-06T14:59:40Z",
                "quality_status": "UNKNOWN",
                "market_state": "UNKNOWN",
                "market_state_reason": "交易日历尚未接入",
            }
        ),
    )
    # 2026-03-06 15:00 UTC = 美东 10:00 EST（冬令时常规交易时段）
    now = datetime(2026, 3, 6, 15, 0, tzinfo=UTC)
    provider = BotDataProvider(
        session_factory=None, redis=redis, calendar=calendar, clock=lambda: now
    )
    stock = await provider.get_quote("AAPL")
    assert stock["market_state"] == "REGULAR_SESSION"
    assert stock["market_state_label"] == "常规交易时段（盘中）"
    assert stock["market_state_basis"] == "EXCHANGE_CALENDARS_REGULAR"
    assert stock["market_state_reason"] != "交易日历尚未接入"
    assert stock["source_time_status"] == "RECENT"
    assert stock["quality_status"] == "UNKNOWN"
    assert stock["received_at_beijing"] == "2026-03-06 22:59:40 GMT+8"
    # 美东 09:00（盘前）只判「常规交易时段之外」，不猜具体盘前/盘后
    before_open = datetime(2026, 3, 6, 14, 0, tzinfo=UTC)
    provider_before = BotDataProvider(
        session_factory=None, redis=redis, calendar=calendar, clock=lambda: before_open
    )
    before_stock = await provider_before.get_quote("AAPL")
    assert before_stock["market_state"] == ("OUTSIDE_REGULAR_SESSION")
    assert before_stock["market_state_label"] == "常规交易时段之外（盘前/盘后/夜盘未区分）"
    await redis.aclose()


def _sample_bars(count: int = 80, *, step: float = 1.0, start: float = 100.0) -> list[dict]:
    from datetime import UTC, datetime, timedelta

    bars: list[dict] = []
    base = datetime(2026, 9, 1, tzinfo=UTC)
    price = start
    for index in range(count):
        opening = price
        close = price + step
        high = max(opening, close) + 0.6
        low = min(opening, close) - 0.6
        bars.append(
            {
                "date": (base + timedelta(days=index)).date().isoformat(),
                "open": opening,
                "high": high,
                "low": low,
                "close": close,
                "volume": 1000.0 + index * 10,
            }
        )
        price = close
    return bars


def test_kline_analysis_computes_trend_indicators_and_patterns():
    from cross_market.modules.feishu_bot.application.analysis import analyze_bars

    up = analyze_bars(_sample_bars(80, step=1.0))
    assert up["sufficient"] is True
    assert up["bar_count"] == 80
    assert up["trend"] == "上升趋势"
    assert up["ma"]["alignment"] == "多头排列"
    assert up["ma"]["ma60"] is not None
    assert up["macd"]["dif"] is not None and up["macd"]["hist"] is not None
    assert up["rsi14"] is not None and up["rsi_state"] is not None
    assert up["kdj"] is not None and up["boll"] is not None
    assert up["support"] < up["resistance"]
    assert up["change_5d_pct"] > 0 and up["change_20d_pct"] > 0
    summary = up["summary_text"]
    for keyword in (
        "趋势：",
        "均线：",
        "MACD(12,26,9)",
        "动量：",
        "BOLL(20,2)",
        "支撑/压力：",
        "K线形态：",
    ):
        assert keyword in summary

    down = analyze_bars(_sample_bars(80, step=-1.0, start=200.0))
    assert down["trend"] == "下降趋势"
    assert down["ma"]["alignment"] == "空头排列"
    assert down["change_20d_pct"] < 0

    # 样本不足时如实返回，不硬算指标
    short = analyze_bars(_sample_bars(5))
    assert short["sufficient"] is False
    assert "样本不足" in short["summary_text"]


async def test_bot_kline_tool_returns_analysis_and_chart_spec():
    from datetime import UTC, datetime, timedelta

    class FakeHistory:
        def __init__(self):
            self.calls: list[tuple] = []

        async def get_history(self, symbol, limit=120, adjustment="raw"):
            self.calls.append((symbol, limit, adjustment))
            bars = _sample_bars(limit)
            return SimpleNamespace(
                symbol=symbol,
                source="futu_openapi",
                data_as_of=datetime(2026, 12, 20, tzinfo=UTC).date(),
                bars=[
                    SimpleNamespace(
                        date=datetime.fromisoformat(item["date"]).date(),
                        open=str(item["open"]),
                        high=str(item["high"]),
                        low=str(item["low"]),
                        close=str(item["close"]),
                        volume=str(item["volume"]),
                    )
                    for item in bars
                ],
            )

    class FakeCandles:
        def __init__(self):
            self.calls: list[tuple] = []

        async def get_candles(self, symbol, interval, limit, refresh=False):
            self.calls.append((symbol, interval, limit, refresh))
            base = datetime(2026, 12, 20, tzinfo=UTC)
            bars = []
            price = 90000.0
            for index in range(limit):
                opening = price
                close = price + 10
                bars.append(
                    SimpleNamespace(
                        open_time_utc=base + timedelta(hours=index),
                        open=str(opening),
                        high=str(max(opening, close) + 5),
                        low=str(min(opening, close) - 5),
                        close=str(close),
                        volume="12.5",
                    )
                )
                price = close
            return SimpleNamespace(
                bars=bars,
                source="bitget_public",
                quality_status="OK",
                received_at=base,
                error=None,
            )

    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    await redis.set(
        "exchange_trends:bitget:v1",
        json.dumps(
            {
                "venue": "BITGET",
                "quality_status": "OK",
                "received_at": "2026-12-21T10:00:00Z",
                "contracts": [{"symbol": "BTCUSDT", "last_price": "90000"}],
            }
        ),
    )
    history = FakeHistory()
    candles = FakeCandles()
    provider = BotDataProvider(
        session_factory=None,
        redis=redis,
        history_service=history,
        candle_service=candles,
    )
    executor = BotToolExecutor(provider)

    stock = await executor.execute("get_kline_analysis", {"symbol": "US:AAPL", "limit": 40})
    assert stock["kind"] == "SECURITY"
    assert stock["interval"] == "1d" and stock["interval_label"] == "日K"
    assert stock["chart_attached"] is True
    assert stock["analysis"]["sufficient"] is True
    # 40 根日线不足 60 日均线，趋势判定降级为「偏强」而不是硬套多头排列
    assert stock["analysis"]["trend"] == "偏强"
    assert stock["bar_count"] == 40
    assert "_chart" not in stock
    assert history.calls == [("US:AAPL", 40, "raw")]
    assert len(executor.charts) == 1
    chart = executor.charts[0]
    assert chart["key"] == "BOT:US:AAPL:1d"
    assert chart["interval"] == "日K"
    assert len(chart["bars"]) == 40
    assert chart["bars"][0]["o"] == 100.0
    assert "US:AAPL" in chart["caption"]

    contract = await executor.execute(
        "get_kline_analysis", {"symbol": "BTCUSDT", "interval": "1h", "limit": 30}
    )
    assert contract["kind"] == "EXCHANGE_CONTRACT"
    assert contract["venue"] == "BITGET"
    assert contract["interval_label"] == "1H"
    assert contract["analysis"]["sufficient"] is True
    assert candles.calls == [("CX:BITGET:PERP:BTCUSDT", "1h", 30, False)]
    assert len(executor.charts) == 2
    assert executor.charts[1]["interval"] == "1H"
    # 同一标的重复调用不重复收图
    await executor.execute("get_kline_analysis", {"symbol": "US:AAPL"})
    assert len(executor.charts) == 2

    # 未配置 K 线服务时返回明确错误，而不是抛异常
    bare = BotDataProvider(session_factory=None, redis=redis)
    error = await BotToolExecutor(bare).execute("get_kline_analysis", {"symbol": "US:AAPL"})
    assert error["error"] == "KLINE_UNAVAILABLE"
    assert (await BotToolExecutor(bare).execute("get_kline_analysis", {"symbol": ""}))[
        "error"
    ] == "EMPTY_SYMBOL"

    # fork 出来的执行器互不串图
    forked = executor.fork()
    assert forked.charts == [] and forked.provider is provider
    assert len(executor.drain_charts()) == 2
    assert executor.charts == []

    await redis.aclose()


async def test_feishu_api_uploads_image():
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/tenant_access_token/internal"):
            return httpx.Response(
                200, json={"code": 0, "tenant_access_token": "tok-1", "expire": 7200}
            )
        calls.append(
            {
                "path": request.url.path,
                "content_type": request.headers.get("content-type", ""),
                "body": request.content,
            }
        )
        return httpx.Response(200, json={"code": 0, "data": {"image_key": "img_v3_abc"}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    api = FeishuBotApi(
        domain="https://open.feishu.cn",
        app_id="cli_x",
        app_secret="secret-x",
        client=client,
    )
    key = await api.upload_image(b"\x89PNG\r\n\x1a\nfake")
    assert key == "img_v3_abc"
    assert calls[0]["path"] == "/open-apis/im/v1/images"
    assert calls[0]["content_type"].startswith("multipart/form-data")
    assert b"image_type" in calls[0]["body"] and b"message" in calls[0]["body"]
    await client.aclose()

    def failing(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/tenant_access_token/internal"):
            return httpx.Response(
                200, json={"code": 0, "tenant_access_token": "tok-1", "expire": 7200}
            )
        return httpx.Response(200, json={"code": 234001, "msg": "invalid image"})

    bad_client = httpx.AsyncClient(transport=httpx.MockTransport(failing))
    bad_api = FeishuBotApi(
        domain="https://open.feishu.cn",
        app_id="cli_x",
        app_secret="secret-x",
        client=bad_client,
    )
    with pytest.raises(FeishuApiError) as exc:
        await bad_api.upload_image(b"not-an-image")
    assert exc.value.code == "FEISHU_BOT_IMAGE_HTTP_200_CODE_234001"
    await bad_client.aclose()


def test_cards_answer_includes_kline_images_and_chart_note():
    card = cards.answer_card(
        "苹果走势？",
        "形态分析：上升趋势",
        ask_id="ask1",
        model="qwen3.5:9b",
        images=[{"img_key": "img_key_1", "caption": "苹果（US:AAPL）· 日K"}],
    )
    elements = card["body"]["elements"]
    images = [item for item in elements if isinstance(item, dict) and item.get("tag") == "img"]
    assert images and images[0]["img_key"] == "img_key_1"
    assert images[0]["scale_type"] == "fit_horizontal"
    rendered = json.dumps(card, ensure_ascii=False)
    assert "苹果（US:AAPL）· 日K" in rendered
    assert "形态分析：上升趋势" in rendered

    degraded = cards.answer_card(
        "q",
        "文字版分析",
        ask_id="ask1",
        model="m",
        images=[],
        chart_note="K 线图生成或上传失败，以上为文字版形态分析。",
    )
    assert "K 线图生成或上传失败" in json.dumps(degraded, ensure_ascii=False)
    # 个别小模型会在开头输出字面量 /n 代替换行
    assert cards.clean_answer("/n /n 形态分析：上升趋势") == "形态分析：上升趋势"


async def test_ollama_client_requires_kline_tool_for_trend_questions():
    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        has_tool = any(item.get("role") == "tool" for item in body["messages"])
        nudged = any(
            "请先调用 get_kline_analysis" in str(item.get("content")) for item in body["messages"]
        )
        if not has_tool and not nudged:
            return httpx.Response(
                200,
                json={"message": {"role": "assistant", "content": "苹果会涨，建议关注。"}},
            )
        if not has_tool:
            return httpx.Response(
                200,
                json={
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "get_kline_analysis",
                                    "arguments": {"symbol": "US:AAPL"},
                                }
                            }
                        ],
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": "形态分析：上升趋势，均线多头排列。",
                }
            },
        )

    class Executor:
        def __init__(self):
            self.calls: list[tuple[str, dict]] = []

        async def execute(self, name: str, arguments: dict) -> dict:
            self.calls.append((name, arguments))
            return {"symbol": "US:AAPL", "chart_attached": True, "analysis": {}}

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    llm = OllamaClient(
        base_url="http://127.0.0.1:11434",
        model="qwen3.5:9b",
        timeout_seconds=30,
        client=client,
    )
    executor = Executor()
    answer = await llm.answer(
        question="苹果现在什么走势？",
        tools=TOOL_SPECS,
        tool_executor=executor,
        require_tool=True,
        required_tools=("get_kline_analysis",),
    )
    assert answer.startswith("形态分析")
    assert executor.calls == [("get_kline_analysis", {"symbol": "US:AAPL"})]
    assert len(requests) == 3
    assert any(
        "请先调用 get_kline_analysis" in str(item.get("content"))
        for item in requests[1]["messages"]
    )
    await client.aclose()


async def test_bot_kline_command_returns_chart_and_analysis():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    runtime, api, llm = _runtime(redis)
    await runtime.handle_message(
        _message_payload(
            message_id="om_kline_1",
            content=json.dumps({"text": "/kline US:AAPL"}),
        )
    )
    await _drain(runtime)
    assert llm.calls == []
    assert len(api.uploads) == 1 and api.uploads[0][:4] == b"\x89PNG"
    card = api.replies[-1][1]
    rendered = json.dumps(card, ensure_ascii=False)
    assert "US:AAPL" in rendered and "趋势：上升趋势" in rendered
    images = [e for e in card["body"]["elements"] if isinstance(e, dict) and e.get("tag") == "img"]
    assert images and images[0]["img_key"] == "img_key_1"
    await runtime.close()
    await redis.aclose()


async def test_bot_answer_attaches_kline_image_and_falls_back_when_upload_fails():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    runtime, api, llm = _runtime(redis)

    async def answer(
        *,
        question,
        history=None,
        tools=None,
        tool_executor=None,
        system_prompt=None,
        require_tool=False,
        required_tools=(),
    ):
        result = await tool_executor.execute("get_kline_analysis", {"symbol": "US:AAPL"})
        assert result["chart_attached"] is True
        return "形态分析：上升趋势"

    llm.answer = answer
    await runtime.handle_message(_message_payload())
    await _drain(runtime)
    assert len(api.uploads) == 1 and api.uploads[0][:4] == b"\x89PNG"
    card = api.patches[-1][1]
    images = [e for e in card["body"]["elements"] if isinstance(e, dict) and e.get("tag") == "img"]
    assert images and images[0]["img_key"] == "img_key_1"
    rendered = json.dumps(card, ensure_ascii=False)
    assert "US:AAPL · 日K" in rendered
    assert "形态分析：上升趋势" in rendered

    # 上传失败时降级为文字回答并给出说明
    async def failing_upload(png: bytes, *, filename: str = "kline.png") -> str:
        raise FeishuApiError("FEISHU_BOT_IMAGE_HTTP_500_CODE_1")

    api.upload_image = failing_upload
    await runtime.handle_message(
        _message_payload(message_id="om_msg_2", content=json.dumps({"text": "苹果走势？"}))
    )
    await _drain(runtime)
    degraded = json.dumps(api.patches[-1][1], ensure_ascii=False)
    assert "K 线图生成或上传失败" in degraded
    assert "形态分析：上升趋势" in degraded

    await runtime.close()
    await redis.aclose()


async def test_bot_kline_tool_distinguishes_contract_and_security():
    from datetime import UTC, datetime, timedelta

    class FakeHistory:
        def __init__(self):
            self.calls: list[tuple] = []

        async def get_history(self, symbol, limit=120, adjustment="raw"):
            self.calls.append((symbol, limit, adjustment))
            bars = _sample_bars(limit)
            return SimpleNamespace(
                symbol=symbol,
                source="futu_openapi",
                data_as_of=datetime(2026, 12, 20, tzinfo=UTC).date(),
                bars=[
                    SimpleNamespace(
                        date=datetime.fromisoformat(item["date"]).date(),
                        open=str(item["open"]),
                        high=str(item["high"]),
                        low=str(item["low"]),
                        close=str(item["close"]),
                        volume=str(item["volume"]),
                    )
                    for item in bars
                ],
            )

    class FakeCandles:
        def __init__(self):
            self.calls: list[tuple] = []

        async def get_candles(self, symbol, interval, limit, refresh=False):
            self.calls.append((symbol, interval, limit, refresh))
            base = datetime(2026, 12, 20, tzinfo=UTC)
            bars = []
            price = 200.0
            for index in range(limit):
                opening = price
                close = price + 1
                bars.append(
                    SimpleNamespace(
                        open_time_utc=base + timedelta(hours=index),
                        open=str(opening),
                        high=str(max(opening, close) + 0.5),
                        low=str(min(opening, close) - 0.5),
                        close=str(close),
                        volume="100",
                    )
                )
                price = close
            return SimpleNamespace(
                bars=bars,
                source="bitget_usdt_futures_public",
                quality_status="OK",
                received_at=base,
                error=None,
            )

    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    await redis.set(
        "exchange_trends:bitget:v1",
        json.dumps(
            {
                "venue": "BITGET",
                "quality_status": "OK",
                "received_at": "2026-12-21T10:00:00Z",
                "contracts": [
                    {"symbol": "AAPLUSDT", "last_price": "209.5", "change_24h_pct": "1.1"},
                    {"symbol": "MUUSDT", "last_price": "95.2", "change_24h_pct": "-2.3"},
                    {"symbol": "MUSDT", "last_price": "0.5"},
                    {"symbol": "MUUUSDT", "last_price": "0.1"},
                ],
            }
        ),
    )
    await redis.set(
        "market:quote:US:AAPL",
        json.dumps(
            {
                "symbol": "US:AAPL",
                "name": "苹果",
                "price": "210",
                "change": "2",
                "change_percent": "0.96",
                "market_state": "REGULAR_SESSION",
                "received_at": "2026-12-21T15:00:00Z",
            }
        ),
    )
    await redis.set(
        "market:quote:US:MU",
        json.dumps(
            {
                "symbol": "US:MU",
                "name": "美光科技",
                "price": "96",
                "change": "-2.1",
                "change_percent": "-2.14",
                "market_state": "REGULAR_SESSION",
                "received_at": "2026-12-21T15:00:00Z",
            }
        ),
    )
    history = FakeHistory()
    candles = FakeCandles()
    provider = BotDataProvider(
        session_factory=None,
        redis=redis,
        history_service=history,
        candle_service=candles,
    )
    executor = BotToolExecutor(provider)

    # 问「苹果合约」：market_type=CONTRACT 必须命中 AAPLUSDT 永续，而不是 US:AAPL 证券
    quote = await executor.execute("get_quote", {"symbol": "AAPL", "market_type": "CONTRACT"})
    assert quote["kind"] == "EXCHANGE_CONTRACT"
    assert quote["venue"] == "BITGET"
    assert quote["symbol"] == "AAPLUSDT"
    assert quote["market_state"] == "ALWAYS_OPEN"
    # 问证券：market_type=SECURITY 命中 US:AAPL
    security = await executor.execute("get_quote", {"symbol": "AAPL", "market_type": "SECURITY"})
    assert security["kind"] == "SECURITY"
    assert security["symbol"] == "US:AAPL"
    assert security["market_state_label"] == "常规交易时段（盘中）"
    # AUTO 对裸代码优先已有证券缓存（问股票时的默认行为不变）
    auto = await executor.execute("get_quote", {"symbol": "AAPL"})
    assert auto["kind"] == "SECURITY"

    contract = await executor.execute(
        "get_kline_analysis",
        {"symbol": "AAPL", "market_type": "CONTRACT", "limit": 30},
    )
    assert contract["kind"] == "EXCHANGE_CONTRACT"
    assert contract["symbol"] == "BITGET:AAPLUSDT"
    assert contract["venue"] == "BITGET"
    assert contract["analysis"]["sufficient"] is True
    assert candles.calls == [("CX:BITGET:PERP:AAPLUSDT", "1h", 30, False)]
    assert len(executor.charts) == 1
    assert executor.charts[0]["key"] == "BOT:BITGET:AAPLUSDT:1h"

    stock = await executor.execute(
        "get_kline_analysis",
        {"symbol": "US:AAPL", "market_type": "SECURITY", "limit": 30},
    )
    assert stock["kind"] == "SECURITY"
    assert stock["symbol"] == "US:AAPL"
    assert history.calls == [("US:AAPL", 30, "raw")]

    # 合约查不到时给出 search_symbols 提示，而不是默默用证券代替
    missing = await executor.execute("get_quote", {"symbol": "NOTREAL", "market_type": "CONTRACT"})
    assert missing["error"] == "QUOTE_NOT_FOUND"
    assert "search_symbols" in missing["message"]

    # search_symbols：中文名能同时找到证券与合约，且精确 base 优先于噪声代码
    found = await executor.execute("search_symbols", {"keyword": "苹果"})
    keys = [(item["kind"], item["symbol"]) for item in found["items"]]
    assert ("SECURITY", "US:AAPL") in keys
    assert ("EXCHANGE_CONTRACT", "AAPLUSDT") in keys
    mu = await executor.execute("search_symbols", {"keyword": "美光"})
    mu_keys = [(item["kind"], item["symbol"]) for item in mu["items"]]
    assert ("EXCHANGE_CONTRACT", "MUUSDT") in mu_keys
    assert ("SECURITY", "US:MU") in mu_keys
    assert mu_keys.index(("EXCHANGE_CONTRACT", "MUUSDT")) < mu_keys.index(
        ("EXCHANGE_CONTRACT", "MUUUSDT")
    )
    by_code = await executor.execute("search_symbols", {"keyword": "AAPL"})
    code_keys = [(item["kind"], item["symbol"]) for item in by_code["items"]]
    assert ("EXCHANGE_CONTRACT", "AAPLUSDT") in code_keys
    assert ("SECURITY", "US:AAPL") in code_keys
    unknown = await executor.execute("search_symbols", {"keyword": "不存在的标的"})
    assert unknown["error"] == "SYMBOL_NOT_FOUND"

    await redis.aclose()


async def test_bot_contract_question_requires_symbol_search():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    runtime, api, llm = _runtime(redis)

    await runtime.handle_message(
        _message_payload(
            message_id="om_contract_1",
            content=json.dumps({"text": "苹果和美光的合约现在什么走势？"}),
        )
    )
    await _drain(runtime)
    assert llm.calls[-1]["required_tools"] == ("search_symbols", "get_kline_analysis")

    # 已经给出 USDT 合约代码时不必强制搜索
    await runtime.handle_message(
        _message_payload(
            message_id="om_contract_2",
            content=json.dumps({"text": "AAPLUSDT 合约走势？"}),
        )
    )
    await _drain(runtime)
    assert llm.calls[-1]["required_tools"] == ("get_kline_analysis",)

    # 普通证券走势问题不强制搜索合约
    await runtime.handle_message(
        _message_payload(
            message_id="om_contract_3",
            content=json.dumps({"text": "苹果现在什么走势？"}),
        )
    )
    await _drain(runtime)
    assert llm.calls[-1]["required_tools"] == ("get_kline_analysis",)

    await runtime.close()
    await redis.aclose()


def test_system_prompt_forbids_contract_mislabel_and_market_state_override():
    from cross_market.modules.feishu_bot.infrastructure.llm import build_system_prompt

    prompt = build_system_prompt()
    assert "证券与合约是不同标的" in prompt
    assert "search_symbols" in prompt
    assert "AAPLUSDT" in prompt and "MUUSDT" in prompt
    assert "不得用 US:AAPL 等证券行情冒充合约行情" in prompt
    assert "不得在未搜索确认前断言某标的没有合约" in prompt
    assert "不得补充「实际已收盘/实际盘中/盘前」等相反判断或质疑" in prompt
    assert "interval_label" in prompt
