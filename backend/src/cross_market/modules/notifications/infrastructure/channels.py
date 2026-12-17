"""外部通知渠道适配：只负责把一条消息发往渠道，不做去重、重试或幂等。

错误只暴露固定格式的代码，不包含地址、凭据或渠道返回的原文。
"""

import asyncio
import base64
import hashlib
import hmac
import json
import smtplib
import ssl
import time
from contextlib import AsyncExitStack
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

import httpx

CHANNELS = ("FEISHU", "BARK", "TELEGRAM", "EMAIL")
MAX_RESPONSE_BYTES = 65_536
TIMEOUT = httpx.Timeout(4, connect=2)
# 单次发送的总时限，须小于 Worker 单轮 10 秒上限：否则整轮被取消、事务回滚，
# 这次尝试不会被记录，慢渠道会无退避地反复重发。
SEND_DEADLINE_SECONDS = 8


class ChannelError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code[:160]


def render(title: str, body: str, payload: dict) -> str:
    """纯文本消息：标题、正文，以及事件载荷中已知的证券和观察值。"""
    lines = [title, body]
    symbol, value = payload.get("symbol"), payload.get("value")
    if isinstance(symbol, str) and symbol:
        lines.append(f"证券：{symbol}")
    if isinstance(value, str) and value:
        lines.append(f"观察值：{value}")
    return "\n".join(lines)[:3500]


def feishu_sign(secret: str, timestamp: int) -> str:
    # 飞书自定义机器人签名：以“时间戳\n密钥”为 HMAC 密钥，对空消息做 SHA-256。
    key = f"{timestamp}\n{secret}".encode()
    return base64.b64encode(hmac.new(key, digestmod=hashlib.sha256).digest()).decode()


def _code(value) -> str:
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else "UNKNOWN"


