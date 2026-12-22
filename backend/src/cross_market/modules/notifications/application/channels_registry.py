"""多实例通知渠道注册表：支持同类型建多个命名渠道、AES-GCM 加密与单渠道独立测试。

每个渠道实例拥有独立 UUID 与独立 AAD（`tick-radar:notification_channel:<id>:v1`），
首次读取时自动将历史 `system_settings` 中的单槽位配置无损迁入 `t_notification_channel`。
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid4, uuid5

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError

from cross_market.modules.notifications.infrastructure.models import NotificationChannel
from cross_market.modules.system.application.channel_settings import (
    DEFAULT_BARK_SERVER,
    DEFAULT_FEISHU_DOMAIN,
    FEISHU_DOMAINS,
    FEISHU_HOSTS,
    FEISHU_RECEIVE_ID_TYPES,
    legacy_channels_migrated,
    mark_legacy_channels_migrated,
)
from cross_market.modules.system.application.channel_settings import (
    load_runtime_configs as load_legacy_runtime_configs,
)
from cross_market.modules.system.application.settings_crypto import (
    decrypt_secret,
    encrypt_secret,
)
from cross_market.shared.exceptions import AppError
from cross_market.shared.identifiers import new_id

logger = logging.getLogger(__name__)

ChannelInstanceType = Literal["FEISHU", "FEISHU_APP", "FEISHU_BOT", "EMAIL", "TELEGRAM", "BARK"]
# 交互机器人只负责长连接接收消息与卡片回调，不能作为通知推送目标写入发件箱。
PUSH_CHANNEL_TYPES = frozenset({"FEISHU", "FEISHU_APP", "EMAIL", "TELEGRAM", "BARK"})
MAX_CHANNELS = 50
_LEGACY_MIGRATED_MARKER = "__legacy_migrated__"
_EMAIL_RE = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$")


def _aad(channel_id: str) -> bytes:
    return f"tick-radar:notification_channel:{channel_id}:v1".encode()


def _invalid(message: str) -> AppError:
    return AppError(422, "CHANNEL_CONFIG_INVALID", message)


class NotificationChannelInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    channel_type: ChannelInstanceType
    enabled: bool = True
    is_default: bool = True

    # 飞书群自定义机器人
    webhook_url: str = Field(default="", max_length=2000)
    secret: SecretStr = SecretStr("")
    clear_secret: bool = False

    # 飞书应用机器人
    feishu_domain: str = Field(default=DEFAULT_FEISHU_DOMAIN, max_length=64)
    app_id: str = Field(default="", max_length=128)
    app_secret: SecretStr = SecretStr("")
    receive_id_type: str = Field(default="open_id", max_length=16)
    receive_id: str = Field(default="", max_length=128)

    # SMTP 邮件
    host: str = Field(default="", max_length=255)
    port: int = Field(default=587, ge=1, le=65535)
    security: Literal["starttls", "ssl"] = "starttls"
    username: str = Field(default="", max_length=255)
    password: SecretStr = SecretStr("")
    clear_password: bool = False
    from_address: str = Field(default="", max_length=255)
    to_addresses: str = Field(default="", max_length=1000)

    # Bark
    server_url: str = Field(default=DEFAULT_BARK_SERVER, max_length=2000)
    device_key: SecretStr = SecretStr("")
    clear_device_key: bool = False

    # Telegram
    bot_token: SecretStr = SecretStr("")
    chat_id: str = Field(default="", max_length=128)
    proxy_url: SecretStr = SecretStr("")
    clear_proxy: bool = False

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("渠道名称不能为空")
        return cleaned


class NotificationChannelItem(BaseModel):
    id: str
    name: str
    channel_type: ChannelInstanceType
    enabled: bool
    is_default: bool
    summary: str = ""

    # 非敏感展示字段（凭据仅返回是否已配置）
    webhook_url_configured: bool = False
    secret_configured: bool = False
    feishu_domain: str = DEFAULT_FEISHU_DOMAIN
    app_id: str = ""
    app_secret_configured: bool = False
    receive_id_type: str = "open_id"
    receive_id: str = ""
    host: str = ""
    port: int = 587
    security: Literal["starttls", "ssl"] = "starttls"
    username: str = ""
    password_configured: bool = False
    from_address: str = ""
    to_addresses: str = ""
    server_url: str = DEFAULT_BARK_SERVER
    device_key_configured: bool = False
    chat_id: str = ""
    bot_token_configured: bool = False
    proxy_configured: bool = False

    created_at: AwareDatetime
    updated_at: AwareDatetime


class NotificationChannelListResponse(BaseModel):
    items: list[NotificationChannelItem]


class NotificationChannelTestResponse(BaseModel):
    channel_id: str
    channel_name: str
    channel_type: ChannelInstanceType
    event_id: str
    outbox_id: str


def _validate_feishu_webhook(url_value: str) -> str:
    try:
        parsed = urlsplit(url_value)
        port = parsed.port
    except ValueError as exc:
        raise _invalid("飞书 Webhook 地址格式无效") from exc
    if (
        parsed.scheme != "https"
        or parsed.hostname not in FEISHU_HOSTS
        or port not in (None, 443)
        or parsed.username
        or not parsed.path.startswith("/open-apis/bot/v2/hook/")
    ):
        raise _invalid("飞书 Webhook 必须是官方域名下的 HTTPS 自定义机器人地址")
    return url_value


def _validate_feishu_app(
    domain: str, app_id: str, app_secret: str, receive_id_type: str, receive_id: str
) -> None:
    if domain not in FEISHU_DOMAINS:
        raise _invalid("飞书应用机器人域名仅支持 open.feishu.cn 或 open.larksuite.com")
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,64}", app_id):
        raise _invalid("飞书 App ID 格式无效（通常以 cli_ 开头）")
    if not app_secret or len(app_secret) < 8:
        raise _invalid("飞书 App Secret 不能为空")
    if receive_id_type not in FEISHU_RECEIVE_ID_TYPES:
        raise _invalid("接收者 ID 类型仅支持 open_id / chat_id / user_id / email / union_id")
    if not receive_id or any(ch.isspace() for ch in receive_id):
        raise _invalid("接收者 ID 不能为空且不能包含空白字符")
    if receive_id_type == "email" and "@" not in receive_id:
        raise _invalid("接收者 ID 类型为 email 时必须填写有效邮箱地址")


def _validate_feishu_bot(domain: str, app_id: str, app_secret: str) -> None:
    """交互机器人只需长连接凭据，不需要 receive_id（回复走 message_id）。"""
    if domain not in FEISHU_DOMAINS:
        raise _invalid("飞书交互机器人域名仅支持 open.feishu.cn 或 open.larksuite.com")
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,64}", app_id):
        raise _invalid("飞书 App ID 格式无效（通常以 cli_ 开头）")
    if not app_secret or len(app_secret) < 8:
        raise _invalid("飞书 App Secret 不能为空")


def _validate_email(host: str, from_address: str, to_addresses: str) -> list[str]:
    if not host or any(ch.isspace() for ch in host):
        raise _invalid("SMTP 主机地址不能为空")
    if not _EMAIL_RE.fullmatch(from_address):
        raise _invalid("发件人邮箱格式无效")
    recipients = [part.strip() for part in to_addresses.split(",") if part.strip()]
    if not recipients or len(recipients) > 10:
        raise _invalid("收件人邮箱须填写 1 至 10 个，以英文逗号分隔")
    if any(not _EMAIL_RE.fullmatch(addr) for addr in recipients):
        raise _invalid("存在格式无效的收件人邮箱")
    return recipients


def _validate_bark(server_url: str, device_key: str) -> str:
    try:
        parsed = urlsplit(server_url)
        _ = parsed.port
    except ValueError as exc:
        raise _invalid("Bark 服务地址格式无效") from exc
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.query:
        raise _invalid("Bark 服务地址必须是不含凭据和查询参数的 HTTPS 地址")
    if not device_key or any(ch.isspace() for ch in device_key):
        raise _invalid("Bark 设备密钥不能为空且不能包含空白字符")
    return server_url.rstrip("/")


def _validate_telegram(bot_token: str, chat_id: str, proxy_url: str) -> None:
    if not bot_token or not chat_id:
        raise _invalid("Telegram 的 Bot Token 与 Chat ID 必须同时配置")
    if not re.fullmatch(r"[0-9]{3,20}:[A-Za-z0-9_-]{20,80}", bot_token):
        raise _invalid("Telegram Bot Token 格式无效")
    if not re.fullmatch(r"-?[0-9]{1,20}|@[A-Za-z0-9_]{4,64}", chat_id):
        raise _invalid("Telegram Chat ID 须为数字 ID 或 @频道名")
    if proxy_url:
        try:
            parsed = urlsplit(proxy_url)
            _ = parsed.port
        except ValueError as exc:
            raise _invalid("Telegram 代理地址格式无效") from exc
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise _invalid("Telegram 代理必须是 HTTP 或 HTTPS 代理地址")


def _encode_config(
    channel_id: str,
    channel_type: ChannelInstanceType,
    data: NotificationChannelInput,
    previous: dict | None,
    key_file: str,
) -> dict:
    aad = _aad(channel_id)
    prev = previous or {}
    if channel_type == "FEISHU":
        webhook = data.webhook_url.strip()
        if not webhook and prev.get("webhook_url_ciphertext"):
            webhook = decrypt_secret(key_file, prev["webhook_url_ciphertext"], aad)
        if not webhook:
            raise _invalid("飞书 Webhook 地址不能为空")
        _validate_feishu_webhook(webhook)
        secret = data.secret.get_secret_value()
        if data.clear_secret:
            secret = ""
        elif not secret and prev.get("secret_ciphertext"):
            secret = decrypt_secret(key_file, prev["secret_ciphertext"], aad)
        return {
            "webhook_url_ciphertext": encrypt_secret(key_file, webhook, aad),
            "secret_ciphertext": encrypt_secret(key_file, secret, aad) if secret else "",
        }
    if channel_type == "FEISHU_APP":
        domain = data.feishu_domain.strip().rstrip("/") or DEFAULT_FEISHU_DOMAIN
        app_id = data.app_id.strip() or str(prev.get("app_id") or "")
        app_secret = data.app_secret.get_secret_value().strip()
        if not app_secret and prev.get("app_secret_ciphertext"):
            app_secret = decrypt_secret(key_file, prev["app_secret_ciphertext"], aad)
        receive_id_type = (
            data.receive_id_type.strip() or str(prev.get("receive_id_type") or "open_id")
        )
        receive_id = data.receive_id.strip() or str(prev.get("receive_id") or "")
        _validate_feishu_app(domain, app_id, app_secret, receive_id_type, receive_id)
        return {
            "domain": domain,
            "app_id": app_id,
            "app_secret_ciphertext": encrypt_secret(key_file, app_secret, aad),
            "receive_id_type": receive_id_type,
            "receive_id": receive_id,
        }
    if channel_type == "FEISHU_BOT":
        domain = data.feishu_domain.strip().rstrip("/") or DEFAULT_FEISHU_DOMAIN
        app_id = data.app_id.strip() or str(prev.get("app_id") or "")
        app_secret = data.app_secret.get_secret_value().strip()
        if not app_secret and prev.get("app_secret_ciphertext"):
            app_secret = decrypt_secret(key_file, prev["app_secret_ciphertext"], aad)
        _validate_feishu_bot(domain, app_id, app_secret)
        return {
            "domain": domain,
            "app_id": app_id,
            "app_secret_ciphertext": encrypt_secret(key_file, app_secret, aad),
        }
    if channel_type == "EMAIL":
        host = data.host.strip()
        from_address = data.from_address.strip()
        recipients = _validate_email(host, from_address, data.to_addresses)
        username = data.username.strip()
        password = data.password.get_secret_value()
        if data.clear_password:
            password = ""
        elif not password and prev.get("password_ciphertext"):
            password = decrypt_secret(key_file, prev["password_ciphertext"], aad)
        return {
            "host": host,
            "port": data.port,
            "security": data.security,
            "username": username,
            "password_ciphertext": encrypt_secret(key_file, password, aad) if password else "",
            "from_address": from_address,
            "to_addresses": ", ".join(recipients),
        }
    if channel_type == "BARK":
        server_url = data.server_url.strip() or DEFAULT_BARK_SERVER
        device_key = data.device_key.get_secret_value().strip()
        if data.clear_device_key:
            device_key = ""
        elif not device_key and prev.get("device_key_ciphertext"):
            device_key = decrypt_secret(key_file, prev["device_key_ciphertext"], aad)
        server_url = _validate_bark(server_url, device_key)
        return {
            "server_url": server_url,
            "device_key_ciphertext": encrypt_secret(key_file, device_key, aad),
        }
    # TELEGRAM
    bot_token = data.bot_token.get_secret_value().strip()
    if not bot_token and prev.get("bot_token_ciphertext"):
        bot_token = decrypt_secret(key_file, prev["bot_token_ciphertext"], aad)
    chat_id = data.chat_id.strip()
    proxy_url = data.proxy_url.get_secret_value().strip()
    if data.clear_proxy:
        proxy_url = ""
    elif not proxy_url and prev.get("proxy_url_ciphertext"):
        proxy_url = decrypt_secret(key_file, prev["proxy_url_ciphertext"], aad)
    _validate_telegram(bot_token, chat_id, proxy_url)
    return {
        "chat_id": chat_id,
        "bot_token_ciphertext": encrypt_secret(key_file, bot_token, aad),
        "proxy_url_ciphertext": encrypt_secret(key_file, proxy_url, aad) if proxy_url else "",
    }


def _decrypt_runtime_config(row: NotificationChannel, key_file: str) -> dict | None:
    cfg = row.config if isinstance(row.config, dict) else {}
    aad = _aad(row.id)
    ctype = row.channel_type
    if ctype == "FEISHU" and cfg.get("webhook_url_ciphertext"):
        return {
            "webhook_url": decrypt_secret(key_file, cfg["webhook_url_ciphertext"], aad),
            "secret": (
                decrypt_secret(key_file, cfg["secret_ciphertext"], aad)
                if cfg.get("secret_ciphertext")
                else ""
            ),
        }
    if ctype == "FEISHU_APP" and cfg.get("app_id") and cfg.get("app_secret_ciphertext"):
        return {
            "domain": cfg.get("domain", DEFAULT_FEISHU_DOMAIN),
            "app_id": cfg["app_id"],
            "app_secret": decrypt_secret(key_file, cfg["app_secret_ciphertext"], aad),
            "receive_id_type": cfg.get("receive_id_type", "open_id"),
            "receive_id": cfg.get("receive_id", ""),
        }
    if ctype == "FEISHU_BOT" and cfg.get("app_id") and cfg.get("app_secret_ciphertext"):
        return {
            "domain": cfg.get("domain", DEFAULT_FEISHU_DOMAIN),
            "app_id": cfg["app_id"],
            "app_secret": decrypt_secret(key_file, cfg["app_secret_ciphertext"], aad),
        }
    if ctype == "EMAIL" and cfg.get("host"):
        to_list = [
            addr.strip() for addr in str(cfg.get("to_addresses") or "").split(",") if addr.strip()
        ]
        return {
            "host": cfg["host"],
            "port": int(cfg.get("port") or 587),
            "security": cfg.get("security", "starttls"),
            "username": cfg.get("username", ""),
            "password": (
                decrypt_secret(key_file, cfg["password_ciphertext"], aad)
                if cfg.get("password_ciphertext")
                else ""
            ),
            "from_address": cfg.get("from_address", ""),
            "to_addresses": to_list,
        }
    if ctype == "BARK" and cfg.get("device_key_ciphertext"):
        return {
            "server_url": cfg.get("server_url", DEFAULT_BARK_SERVER),
            "device_key": decrypt_secret(key_file, cfg["device_key_ciphertext"], aad),
        }
    if ctype == "TELEGRAM" and cfg.get("bot_token_ciphertext"):
        return {
            "bot_token": decrypt_secret(key_file, cfg["bot_token_ciphertext"], aad),
            "chat_id": cfg.get("chat_id", ""),
            "proxy_url": (
                decrypt_secret(key_file, cfg["proxy_url_ciphertext"], aad)
                if cfg.get("proxy_url_ciphertext")
                else ""
            ),
        }
    return None


def serialize_channel(row: NotificationChannel) -> NotificationChannelItem:
    cfg = row.config if isinstance(row.config, dict) else {}
    ctype = row.channel_type
    summary = ""
    if ctype == "FEISHU":
        summary = "群 Webhook" + (" · 已加签" if cfg.get("secret_ciphertext") else "")
    elif ctype == "FEISHU_APP":
        rid_type = cfg.get("receive_id_type", "open_id")
        summary = f"{cfg.get('app_id', '')} → {rid_type}:{cfg.get('receive_id', '')}"
    elif ctype == "FEISHU_BOT":
        summary = f"{cfg.get('app_id', '')} · 长连接交互机器人"
    elif ctype == "EMAIL":
        summary = f"{cfg.get('host', '')}:{cfg.get('port', 587)} → {cfg.get('to_addresses', '')}"
    elif ctype == "BARK":
        summary = str(cfg.get("server_url") or DEFAULT_BARK_SERVER)
    elif ctype == "TELEGRAM":
        summary = f"Chat {cfg.get('chat_id', '')}" + (
            " · 代理" if cfg.get("proxy_url_ciphertext") else ""
        )

    return NotificationChannelItem(
        id=row.id,
        name=row.name,
        channel_type=ctype,  # type: ignore[arg-type]
        enabled=row.enabled,
        is_default=row.is_default,
        summary=summary,
        webhook_url_configured=bool(cfg.get("webhook_url_ciphertext")),
        secret_configured=bool(cfg.get("secret_ciphertext")),
        feishu_domain=str(cfg.get("domain") or DEFAULT_FEISHU_DOMAIN),
        app_id=str(cfg.get("app_id") or ""),
        app_secret_configured=bool(cfg.get("app_secret_ciphertext")),
        receive_id_type=str(cfg.get("receive_id_type") or "open_id"),
        receive_id=str(cfg.get("receive_id") or ""),
        host=str(cfg.get("host") or ""),
        port=int(cfg.get("port") or 587),
        security=cfg.get("security", "starttls"),
        username=str(cfg.get("username") or ""),
        password_configured=bool(cfg.get("password_ciphertext")),
        from_address=str(cfg.get("from_address") or ""),
        to_addresses=str(cfg.get("to_addresses") or ""),
        server_url=str(cfg.get("server_url") or DEFAULT_BARK_SERVER),
        device_key_configured=bool(cfg.get("device_key_ciphertext")),
        chat_id=str(cfg.get("chat_id") or ""),
        bot_token_configured=bool(cfg.get("bot_token_ciphertext")),
        proxy_configured=bool(cfg.get("proxy_url_ciphertext")),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def bootstrap_legacy_channels(session, key_file: str) -> None:
    """首次访问且未迁移时，以确定性 UUID5 原子将旧单槽位渠道无损迁入 t_notification_channel。"""
    if not key_file:
        return
    try:
        if await legacy_channels_migrated(session):
            return
        existing_count = await session.scalar(
            select(func.count()).select_from(NotificationChannel)
        )
    except (OperationalError, ProgrammingError):
        return
    if existing_count:
        try:
            async with session.begin_nested():
                await mark_legacy_channels_migrated(session)
        except IntegrityError:
            pass
        return
    legacy = await load_legacy_runtime_configs(session, key_file)
    if not legacy:
        return
    now = datetime.now(UTC)
    default_names = {
        "EMAIL": "默认邮箱（已自动迁移）",
        "FEISHU": "默认飞书群机器人",
        "FEISHU_APP": "默认飞书应用机器人",
        "BARK": "默认 Bark 推送",
        "TELEGRAM": "默认 Telegram Bot",
    }
    for ctype, cfg in legacy.items():
        if ctype not in default_names:
            continue
        # 确定性主键：并发协程同时首次启动时由主键唯一约束兜底，绝不产生重复渠道行。
        cid = str(uuid5(NAMESPACE_URL, f"tickradar:legacy-channel:{ctype}"))
        aad = _aad(cid)
        encoded: dict = {}
        try:
            if ctype == "EMAIL":
                encoded = {
                    "host": cfg["host"],
                    "port": int(cfg["port"]),
                    "security": cfg["security"],
                    "username": cfg.get("username", ""),
                    "password_ciphertext": (
                        encrypt_secret(key_file, cfg["password"], aad)
                        if cfg.get("password")
                        else ""
                    ),
                    "from_address": cfg["from_address"],
                    "to_addresses": ", ".join(cfg.get("to_addresses") or []),
                }
            elif ctype == "FEISHU":
                encoded = {
                    "webhook_url_ciphertext": encrypt_secret(key_file, cfg["webhook_url"], aad),
                    "secret_ciphertext": (
                        encrypt_secret(key_file, cfg["secret"], aad) if cfg.get("secret") else ""
                    ),
                }
            elif ctype == "FEISHU_APP":
                encoded = {
                    "domain": cfg.get("domain", DEFAULT_FEISHU_DOMAIN),
                    "app_id": cfg["app_id"],
                    "app_secret_ciphertext": encrypt_secret(key_file, cfg["app_secret"], aad),
                    "receive_id_type": cfg.get("receive_id_type", "open_id"),
                    "receive_id": cfg.get("receive_id", ""),
                }
            elif ctype == "BARK":
                encoded = {
                    "server_url": cfg.get("server_url", DEFAULT_BARK_SERVER),
                    "device_key_ciphertext": encrypt_secret(key_file, cfg["device_key"], aad),
                }
            elif ctype == "TELEGRAM":
                encoded = {
                    "chat_id": cfg.get("chat_id", ""),
                    "bot_token_ciphertext": encrypt_secret(key_file, cfg["bot_token"], aad),
                    "proxy_url_ciphertext": (
                        encrypt_secret(key_file, cfg["proxy_url"], aad)
                        if cfg.get("proxy_url")
                        else ""
                    ),
                }
        except Exception:  # noqa: BLE001
            continue
        try:
            async with session.begin_nested():
                session.add(
                    NotificationChannel(
                        id=cid,
                        name=default_names[ctype],
                        channel_type=ctype,
                        enabled=True,
                        is_default=True,
                        config=encoded,
                        created_at=now,
                        updated_at=now,
                    )
                )
                await session.flush()
        except IntegrityError:
            continue
    try:
        async with session.begin_nested():
            await mark_legacy_channels_migrated(session)
    except IntegrityError:
        pass


async def list_channels(session, key_file: str) -> NotificationChannelListResponse:
    await bootstrap_legacy_channels(session, key_file)
    rows = list(
        await session.scalars(
            select(NotificationChannel).order_by(
                NotificationChannel.created_at, NotificationChannel.id
            )
        )
    )
    return NotificationChannelListResponse(items=[serialize_channel(row) for row in rows])


async def get_channel(session, channel_id: str) -> NotificationChannel:
    row = await session.get(NotificationChannel, channel_id)
    if row is None:
        raise AppError(404, "NOTIFICATION_CHANNEL_NOT_FOUND", "通知渠道不存在")
    return row


async def create_channel(
    session, key_file: str, data: NotificationChannelInput
) -> NotificationChannelItem:
    await bootstrap_legacy_channels(session, key_file)
    count = await session.scalar(select(func.count()).select_from(NotificationChannel)) or 0
    if count >= MAX_CHANNELS:
        raise _invalid(f"最多可创建 {MAX_CHANNELS} 个通知渠道")
    cid = new_id()
    encoded = _encode_config(cid, data.channel_type, data, None, key_file)
    now = datetime.now(UTC)
    row = NotificationChannel(
        id=cid,
        name=data.name,
        channel_type=data.channel_type,
        enabled=data.enabled,
        is_default=data.is_default,
        config=encoded,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    await session.flush()
    return serialize_channel(row)


async def update_channel(
    session, key_file: str, channel_id: str, data: NotificationChannelInput
) -> NotificationChannelItem:
    row = await get_channel(session, channel_id)
    if row.channel_type != data.channel_type:
        raise _invalid("不支持修改已有渠道的类型，请新建另一个渠道")
    encoded = _encode_config(row.id, data.channel_type, data, row.config, key_file)
    row.name = data.name
    row.enabled = data.enabled
    row.is_default = data.is_default
    row.config = encoded
    row.updated_at = datetime.now(UTC)
    await session.flush()
    return serialize_channel(row)


async def delete_channel(session, channel_id: str) -> None:
    row = await get_channel(session, channel_id)
    from cross_market.modules.alerts.application.schedules import count_schedules_using_channel
    from cross_market.modules.alerts.application.service import count_rules_using_channel
    from cross_market.modules.system.application.trend_digest_settings import (
        count_digests_using_channel,
    )

    rules_ref = await count_rules_using_channel(session, channel_id)
    sched_ref = await count_schedules_using_channel(session, channel_id)
    digest_ref = await count_digests_using_channel(session, channel_id)
    total_ref = rules_ref + sched_ref + digest_ref
    if total_ref > 0:
        raise AppError(
            409,
            "NOTIFICATION_CHANNEL_IN_USE",
            f"该渠道正被 {total_ref} 条规则引用"
            f"（预警 {rules_ref} / 尾盘 {sched_ref} / 趋势播报 {digest_ref}），"
            "请先解除绑定或改为停用",
        )
    await session.delete(row)
    await session.flush()


async def test_channel(session, channel_id: str) -> NotificationChannelTestResponse:
    from cross_market.modules.notifications.application.service import enqueue_single_channel

    row = await get_channel(session, channel_id)
    if row.channel_type == "FEISHU_BOT":
        raise AppError(
            422,
            "NOTIFICATION_CHANNEL_TEST_UNSUPPORTED",
            "飞书交互机器人不支持推送测试，请直接在飞书中与机器人对话验证",
        )
    if not row.enabled:
        raise AppError(422, "NOTIFICATION_CHANNEL_DISABLED", "该通知渠道已停用，请先启用后再测试")
    event_id = str(uuid4())
    title = f"通知渠道测试：{row.name}"
    body = f"这是一条发往「{row.name}」的单渠道投递测试，不代表行情触发。"
    payload: dict = {"kind": "CHANNEL_TEST", "channel_id": row.id, "channel_name": row.name}
    if row.channel_type in ("FEISHU", "FEISHU_APP"):
        payload["feishu_card"] = {
            "config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": title}, "template": "blue"},
            "elements": [
                {
                    "tag": "div",
                    "text": {
                        "tag": "lark_md",
                        "content": f"**目标渠道**：{row.name}\n\n{body}",
                    },
                }
            ],
        }
    outbox_id = await enqueue_single_channel(
        session,
        event_id,
        title,
        body,
        payload,
        channel=row.channel_type,
        channel_id=row.id,
        channel_name=row.name,
    )
    return NotificationChannelTestResponse(
        channel_id=row.id,
        channel_name=row.name,
        channel_type=row.channel_type,  # type: ignore[arg-type]
        event_id=event_id,
        outbox_id=outbox_id,
    )


async def validate_channel_ids(session, channel_ids: list[str] | None) -> list[str] | None:
    if channel_ids is None:
        return None
    unique = list(dict.fromkeys(cid.strip() for cid in channel_ids if cid and cid.strip()))
    if not unique:
        return []
    found = {
        row.id: row.channel_type
        for row in await session.scalars(
            select(NotificationChannel).where(NotificationChannel.id.in_(unique))
        )
    }
    missing = [cid for cid in unique if cid not in found]
    if missing:
        raise AppError(422, "NOTIFICATION_CHANNEL_NOT_FOUND", "存在无效或已删除的通知渠道 ID")
    interactive = [cid for cid in unique if found[cid] not in PUSH_CHANNEL_TYPES]
    if interactive:
        raise AppError(
            422,
            "NOTIFICATION_CHANNEL_NOT_PUSHABLE",
            "飞书交互机器人仅用于对话交互，不能作为通知推送渠道",
        )
    return unique


async def resolve_enabled_targets(
    session, channel_ids: list[str]
) -> list[tuple[str, str, str]]:
    """按给定 channel_ids 返回当前启用中的 (channel_type, channel_id, channel_name) 列表。"""
    if not channel_ids:
        return []
    rows = list(
        await session.scalars(
            select(NotificationChannel).where(
                NotificationChannel.id.in_(channel_ids),
                NotificationChannel.enabled.is_(True),
                NotificationChannel.channel_type.in_(PUSH_CHANNEL_TYPES),
            )
        )
    )
    by_id = {row.id: row for row in rows}
    return [
        (by_id[cid].channel_type, by_id[cid].id, by_id[cid].name)
        for cid in channel_ids
        if cid in by_id
    ]


async def load_runtime_channel_registry(
    session, key_file: str
) -> tuple[dict[str, dict], dict[str, tuple[str, dict]], list[tuple[str, str, str]]]:
    """返回 (按类型兼容配置, 按实例ID配置, 默认启用实例列表)。

    兼容未创建 `t_notification_channel` 表的隔离单测环境。
    """
    by_type: dict[str, dict] = {}
    by_id: dict[str, tuple[str, dict]] = {}
    default_targets: list[tuple[str, str, str]] = []
    has_table = True
    try:
        await bootstrap_legacy_channels(session, key_file)
        rows = list(
            await session.scalars(
                select(NotificationChannel)
                .where(NotificationChannel.enabled.is_(True))
                .order_by(NotificationChannel.created_at, NotificationChannel.id)
            )
        )
    except (OperationalError, ProgrammingError):
        has_table = False
        rows = []

    for row in rows:
        # 交互机器人不是推送渠道：不进入发送器注册表，避免被派发或当作默认目标。
        if row.channel_type not in PUSH_CHANNEL_TYPES:
            continue
        try:
            cfg = _decrypt_runtime_config(row, key_file)
        except Exception:  # noqa: BLE001
            logger.warning(
                "", extra={"event": "notification_channel_decrypt_failed", "channel_id": row.id}
            )
            continue
        if cfg is None:
            continue
        by_id[row.id] = (row.channel_type, cfg)
        by_type.setdefault(row.channel_type, cfg)
        if row.is_default:
            default_targets.append((row.channel_type, row.id, row.name))

    # 兼容尚未迁移或独立测试直接写 system_settings 的场景
    if not has_table or not rows:
        legacy = await load_legacy_runtime_configs(session, key_file)
        for ctype, cfg in legacy.items():
            by_type.setdefault(ctype, cfg)

    return by_type, by_id, default_targets


async def load_feishu_bot_channels(session, key_file: str) -> list[dict]:
    """返回启用中的飞书交互机器人配置（按创建时间排序），供长连接服务轮询。

    只返回 `FEISHU_BOT` 类型的渠道；解密失败的单条跳过，不影响其它渠道。
    """
    try:
        rows = list(
            await session.scalars(
                select(NotificationChannel)
                .where(
                    NotificationChannel.channel_type == "FEISHU_BOT",
                    NotificationChannel.enabled.is_(True),
                )
                .order_by(NotificationChannel.created_at, NotificationChannel.id)
            )
        )
    except (OperationalError, ProgrammingError):
        return []
    result: list[dict] = []
    for row in rows:
        try:
            cfg = _decrypt_runtime_config(row, key_file)
        except Exception:  # noqa: BLE001
            logger.warning(
                "", extra={"event": "feishu_bot_channel_decrypt_failed", "channel_id": row.id}
            )
            continue
        if not cfg:
            continue
        result.append({"channel_id": row.id, "name": row.name, **cfg})
    return result
