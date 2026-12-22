"""飞书长连接接收器：在独立线程中运行 lark-oapi WebSocket 客户端。

lark-oapi 的 ws Client 是同步阻塞实现，且使用模块级事件循环；这里把它放进专用线程，
事件回调只做最小解析并立即把协程投递回主事件循环，保证飞书 3 秒内收到响应。
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Awaitable, Callable
from typing import Any

logger = logging.getLogger(__name__)


def extract_message_payload(data: Any) -> dict:
    event = getattr(data, "event", None)
    sender = getattr(event, "sender", None)
    message = getattr(event, "message", None)
    sender_id = getattr(sender, "sender_id", None)
    mentions: list[dict] = []
    for item in getattr(message, "mentions", None) or []:
        mentions.append(
            {
                "key": str(getattr(item, "key", "") or ""),
                "name": str(getattr(item, "name", "") or ""),
            }
        )
    return {
        "message_id": str(getattr(message, "message_id", "") or ""),
        "chat_id": str(getattr(message, "chat_id", "") or ""),
        "chat_type": str(getattr(message, "chat_type", "") or ""),
        "message_type": str(getattr(message, "message_type", "") or ""),
        "content": str(getattr(message, "content", "") or ""),
        "sender_type": str(getattr(sender, "sender_type", "") or ""),
        "open_id": str(getattr(sender_id, "open_id", "") or ""),
        "mentions": mentions,
    }


def extract_card_payload(data: Any) -> dict:
    event = getattr(data, "event", None)
    operator = getattr(event, "operator", None)
    action = getattr(event, "action", None)
    context = getattr(event, "context", None)
    value = getattr(action, "value", None)
    return {
        "open_id": str(getattr(operator, "open_id", "") or ""),
        "message_id": str(getattr(context, "open_message_id", "") or ""),
        "chat_id": str(getattr(context, "open_chat_id", "") or ""),
        "action_tag": str(getattr(action, "tag", "") or ""),
        "value": value if isinstance(value, dict) else {},
    }


def _ignore_unregistered_events(handler) -> None:
    """忽略已订阅但未注册处理器的事件（已读回执、进入会话等）。

    lark-oapi 对没有处理器的订阅事件会抛 EventException，长连接客户端据此回 500，
    飞书会反复重推并刷 ERROR 日志；这些事件与机器人无关，直接返回成功即可。
    """
    from lark_oapi.core.exception import EventException

    original = handler._do_without_validation

    def dispatch(payload: bytes):
        try:
            return original(payload)
        except EventException as exc:
            if "processor not found" in str(exc):
                return None
            raise

    handler._do_without_validation = dispatch


class FeishuLongConnection:
    """单条飞书应用长连接。同一应用只能有一个有效接收端，配置变更时需重建实例。"""

    def __init__(
        self,
        *,
        domain: str,
        app_id: str,
        app_secret: str,
        loop: asyncio.AbstractEventLoop,
        on_message: Callable[[dict], Awaitable[None]],
        on_card_action: Callable[[dict], Awaitable[None]],
        name: str = "",
    ):
        self._domain = domain or "https://open.feishu.cn"
        self._app_id = app_id
        self._app_secret = app_secret
        self._loop = loop
        self._on_message = on_message
        self._on_card_action = on_card_action
        self._name = name or app_id
        self._thread: threading.Thread | None = None
        self._client = None
        self._error: BaseException | None = None
        self._started = threading.Event()

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def error(self) -> BaseException | None:
        return self._error

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run,
            name=f"feishu-ws-{self._name}",
            daemon=True,
        )
        self._thread.start()
        self._started.wait(timeout=5)

    def _run(self) -> None:
        try:
            from lark_oapi import EventDispatcherHandler, LogLevel
            from lark_oapi.ws import Client as LarkWsClient

            handler = (
                EventDispatcherHandler.builder("", "")
                .register_p2_im_message_receive_v1(self._handle_message_event)
                .register_p2_card_action_trigger(self._handle_card_event)
                .build()
            )
            _ignore_unregistered_events(handler)
            self._client = LarkWsClient(
                self._app_id,
                self._app_secret,
                event_handler=handler,
                log_level=LogLevel.WARNING,
                domain=self._domain,
            )
            self._started.set()
            self._client.start()
        except BaseException as exc:  # noqa: BLE001 - 线程退出需记录原因供主循环重建
            self._error = exc
            logger.warning(
                "",
                extra={
                    "event": "feishu_bot_ws_exit",
                    "error": type(exc).__name__,
                },
            )
        finally:
            self._started.set()

    def _handle_message_event(self, data: Any) -> None:
        try:
            payload = extract_message_payload(data)
            asyncio.run_coroutine_threadsafe(self._on_message(payload), self._loop)
        except Exception:  # noqa: BLE001 - 回调内异常不能拖垮长连接
            logger.exception("", extra={"event": "feishu_bot_ws_message_dispatch_failed"})
        return None

    def _handle_card_event(self, data: Any):
        from lark_oapi.event.callback.model.p2_card_action_trigger import (
            P2CardActionTriggerResponse,
        )

        try:
            payload = extract_card_payload(data)
            asyncio.run_coroutine_threadsafe(self._on_card_action(payload), self._loop)
            return P2CardActionTriggerResponse(
                {"toast": {"type": "info", "content": "已收到，正在处理…"}}
            )
        except Exception:  # noqa: BLE001
            logger.exception("", extra={"event": "feishu_bot_ws_card_dispatch_failed"})
            return P2CardActionTriggerResponse(
                {"toast": {"type": "error", "content": "处理失败，请稍后重试"}}
            )

    def stop(self, timeout: float = 5.0) -> None:
        thread = self._thread
        if thread is None:
            return
        client = self._client
        try:
            import lark_oapi.ws.client as lark_ws_module

            lark_loop = lark_ws_module.loop

            def _shutdown() -> None:
                for task in asyncio.all_tasks(lark_loop):
                    task.cancel()
                if client is not None:
                    lark_loop.create_task(client._disconnect())

            lark_loop.call_soon_threadsafe(_shutdown)
        except Exception:  # noqa: BLE001 - 线程尚未启动或模块未加载
            logger.warning("", extra={"event": "feishu_bot_ws_stop_signal_failed"})
        thread.join(timeout=timeout)
        if thread.is_alive():
            logger.warning("", extra={"event": "feishu_bot_ws_stop_timeout"})
        self._thread = None
        self._client = None
