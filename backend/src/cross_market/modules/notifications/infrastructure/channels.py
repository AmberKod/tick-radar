"""外部通知渠道适配：只负责把一条消息发往渠道，不做去重、重试或幂等。

错误只暴露固定格式的代码，不包含地址、凭据或渠道返回的原文。
"""

import asyncio
import base64
import copy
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

from cross_market.modules.notifications.infrastructure.kline_image import (
    render_candlestick_png,
)

KLINE_MARKER_PREFIX = "__kline__:"

CHANNELS = ("FEISHU", "FEISHU_APP", "BARK", "TELEGRAM", "EMAIL")
FEISHU_TOKEN_INVALID_CODES = frozenset({99991661, 99991663, 99991668})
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


def render_full(title: str, body: str, payload: dict) -> str:
    """长文本通道（邮件 / Telegram）优先使用 payload.full_text，上限 12000 字符。"""
    full_text = payload.get("full_text")
    if isinstance(full_text, str) and full_text.strip():
        return full_text.strip()[:12000]
    return render(title, body, payload)


def split_telegram_chunks(text: str, limit: int = 3800, max_chunks: int = 4) -> list[str]:
    """按换行边界切分超长消息，避免 Telegram 4096 字符硬限制导致发送失败。"""
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for line in text.splitlines():
        piece = line[:limit]
        extra = len(piece) + (1 if current else 0)
        if current and current_len + extra > limit:
            chunks.append("\n".join(current))
            current = [piece]
            current_len = len(piece)
        else:
            current.append(piece)
            current_len += extra
    if current:
        chunks.append("\n".join(current))
    if len(chunks) > max_chunks:
        chunks = chunks[:max_chunks]
        chunks[-1] = chunks[-1][: max(0, limit - 20)] + "\n…（内容过长已截断）"
    return chunks


def feishu_sign(secret: str, timestamp: int) -> str:
    # 飞书自定义机器人签名：以“时间戳\n密钥”为 HMAC 密钥，对空消息做 SHA-256。
    key = f"{timestamp}\n{secret}".encode()
    return base64.b64encode(hmac.new(key, digestmod=hashlib.sha256).digest()).decode()


def _code(value) -> str:
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else "UNKNOWN"