class ChannelSender:
    """持有渠道专用 HTTP 客户端；代理只作用于 Telegram，其余渠道始终直连。"""

    def __init__(self, settings, *, transport=None, clock=time.time):
        self.settings = settings
        self.clock = clock
        self._transport = transport
        self._stack = AsyncExitStack()
        self._direct = self._telegram = None
        self.email_config: dict | None = None

    async def __aenter__(self):
        options = dict(timeout=TIMEOUT, follow_redirects=False, trust_env=False)
        self._direct = await self._stack.enter_async_context(
            httpx.AsyncClient(transport=self._transport, **options)
        )
        proxy = self.settings.notify_telegram_proxy_url.get_secret_value()
        self._telegram = self._direct
        if proxy and self._transport is None:
            self._telegram = await self._stack.enter_async_context(
                httpx.AsyncClient(proxy=proxy, **options)
            )
        return self

    async def __aexit__(self, *exc_info):
        await self._stack.aclose()

    async def _post(self, client, channel: str, url: str, body: dict) -> dict:
        try:
            async with client.stream("POST", url, json=body) as response:
                raw = b""
                async for chunk in response.aiter_bytes():
                    raw += chunk
                    if len(raw) > MAX_RESPONSE_BYTES:
                        raise ChannelError(f"{channel}_RESPONSE_TOO_LARGE")
                status = response.status_code
        except httpx.TimeoutException as error:
            raise ChannelError("CHANNEL_TIMEOUT") from error
        except httpx.HTTPError as error:
            raise ChannelError("CHANNEL_NETWORK") from error
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError
        except ValueError as error:
            # 响应不是 JSON 对象时只报告状态码。
            raise ChannelError(f"{channel}_HTTP_{status}_BAD_RESPONSE") from error
        data["__status__"] = status
        return data

    async def send(self, channel: str, title: str, body: str, payload: dict) -> None:
        configured = channel in self.settings.notification_channels or (
            channel == "EMAIL" and self.email_config is not None
        )
        if not configured:
            raise ChannelError(f"{channel}_NOT_CONFIGURED")
        text = render(title, body, payload)
        try:
            # httpx 的超时按单次读写计，缓慢滴流的响应可以无限拖长；这里限定总时长。
            async with asyncio.timeout(SEND_DEADLINE_SECONDS):
                await getattr(self, "_send_" + channel.lower())(title, text)
        except TimeoutError as error:
            raise ChannelError("CHANNEL_TIMEOUT") from error

    async def _send_feishu(self, title: str, text: str) -> None:
        message = {"msg_type": "text", "content": {"text": text}}
        secret = self.settings.notify_feishu_secret.get_secret_value()
        if secret:
            timestamp = int(self.clock())
            message |= {"timestamp": str(timestamp), "sign": feishu_sign(secret, timestamp)}
        url = self.settings.notify_feishu_webhook_url.get_secret_value()
        data = await self._post(self._direct, "FEISHU", url, message)
        # 新旧两种成功标记：code == 0 或 StatusCode == 0。
        code = data.get("code", data.get("StatusCode"))
        if data["__status__"] != 200 or code != 0:
            raise ChannelError(f"FEISHU_HTTP_{data['__status__']}_CODE_{_code(code)}")

    async def _send_bark(self, title: str, text: str) -> None:
        # 设备密钥放请求体，不进入地址。
        message = {
            "device_key": self.settings.notify_bark_device_key.get_secret_value(),
            "title": title,
            "body": text.split("\n", 1)[1] if "\n" in text else text,
            "group": "TickRadar",
        }
        url = self.settings.notify_bark_server_url.rstrip("/") + "/push"
        data = await self._post(self._direct, "BARK", url, message)
        if data["__status__"] != 200 or data.get("code") != 200:
            raise ChannelError(f"BARK_HTTP_{data['__status__']}_CODE_{_code(data.get('code'))}")

    async def _send_telegram(self, title: str, text: str) -> None:
        # Bot API 把 Token 放在路径中：该地址不得写入日志、错误或接口响应。
        token = self.settings.notify_telegram_bot_token.get_secret_value()
        message = {
            "chat_id": self.settings.notify_telegram_chat_id,
            "text": text,
            "disable_web_page_preview": True,
        }
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        data = await self._post(self._telegram, "TELEGRAM", url, message)
        if data["__status__"] != 200 or data.get("ok") is not True:
            code = _code(data.get("error_code"))
            raise ChannelError(f"TELEGRAM_HTTP_{data['__status__']}_CODE_{code}")

    async def _send_email(self, title: str, text: str) -> None:
        if self.email_config is None:
            raise ChannelError("EMAIL_NOT_CONFIGURED")
        try:
            await asyncio.to_thread(self._send_email_sync, self.email_config.copy(), title, text)
        except ChannelError:
            raise
        except Exception as error:
            # SMTP 库异常可能带地址、服务器响应或认证信息，统一转换成固定错误码。
            raise ChannelError("EMAIL_SMTP_FAILED") from error

    @staticmethod
    def _send_email_sync(config: dict, title: str, text: str) -> None:
        sender = config["from_address"]
        recipients = config["to_addresses"]
        message = EmailMessage()
        message["Subject"] = title
        message["From"] = sender
        message["To"] = ", ".join(recipients)
        # 网易 163 等 SMTP 会拒收缺少 Date / Message-ID 的邮件（554 DT:SPM）。
        message["Date"] = formatdate(localtime=True)
        message["Message-ID"] = make_msgid(domain=sender.rsplit("@", 1)[-1])
        message.set_content(text)
        username, password = config["username"], config["password"]
        timeout = 4
        if config["security"] == "ssl":
            client = smtplib.SMTP_SSL(
                config["host"],
                config["port"],
                timeout=timeout,
                context=ssl.create_default_context(),
            )
        else:
            client = smtplib.SMTP(config["host"], config["port"], timeout=timeout)
        with client:
            client.ehlo()
            if config["security"] == "starttls":
                client.starttls(context=ssl.create_default_context())
                client.ehlo()
            if username:
                client.login(username, password)
            refused = client.send_message(message, from_addr=sender, to_addrs=recipients)
            if refused:
                raise ChannelError("EMAIL_RECIPIENT_REFUSED")
