"""管理页面维护的飞书 / Bark / Telegram 通知渠道配置；凭据只以 AES-GCM 密文存储。"""

from __future__ import annotations

import logging
import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import delete, select

from cross_market.modules.system.application.mail_settings import get_email_settings
from cross_market.modules.system.application.settings_crypto import (
    decrypt_secret,
    encrypt_secret,
)
from cross_market.modules.system.infrastructure.models import SystemSetting
from cross_market.shared.exceptions import AppError

ChannelName = Literal["FEISHU", "FEISHU_APP", "BARK", "TELEGRAM"]
CHANNELS: tuple[ChannelName, ...] = ("FEISHU", "FEISHU_APP", "BARK", "TELEGRAM")
FEISHU_HOSTS = frozenset({"open.feishu.cn", "open.larksuite.com"})
FEISHU_DOMAINS = frozenset({"https://open.feishu.cn", "https://open.larksuite.com"})
DEFAULT_FEISHU_DOMAIN = "https://open.feishu.cn"
FEISHU_RECEIVE_ID_TYPES = frozenset({"open_id", "chat_id", "user_id", "email", "union_id"})
DEFAULT_BARK_SERVER = "https://api.day.app"
logger = logging.getLogger(__name__)
LEGACY_MIGRATED_KEY = "notifications.channels_migrated_v1"

KEYS: dict[str, str] = {
    "FEISHU": "notifications.feishu",
    "FEISHU_APP": "notifications.feishu_app",
    "BARK": "notifications.bark",
    "TELEGRAM": "notifications.telegram",
}
AADS: dict[str, bytes] = {
    "FEISHU": b"tick-radar:notifications.feishu:v1",
    "FEISHU_APP": b"tick-radar:notifications.feishu_app:v1",
    "BARK": b"tick-radar:notifications.bark:v1",
    "TELEGRAM": b"tick-radar:notifications.telegram:v1",
}


class ChannelSettingsInput(BaseModel):
    """按渠道填写对应字段；未填写的密钥留空表示沿用已保存值。"""

    model_config = ConfigDict(extra="forbid")

    # 飞书
    webhook_url: str = Field(default="", max_length=2000)
    secret: SecretStr = SecretStr("")
    clear_secret: bool = False
    # 飞书应用机器人（自建应用 OpenAPI）
    feishu_domain: str = Field(default=DEFAULT_FEISHU_DOMAIN, max_length=64)
    app_id: str = Field(default="", max_length=128)
    app_secret: SecretStr = SecretStr("")
    receive_id_type: str = Field(default="open_id", max_length=16)
    receive_id: str = Field(default="", max_length=128)
    # Bark
    server_url: str = Field(default=DEFAULT_BARK_SERVER, max_length=2000)
    device_key: SecretStr = SecretStr("")
    clear_device_key: bool = False
    # Telegram
    bot_token: SecretStr = SecretStr("")
    chat_id: str = Field(default="", max_length=128)
    proxy_url: SecretStr = SecretStr("")
    clear_proxy: bool = False


class ChannelSettingsResponse(BaseModel):
    channel: ChannelName
    configured: bool
    # 飞书
    webhook_url_configured: bool = False
    secret_configured: bool = False
    # 飞书应用机器人
    feishu_domain: str = DEFAULT_FEISHU_DOMAIN
    app_id: str = ""
    app_secret_configured: bool = False
    receive_id_type: str = "open_id"
    receive_id: str = ""
    # Bark
    server_url: str = ""
    device_key_configured: bool = False
    # Telegram
    chat_id: str = ""
    bot_token_configured: bool = False
    proxy_configured: bool = False


class ChannelSettingsList(BaseModel):
    items: list[ChannelSettingsResponse]


def _invalid(message: str) -> AppError:
    return AppError(422, "CHANNEL_CONFIG_INVALID", message)


def _validate_feishu_url(value: str) -> str:
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError as exc:
        raise _invalid("飞书 Webhook 地址格式无效") from exc
    if (
        url.scheme != "https"
        or url.hostname not in FEISHU_HOSTS
        or port not in (None, 443)
        or url.username
        or not url.path.startswith("/open-apis/bot/v2/hook/")
    ):
        raise _invalid("飞书 Webhook 必须是官方域名下的 HTTPS 自定义机器人地址")
    return value