class ChannelSender:
    """持有渠道专用 HTTP 客户端；代理只作用于 Telegram，其余渠道始终直连。"""

    def __init__(self, settings=None, *, transport=None, clock=time.time):
        self.settings = settings
        self.clock = clock
        self._transport = transport
        self._stack = AsyncExitStack()
        self._direct = None
        # Worker 每轮从系统设置刷新：channel -> 已解密配置字典；空表示未启用。
        self.configs: dict[str, dict] = {}
        # 多实例通知渠道配置：channel_id -> (channel_type, 已解密配置字典)。
        self.channel_configs: dict[str, tuple[str, dict]] = {}
        # 飞书应用机器人 tenant_access_token 缓存：(domain, app_id, secret_hash) -> (token, exp)
        self._feishu_tokens: dict[tuple[str, str, str], tuple[str, float]] = {}

    async def __aenter__(self):
        options = dict(timeout=TIMEOUT, follow_redirects=False, trust_env=False)
        self._direct = await self._stack.enter_async_context(
            httpx.AsyncClient(transport=self._transport, **options)
        )
        return self

    async def __aexit__(self, *exc_info):
        await self._stack.aclose()

    async def _post(
        self,
        client,
        channel: str,
        url: str,
        body: dict,
        *,
        headers: dict[str, str] | None = None,
    ) -> dict:
        try:
            async with client.stream("POST", url, json=body, headers=headers) as response:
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

    async def send(
        self,
        channel: str,
        title: str,
        body: str,
        payload: dict,
        *,
        channel_id: str | None = None,
    ) -> None:
        actual_channel = channel
        config: dict | None = None
        if channel_id:
            entry = self.channel_configs.get(channel_id)
            if entry is None:
                raise ChannelError(f"{channel}_NOT_CONFIGURED")
            actual_channel, config = entry
        else:
            config = self.configs.get(channel)
            if config is None:
                raise ChannelError(f"{channel}_NOT_CONFIGURED")
        text = render(title, body, payload)
        try:
            # httpx 的超时按单次读写计，缓慢滴流的响应可以无限拖长；这里限定总时长。
            async with asyncio.timeout(SEND_DEADLINE_SECONDS):
                await getattr(self, "_send_" + actual_channel.lower())(
                    title, text, payload, config
                )
        except TimeoutError as error:
            raise ChannelError("CHANNEL_TIMEOUT") from error

    async def _send_feishu(self, title: str, text: str, payload: dict, config: dict) -> None:
        card = payload.get("feishu_card")
        if isinstance(card, dict) and card:
            # 自定义机器人 webhook 无法上传图片，占位 K 线图降级为文字说明。
            card = self._strip_feishu_kline_images(card)
            message: dict = {"msg_type": "interactive", "card": card}
        else:
            message = {"msg_type": "text", "content": {"text": text}}
        secret = config.get("secret", "")
        if secret:
            timestamp = int(self.clock())
            message |= {"timestamp": str(timestamp), "sign": feishu_sign(secret, timestamp)}
        data = await self._post(self._direct, "FEISHU", config["webhook_url"], message)
        # 新旧两种成功标记：code == 0 或 StatusCode == 0。
        code = data.get("code", data.get("StatusCode"))
        if data["__status__"] != 200 or code != 0:
            raise ChannelError(f"FEISHU_HTTP_{data['__status__']}_CODE_{_code(code)}")

    async def _feishu_tenant_token(self, config: dict, *, force_refresh: bool = False) -> str:
        domain = str(config.get("domain") or "https://open.feishu.cn").rstrip("/")
        app_id = config["app_id"]
        app_secret = config["app_secret"]
        secret_hash = hashlib.sha256(app_secret.encode()).hexdigest()[:16]
        cache_key = (domain, app_id, secret_hash)
        now = self.clock()
        if not force_refresh:
            cached = self._feishu_tokens.get(cache_key)
            if cached is not None and cached[1] - now > 120:
                return cached[0]
        auth_url = f"{domain}/open-apis/auth/v3/tenant_access_token/internal"
        data = await self._post(
            self._direct,
            "FEISHU_APP_AUTH",
            auth_url,
            {"app_id": app_id, "app_secret": app_secret},
        )
        code = data.get("code")
        token = str(data.get("tenant_access_token") or "").strip()
        if data["__status__"] != 200 or code != 0 or not token:
            raise ChannelError(f"FEISHU_APP_AUTH_HTTP_{data['__status__']}_CODE_{_code(code)}")
        ttl = data.get("expire")
        seconds = (
            int(ttl) if isinstance(ttl, int) and not isinstance(ttl, bool) and ttl > 60 else 7200
        )
        self._feishu_tokens[cache_key] = (token, now + seconds)
        return token

    @staticmethod
    def _iter_card_elements(elements):
        for elem in elements:
            if not isinstance(elem, dict):
                continue
            yield elem
            if isinstance(elem.get("elements"), list):
                yield from ChannelSender._iter_card_elements(elem["elements"])
            if isinstance(elem.get("columns"), list):
                for column in elem["columns"]:
                    if isinstance(column, dict):
                        yield from ChannelSender._iter_card_elements(
                            column.get("elements") or []
                        )

    @staticmethod
    def _card_root_elements(card: dict) -> list | None:
        body = card.get("body")
        if isinstance(body, dict) and isinstance(body.get("elements"), list):
            return body["elements"]
        if isinstance(card.get("elements"), list):
            return card["elements"]
        return None

    @classmethod
    def _strip_feishu_kline_images(cls, card: dict) -> dict:
        """webhook 渠道无法上传图片：把 K 线占位 img 降级为文字说明。"""
        resolved = copy.deepcopy(card)
        elements = cls._card_root_elements(resolved)
        if not elements:
            return resolved
        for elem in list(cls._iter_card_elements(elements)):
            marker = str(elem.get("img_key") or "")
            if elem.get("tag") == "img" and marker.startswith(KLINE_MARKER_PREFIX):
                elem.clear()
                elem.update({"tag": "markdown", "content": "*K线图仅支持飞书应用机器人渠道*"})
        return resolved

    async def _resolve_feishu_kline_images(
        self, card: dict, payload: dict, config: dict
    ) -> dict:
        """渲染 payload 中的 K 线规格并上传飞书，替换卡片里的占位 img_key。"""
        charts = payload.get("feishu_kline_charts")
        if not isinstance(charts, list) or not charts:
            return card
        specs = {
            f"{KLINE_MARKER_PREFIX}{item.get('key')}": item
            for item in charts
            if isinstance(item, dict) and item.get("key")
        }
        if not specs:
            return card
        resolved = copy.deepcopy(card)
        elements = self._card_root_elements(resolved)
        if not elements:
            return resolved
        for elem in list(self._iter_card_elements(elements)):
            marker = str(elem.get("img_key") or "")
            if elem.get("tag") != "img" or marker not in specs:
                continue
            spec = specs[marker]
            try:
                raw_pct = spec.get("change_pct")
                change_pct = float(raw_pct) if isinstance(raw_pct, (int, float)) else None
                png = render_candlestick_png(
                    str(spec.get("symbol") or ""),
                    str(spec.get("interval") or ""),
                    list(spec.get("bars") or []),
                    title=str(spec.get("title") or "") or None,
                    change_pct=change_pct,
                )
                elem["img_key"] = await self._upload_feishu_image(config, png)
            except Exception:  # noqa: BLE001 - 单张 K 线失败不影响整张卡片
                elem.clear()
                elem.update({"tag": "markdown", "content": "*K线图暂不可用*"})
        return resolved

    async def _upload_feishu_image(self, config: dict, png: bytes) -> str:
        """上传消息图片到飞书 IM，返回 image_key（供卡片 img 组件使用）。"""
        domain = str(config.get("domain") or "https://open.feishu.cn").rstrip("/")
        url = f"{domain}/open-apis/im/v1/images"
        for attempt in range(2):
            token = await self._feishu_tenant_token(config, force_refresh=attempt > 0)
            try:
                response = await self._direct.post(
                    url,
                    headers={"Authorization": f"Bearer {token}"},
                    data={"image_type": "message"},
                    files={"image": ("kline.png", png, "image/png")},
                    timeout=httpx.Timeout(10, connect=4),
                )
                data = response.json()
            except (httpx.HTTPError, ValueError) as error:
                raise ChannelError("FEISHU_IMAGE_UPLOAD_FAILED") from error
            status = response.status_code
            code = data.get("code") if isinstance(data, dict) else None
            payload_data = data.get("data") if isinstance(data, dict) else None
            image_key = (
                str(payload_data.get("image_key") or "")
                if isinstance(payload_data, dict)
                else ""
            )
            if status == 200 and code == 0 and image_key:
                return image_key
            if attempt == 0 and (status == 401 or code in FEISHU_TOKEN_INVALID_CODES):
                continue
            raise ChannelError(f"FEISHU_IMAGE_UPLOAD_HTTP_{status}_CODE_{_code(code)}")
        raise ChannelError("FEISHU_IMAGE_UPLOAD_FAILED")

    async def _send_feishu_app(self, title: str, text: str, payload: dict, config: dict) -> None:
        """飞书自建应用机器人（IM v1 API）：支持私聊 open_id / 群 chat_id，支持文本与交互卡片。"""
        domain = str(config.get("domain") or "https://open.feishu.cn").rstrip("/")
        receive_id_type = config.get("receive_id_type", "open_id")
        url = f"{domain}/open-apis/im/v1/messages?receive_id_type={receive_id_type}"
        card = payload.get("feishu_card")
        if isinstance(card, dict) and card:
            card = await self._resolve_feishu_kline_images(card, payload, config)
            msg_type = "interactive"
            content = json.dumps(card, ensure_ascii=False)
        else:
            msg_type = "text"
            content = json.dumps({"text": text}, ensure_ascii=False)
        body = {
            "receive_id": config["receive_id"],
            "msg_type": msg_type,
            "content": content,
        }
        for attempt in range(2):
            token = await self._feishu_tenant_token(config, force_refresh=attempt > 0)
            data = await self._post(
                self._direct,
                "FEISHU_APP",
                url,
                body,
                headers={"Authorization": f"Bearer {token}"},
            )
            code = data.get("code")
            if data["__status__"] == 200 and code == 0:
                return
            if attempt == 0 and (data["__status__"] == 401 or code in FEISHU_TOKEN_INVALID_CODES):
                continue
            raise ChannelError(f"FEISHU_APP_HTTP_{data['__status__']}_CODE_{_code(code)}")

    async def _send_bark(self, title: str, text: str, payload: dict, config: dict) -> None:
        # 设备密钥放请求体，不进入地址。
        message = {
            "device_key": config["device_key"],
            "title": title,
            "body": text.split("\n", 1)[1] if "\n" in text else text,
            "group": "TickRadar",
        }
        url = config["server_url"].rstrip("/") + "/push"
        data = await self._post(self._direct, "BARK", url, message)
        if data["__status__"] != 200 or data.get("code") != 200:
            raise ChannelError(f"BARK_HTTP_{data['__status__']}_CODE_{_code(data.get('code'))}")

    async def _send_telegram(self, title: str, text: str, payload: dict, config: dict) -> None:
        # Bot API 把 Token 放在路径中：该地址不得写入日志、错误或接口响应。
        token = config["bot_token"]
        full_text = render_full(title, text, payload)
        chunks = split_telegram_chunks(full_text)
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        proxy = config.get("proxy_url", "")
        if proxy and self._transport is None:
            options = dict(timeout=TIMEOUT, follow_redirects=False, trust_env=False)
            async with httpx.AsyncClient(proxy=proxy, **options) as client:
                for chunk in chunks:
                    message = {
                        "chat_id": config["chat_id"],
                        "text": chunk,
                        "disable_web_page_preview": True,
                    }
                    data = await self._post(client, "TELEGRAM", url, message)
                    if data["__status__"] != 200 or data.get("ok") is not True:
                        code = _code(data.get("error_code"))
                        raise ChannelError(f"TELEGRAM_HTTP_{data['__status__']}_CODE_{code}")
        else:
            for chunk in chunks:
                message = {
                    "chat_id": config["chat_id"],
                    "text": chunk,
                    "disable_web_page_preview": True,
                }
                data = await self._post(self._direct, "TELEGRAM", url, message)
                if data["__status__"] != 200 or data.get("ok") is not True:
                    code = _code(data.get("error_code"))
                    raise ChannelError(f"TELEGRAM_HTTP_{data['__status__']}_CODE_{code}")

    async def _send_email(self, title: str, text: str, payload: dict, config: dict) -> None:
        full_text = render_full(title, text, payload)
        try:
            await asyncio.to_thread(self._send_email_sync, config.copy(), title, full_text)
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
