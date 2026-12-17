"""管理页面维护的 SMTP 设置；认证密码只以 AES-GCM 密文存储。"""

from __future__ import annotations

import os
import re
import secrets
import tempfile
from email.utils import parseaddr
from pathlib import Path
from typing import Literal

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from sqlalchemy import delete, select

from cross_market.modules.system.infrastructure.models import SystemSetting
from cross_market.shared.exceptions import AppError

SETTING_KEY = "notifications.email"
AAD = b"tick-radar:notifications.email:v1"
KEY_BYTES = 32


class EmailSettingsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str = Field(min_length=1, max_length=253)
    port: int = Field(default=587, ge=1, le=65535)
    security: Literal["starttls", "ssl"] = "starttls"
    username: str = Field(default="", max_length=256)
    password: SecretStr = SecretStr("")
    clear_password: bool = False
    from_address: str = Field(min_length=3, max_length=320)
    to_addresses: str = Field(min_length=3, max_length=2000)

    @model_validator(mode="after")
    def validate_addresses(self):
        if not re.fullmatch(r"[A-Za-z0-9.-]+", self.host):
            raise ValueError("SMTP 主机名格式无效")
        if self.password.get_secret_value() and not self.username.strip():
            raise ValueError("填写 SMTP 密码时必须同时填写用户名")
        # 用户名非空但密码留空时，保存服务会沿用此前保存的密码。
        addresses = [self.from_address, *self.to_addresses.split(",")]
        for address in addresses:
            name, parsed = parseaddr(address.strip())
            if name or parsed != address.strip() or not re.fullmatch(
                r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", parsed
            ):
                raise ValueError("邮件地址格式无效")
        return self


class EmailSettingsResponse(BaseModel):
    configured: bool
    host: str = ""
    port: int = 587
    security: Literal["starttls", "ssl"] = "starttls"
    username: str = ""
    password_configured: bool = False
    from_address: str = ""
    to_addresses: str = ""


def _key(path_value: str) -> bytes:
    path = Path(path_value)
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(path.parent, 0o700)
        # 用同目录临时文件 + 排他硬链接发布，API 与 Worker 并发首次启动也不会读到半个密钥。
        descriptor, temp_name = tempfile.mkstemp(prefix=".settings-key-", dir=path.parent)
        temp = Path(temp_name)
        try:
            os.chmod(temp, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(secrets.token_bytes(KEY_BYTES))
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temp, path)
            except FileExistsError:
                pass
        finally:
            temp.unlink(missing_ok=True)
        raw = path.read_bytes()
    except OSError as error:
        raise AppError(503, "SYSTEM_SETTINGS_KEY_UNAVAILABLE", "系统配置加密密钥不可用") from error
    if len(raw) != KEY_BYTES:
        raise AppError(503, "SYSTEM_SETTINGS_KEY_INVALID", "系统配置加密密钥无效")
    return raw


def _encrypt(path: str, plaintext: str) -> str:
    nonce = secrets.token_bytes(12)
    return AESGCM(_key(path)).encrypt(nonce, plaintext.encode(), AAD).hex() + "." + nonce.hex()


def _decrypt(path: str, value: str) -> str:
    try:
        ciphertext, nonce = value.split(".", 1)
        plaintext = AESGCM(_key(path)).decrypt(
            bytes.fromhex(nonce), bytes.fromhex(ciphertext), AAD
        )
        return plaintext.decode()
    except Exception as error:
        raise AppError(
            503, "SYSTEM_SETTINGS_DECRYPT_FAILED", "邮件配置无法解密，请重新保存配置"
        ) from error


def _record(row) -> dict | None:
    if row is None:
        return None
    value = row.value
    if not isinstance(value, dict):
        raise AppError(503, "SYSTEM_SETTINGS_INVALID", "邮件配置格式无效")
    return value


async def get_email_settings(session, key_file: str, *, include_password: bool = False):
    row = await session.scalar(select(SystemSetting).where(SystemSetting.key == SETTING_KEY))
    value = _record(row)
    if value is None:
        return None
    result = {
        "host": value["host"],
        "port": value["port"],
        "security": value["security"],
        "username": value["username"],
        "from_address": value["from_address"],
        "to_addresses": value["to_addresses"],
        "password_configured": bool(value.get("password_ciphertext")),
    }
    if include_password:
        result["password"] = (
            _decrypt(key_file, value["password_ciphertext"])
            if value.get("password_ciphertext")
            else ""
        )
    return result


async def read_email_settings(session, key_file: str) -> EmailSettingsResponse:
    """读取管理页面展示的 SMTP 配置；不返回密码明文。"""
    value = await get_email_settings(session, key_file)
    return (
        EmailSettingsResponse(configured=True, **value)
        if value
        else EmailSettingsResponse(configured=False)
    )


async def delete_email_settings(session) -> None:
    await session.execute(delete(SystemSetting).where(SystemSetting.key == SETTING_KEY))


async def save_email_settings(session, key_file: str, data: EmailSettingsInput):
    row = await session.scalar(
        select(SystemSetting).where(SystemSetting.key == SETTING_KEY).with_for_update()
    )
    previous = _record(row) or {}
    password = data.password.get_secret_value()
    if not password and not data.clear_password and previous.get("password_ciphertext"):
        password = _decrypt(key_file, previous["password_ciphertext"])
    if bool(data.username.strip()) != bool(password):
        raise AppError(422, "SMTP_AUTH_INVALID", "SMTP 用户名与密码必须同时配置")
    value = {
        "host": data.host.strip(),
        "port": data.port,
        "security": data.security,
        "username": data.username.strip(),
        "from_address": data.from_address.strip(),
        "to_addresses": ",".join(address.strip() for address in data.to_addresses.split(",")),
        "password_ciphertext": _encrypt(key_file, password) if password else "",
    }
    if row is None:
        row = SystemSetting(key=SETTING_KEY, value=value)
        session.add(row)
    else:
        row.value = value
    await session.flush()
    return EmailSettingsResponse(
        configured=True,
        host=value["host"],
        port=value["port"],
        security=value["security"],
        username=value["username"],
        password_configured=bool(value["password_ciphertext"]),
        from_address=value["from_address"],
        to_addresses=value["to_addresses"],
    )
