"""系统设置页维护的 Bitget 只读 API 凭据；三项凭据只以 AES-GCM 密文存储。

接口响应只返回各项是否已配置，绝不回显明文或密文；Worker 与 API 共用
`system_settings_key_file` 解密。凭据仅用于只读查询持仓与合约账户摘要。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, SecretStr
from sqlalchemy import delete, select

from cross_market.modules.system.application.settings_crypto import (
    decrypt_secret,
    encrypt_secret,
)
from cross_market.modules.system.infrastructure.models import SystemSetting
from cross_market.shared.exceptions import AppError

KEY = "exchange.bitget"
AAD = b"tick-radar:exchange.bitget:v1"
FIELDS: tuple[tuple[str, int], ...] = (
    ("api_key", 128),
    ("api_secret", 256),
    ("passphrase", 128),
)


class BitgetAccountSettingsInput(BaseModel):
    """三项凭据必须同时可用；留空表示沿用已保存值。"""

    model_config = ConfigDict(extra="forbid")

    api_key: SecretStr = SecretStr("")
    api_secret: SecretStr = SecretStr("")
    passphrase: SecretStr = SecretStr("")


class BitgetAccountSettingsResponse(BaseModel):
    venue: Literal["BITGET"] = "BITGET"
    configured: bool = False
    api_key_configured: bool = False
    api_secret_configured: bool = False
    passphrase_configured: bool = False
    read_only_note: str = (
        "仅用于只读查询 USDT 永续持仓与合约账户摘要；系统不会调用下单、撤单、划转或提币接口。"
    )


def _invalid(message: str) -> AppError:
    return AppError(422, "BITGET_ACCOUNT_CONFIG_INVALID", message)


def _clean_secret(value: str, max_length: int) -> str:
    cleaned = value.strip()
    if not cleaned:
        return ""
    if len(cleaned) > max_length or any(
        ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned
    ):
        raise _invalid("Bitget API 凭据格式无效：不能包含空白或控制字符，且长度超出限制")
    return cleaned


def _record(row) -> dict | None:
    if row is None:
        return None
    value = row.value
    if not isinstance(value, dict):
        raise AppError(503, "SYSTEM_SETTINGS_INVALID", "Bitget 账户配置格式无效")
    return value


def _response(value: dict | None) -> BitgetAccountSettingsResponse:
    if value is None:
        return BitgetAccountSettingsResponse()
    flags = {
        f"{field}_configured": bool(value.get(f"{field}_ciphertext")) for field, _ in FIELDS
    }
    return BitgetAccountSettingsResponse(configured=all(flags.values()), **flags)


async def _row(session, *, lock: bool = False):
    statement = select(SystemSetting).where(SystemSetting.key == KEY)
    if lock:
        statement = statement.with_for_update()
    return await session.scalar(statement)


async def read_bitget_account_settings(session) -> BitgetAccountSettingsResponse:
    return _response(_record(await _row(session)))


async def save_bitget_account_settings(
    session, key_file: str, data: BitgetAccountSettingsInput
) -> BitgetAccountSettingsResponse:
    row = await _row(session, lock=True)
    previous = _record(row) or {}
    resolved: dict[str, str] = {}
    for field, max_length in FIELDS:
        raw = getattr(data, field).get_secret_value()
        value = _clean_secret(raw, max_length)
        if not value and previous.get(f"{field}_ciphertext"):
            value = decrypt_secret(key_file, previous[f"{field}_ciphertext"], AAD)
        resolved[field] = value
    if not all(resolved.values()):
        raise _invalid("Bitget API Key、Secret 与 Passphrase 必须同时配置")
    stored = {
        f"{field}_ciphertext": encrypt_secret(key_file, resolved[field], AAD)
        for field, _ in FIELDS
    }
    if row is None:
        session.add(SystemSetting(key=KEY, value=stored))
    else:
        row.value = stored
    await session.flush()
    return _response(stored)


async def delete_bitget_account_settings(session) -> None:
    await session.execute(delete(SystemSetting).where(SystemSetting.key == KEY))


async def load_bitget_credentials(session, key_file: str) -> dict[str, str] | None:
    """返回解密后的三项凭据；未配置或残缺时返回 None。不得写入日志或响应。"""
    value = _record(await _row(session))
    if value is None:
        return None
    credentials: dict[str, str] = {}
    for field, _ in FIELDS:
        ciphertext = value.get(f"{field}_ciphertext")
        if not isinstance(ciphertext, str) or not ciphertext:
            return None
        credentials[field] = decrypt_secret(key_file, ciphertext, AAD)
    return credentials