def _validate_feishu_app(
    domain: str,
    app_id: str,
    app_secret: str,
    receive_id_type: str,
    receive_id: str,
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


def _validate_bark_url(value: str) -> str:
    try:
        url = urlsplit(value)
        _ = url.port
    except ValueError as exc:
        raise _invalid("Bark 服务地址格式无效") from exc
    if url.scheme != "https" or not url.hostname or url.username or url.query:
        raise _invalid("Bark 服务地址必须是不含凭据和查询参数的 HTTPS 地址")
    return value.rstrip("/")


def _validate_telegram(token: str, chat_id: str, proxy: str) -> None:
    if not token or not chat_id:
        raise _invalid("Telegram 的 Bot Token 与 Chat ID 必须同时配置")
    if token and not re.fullmatch(r"[0-9]{3,20}:[A-Za-z0-9_-]{20,80}", token):
        raise _invalid("Telegram Bot Token 格式无效")
    if chat_id and not re.fullmatch(r"-?[0-9]{1,20}|@[A-Za-z0-9_]{4,64}", chat_id):
        raise _invalid("Telegram Chat ID 须为数字 ID 或 @频道名")
    if proxy:
        try:
            parsed = urlsplit(proxy)
            _ = parsed.port
        except ValueError as exc:
            raise _invalid("Telegram 代理地址格式无效") from exc
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise _invalid("Telegram 代理必须是 HTTP 或 HTTPS 代理地址")


def _record(row) -> dict | None:
    if row is None:
        return None
    value = row.value
    if not isinstance(value, dict):
        raise AppError(503, "SYSTEM_SETTINGS_INVALID", "渠道配置格式无效")
    return value


def _response(channel: str, value: dict | None) -> ChannelSettingsResponse:
    if value is None:
        defaults = {"channel": channel, "configured": False}
        if channel == "BARK":
            defaults["server_url"] = DEFAULT_BARK_SERVER
        elif channel == "FEISHU_APP":
            defaults["feishu_domain"] = DEFAULT_FEISHU_DOMAIN
            defaults["receive_id_type"] = "open_id"
        return ChannelSettingsResponse(**defaults)
    if channel == "FEISHU":
        return ChannelSettingsResponse(
            channel="FEISHU",
            configured=True,
            webhook_url_configured=bool(value.get("webhook_url_ciphertext")),
            secret_configured=bool(value.get("secret_ciphertext")),
        )
    if channel == "FEISHU_APP":
        return ChannelSettingsResponse(
            channel="FEISHU_APP",
            configured=True,
            feishu_domain=value.get("domain", DEFAULT_FEISHU_DOMAIN),
            app_id=value.get("app_id", ""),
            app_secret_configured=bool(value.get("app_secret_ciphertext")),
            receive_id_type=value.get("receive_id_type", "open_id"),
            receive_id=value.get("receive_id", ""),
        )
    if channel == "BARK":
        return ChannelSettingsResponse(
            channel="BARK",
            configured=True,
            server_url=value.get("server_url", DEFAULT_BARK_SERVER),
            device_key_configured=bool(value.get("device_key_ciphertext")),
        )
    return ChannelSettingsResponse(
        channel="TELEGRAM",
        configured=True,
        chat_id=value.get("chat_id", ""),
        bot_token_configured=bool(value.get("bot_token_ciphertext")),
        proxy_configured=bool(value.get("proxy_url_ciphertext")),
    )


async def _row(session, channel: str, *, lock: bool = False):
    statement = select(SystemSetting).where(SystemSetting.key == KEYS[channel])
    if lock:
        statement = statement.with_for_update()
    return await session.scalar(statement)


async def read_channel_settings(session, key_file: str) -> ChannelSettingsList:
    rows = {
        row.key: row
        for row in await session.scalars(
            select(SystemSetting).where(SystemSetting.key.in_(tuple(KEYS.values())))
        )
    }
    return ChannelSettingsList(
        items=[
            _response(channel, _record(rows.get(KEYS[channel]))) for channel in CHANNELS
        ]
    )


async def read_one_channel_settings(
    session, key_file: str, channel: ChannelName
) -> ChannelSettingsResponse:
    return _response(channel, _record(await _row(session, channel)))


async def delete_channel_settings(session, channel: ChannelName) -> None:
    await session.execute(delete(SystemSetting).where(SystemSetting.key == KEYS[channel]))


async def save_channel_settings(
    session, key_file: str, channel: ChannelName, data: ChannelSettingsInput
) -> ChannelSettingsResponse:
    row = await _row(session, channel, lock=True)
    previous = _record(row) or {}
    aad = AADS[channel]
    if channel == "FEISHU":
        webhook_url = data.webhook_url.strip()
        if not webhook_url and previous.get("webhook_url_ciphertext"):
            webhook_url = decrypt_secret(key_file, previous["webhook_url_ciphertext"], aad)
        if not webhook_url:
            raise _invalid("飞书 Webhook 地址不能为空")
        _validate_feishu_url(webhook_url)
        secret = data.secret.get_secret_value()
        if data.clear_secret:
            secret = ""
        elif not secret and previous.get("secret_ciphertext"):
            secret = decrypt_secret(key_file, previous["secret_ciphertext"], aad)
        value = {
            "webhook_url_ciphertext": encrypt_secret(key_file, webhook_url, aad),
            "secret_ciphertext": encrypt_secret(key_file, secret, aad) if secret else "",
        }
    elif channel == "FEISHU_APP":
        domain = (data.feishu_domain.strip().rstrip("/") or DEFAULT_FEISHU_DOMAIN)
        app_id = data.app_id.strip() or str(previous.get("app_id") or "")
        app_secret = data.app_secret.get_secret_value().strip()
        if not app_secret and previous.get("app_secret_ciphertext"):
            app_secret = decrypt_secret(key_file, previous["app_secret_ciphertext"], aad)
        receive_id_type = (
            data.receive_id_type.strip() or str(previous.get("receive_id_type") or "open_id")
        )
        receive_id = data.receive_id.strip() or str(previous.get("receive_id") or "")
        _validate_feishu_app(domain, app_id, app_secret, receive_id_type, receive_id)
        value = {
            "domain": domain,
            "app_id": app_id,
            "app_secret_ciphertext": encrypt_secret(key_file, app_secret, aad),
            "receive_id_type": receive_id_type,
            "receive_id": receive_id,
        }
    elif channel == "BARK":
        server_url = data.server_url.strip() or DEFAULT_BARK_SERVER
        _validate_bark_url(server_url)
        device_key = data.device_key.get_secret_value()
        if data.clear_device_key:
            device_key = ""
        elif not device_key and previous.get("device_key_ciphertext"):
            device_key = decrypt_secret(key_file, previous["device_key_ciphertext"], aad)
        if not device_key:
            raise _invalid("Bark 设备密钥不能为空")
        value = {
            "server_url": server_url.rstrip("/"),
            "device_key_ciphertext": encrypt_secret(key_file, device_key, aad),
        }
    else:
        bot_token = data.bot_token.get_secret_value()
        if not bot_token and previous.get("bot_token_ciphertext"):
            bot_token = decrypt_secret(key_file, previous["bot_token_ciphertext"], aad)
        chat_id = data.chat_id.strip()
        proxy_url = data.proxy_url.get_secret_value()
        if data.clear_proxy:
            proxy_url = ""
        elif not proxy_url and previous.get("proxy_url_ciphertext"):
            proxy_url = decrypt_secret(key_file, previous["proxy_url_ciphertext"], aad)
        _validate_telegram(bot_token, chat_id, proxy_url)
        value = {
            "chat_id": chat_id,
            "bot_token_ciphertext": encrypt_secret(key_file, bot_token, aad) if bot_token else "",
            "proxy_url_ciphertext": encrypt_secret(key_file, proxy_url, aad) if proxy_url else "",
        }
    if row is None:
        row = SystemSetting(key=KEYS[channel], value=value)
        session.add(row)
    else:
        row.value = value
    await session.flush()
    return _response(channel, value)


async def legacy_channels_migrated(session) -> bool:
    return (
        await session.scalar(
            select(SystemSetting.key).where(SystemSetting.key == LEGACY_MIGRATED_KEY)
        )
        is not None
    )


async def mark_legacy_channels_migrated(session) -> None:
    if await legacy_channels_migrated(session):
        return
    session.add(SystemSetting(key=LEGACY_MIGRATED_KEY, value={"done": True}))
    await session.flush()


async def load_runtime_configs(session, key_file: str) -> dict[str, dict]:
    """Worker 与渠道状态接口共用的运行时配置；含解密后的凭据，不得写入日志或响应。"""
    configs: dict[str, dict] = {}
    # 按渠道独立容错：单个渠道密文损坏或解密失败只跳过该渠道，不拖垮其他健康渠道与站内信。
    try:
        email = await get_email_settings(session, key_file, include_password=True)
        if email:
            email["to_addresses"] = [
                address.strip()
                for address in email["to_addresses"].split(",")
                if address.strip()
            ]
            configs["EMAIL"] = email
    except Exception:  # noqa: BLE001 - 不输出异常原文，避免泄露配置内容
        logger.warning("", extra={"event": "channel_config_load_failed", "channel": "EMAIL"})
    rows = {
        row.key: row
        for row in await session.scalars(
            select(SystemSetting).where(SystemSetting.key.in_(tuple(KEYS.values())))
        )
    }
    try:
        feishu = _record(rows.get(KEYS["FEISHU"]))
        if feishu and feishu.get("webhook_url_ciphertext"):
            configs["FEISHU"] = {
                "webhook_url": decrypt_secret(
                    key_file, feishu["webhook_url_ciphertext"], AADS["FEISHU"]
                ),
                "secret": (
                    decrypt_secret(key_file, feishu["secret_ciphertext"], AADS["FEISHU"])
                    if feishu.get("secret_ciphertext")
                    else ""
                ),
            }
    except Exception:  # noqa: BLE001
        logger.warning("", extra={"event": "channel_config_load_failed", "channel": "FEISHU"})
    try:
        feishu_app = _record(rows.get(KEYS["FEISHU_APP"]))
        if feishu_app and feishu_app.get("app_id") and feishu_app.get("app_secret_ciphertext"):
            configs["FEISHU_APP"] = {
                "domain": feishu_app.get("domain", DEFAULT_FEISHU_DOMAIN),
                "app_id": feishu_app["app_id"],
                "app_secret": decrypt_secret(
                    key_file, feishu_app["app_secret_ciphertext"], AADS["FEISHU_APP"]
                ),
                "receive_id_type": feishu_app.get("receive_id_type", "open_id"),
                "receive_id": feishu_app.get("receive_id", ""),
            }
    except Exception:  # noqa: BLE001
        logger.warning("", extra={"event": "channel_config_load_failed", "channel": "FEISHU_APP"})
    try:
        bark = _record(rows.get(KEYS["BARK"]))
        if bark and bark.get("device_key_ciphertext"):
            configs["BARK"] = {
                "server_url": bark.get("server_url", DEFAULT_BARK_SERVER),
                "device_key": decrypt_secret(
                    key_file, bark["device_key_ciphertext"], AADS["BARK"]
                ),
            }
    except Exception:  # noqa: BLE001
        logger.warning("", extra={"event": "channel_config_load_failed", "channel": "BARK"})
    try:
        telegram = _record(rows.get(KEYS["TELEGRAM"]))
        if telegram and telegram.get("bot_token_ciphertext"):
            configs["TELEGRAM"] = {
                "bot_token": decrypt_secret(
                    key_file, telegram["bot_token_ciphertext"], AADS["TELEGRAM"]
                ),
                "chat_id": telegram.get("chat_id", ""),
                "proxy_url": (
                    decrypt_secret(key_file, telegram["proxy_url_ciphertext"], AADS["TELEGRAM"])
                    if telegram.get("proxy_url_ciphertext")
                    else ""
                ),
            }
    except Exception:  # noqa: BLE001
        logger.warning("", extra={"event": "channel_config_load_failed", "channel": "TELEGRAM"})
    return configs
