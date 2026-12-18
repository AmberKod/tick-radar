"""系统设置页维护的 Bitget / 币安只读 API 凭据；凭据只以 AES-GCM 密文存储。

接口响应只返回各项是否已配置，绝不回显明文或密文；Worker 与 API 共用
`system_settings_key_file` 解密。凭据仅用于只读查询持仓、账户摘要与现货余额，
不用于任何下单、撤单、划转或提币接口。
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

BITGET_KEY = "exchange.bitget"
BINANCE_KEY = "exchange.binance"
BITGET_AAD = b"tick-radar:exchange.bitget:v1"
BINANCE_AAD = b"tick-radar:exchange.binance:v1"
BITGET_FIELDS: tuple[tuple[str, int], ...] = (
    ("api_key", 128),
    ("api_secret", 256),
    ("passphrase", 128),
)
# 币安 HMAC Key 只需要 Key 与 Secret，没有 Passphrase。
BINANCE_FIELDS: tuple[tuple[str, int], ...] = (
    ("api_key", 128),
    ("api_secret", 256),
)


class BitgetAccountSettingsInput(BaseModel):
    """三项凭据必须同时可用；留空表示沿用已保存值。"""

    model_config = ConfigDict(extra="forbid")

    api_key: SecretStr = SecretStr("")
    api_secret: SecretStr = SecretStr("")
    passphrase: SecretStr = SecretStr("")


class BinanceAccountSettingsInput(BaseModel):
    """两项凭据必须同时可用；留空表示沿用已保存值。"""

    model_config = ConfigDict(extra="forbid")

    api_key: SecretStr = SecretStr("")
    api_secret: SecretStr = SecretStr("")


class BitgetAccountSettingsResponse(BaseModel):
    venue: Literal["BITGET"] = "BITGET"
    configured: bool = False
    api_key_configured: bool = False
    api_secret_configured: bool = False
    passphrase_configured: bool = False
    read_only_note: str = (
        "仅用于只读查询 USDT 永续持仓与合约账户摘要；系统不会调用下单、撤单、划转或提币接口。"
    )


class BinanceAccountSettingsResponse(BaseModel):
    venue: Literal["BINANCE"] = "BINANCE"
    configured: bool = False
    api_key_configured: bool = False
    api_secret_configured: bool = False
    read_only_note: str = (
        "仅用于只读查询 USDⓈ-M 永续持仓、合约账户摘要与现货余额；"
        "系统不会调用下单、撤单、划转或提币接口。"
    )


def _invalid(code: str, venue_label: str) -> AppError:
    return AppError(
        422, code, f"{venue_label} API 凭据格式无效：不能包含空白或控制字符，且长度超出限制"
    )


def _clean_secret(value: str, max_length: int, code: str, venue_label: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        return ""
    if len(cleaned) > max_length or any(
        ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned
    ):
        raise _invalid(code, venue_label)
    return cleaned


def _record(row, venue_label: str) -> dict | None:
    if row is None:
        return None
    value = row.value
    if not isinstance(value, dict):
        raise AppError(503, "SYSTEM_SETTINGS_INVALID", f"{venue_label} 账户配置格式无效")
    return value


def _flags(value: dict | None, fields: tuple[tuple[str, int], ...]) -> dict[str, bool]:
    if value is None:
        return {f"{field}_configured": False for field, _ in fields}
    return {
        f"{field}_configured": bool(value.get(f"{field}_ciphertext")) for field, _ in fields
    }


async def _row(session, key: str, *, lock: bool = False):
    statement = select(SystemSetting).where(SystemSetting.key == key)
    if lock:
        statement = statement.with_for_update()
    return await session.scalar(statement)


async def _save(
    session,
    key_file: str,
    key: str,
    aad: bytes,
    fields: tuple[tuple[str, int], ...],
    data,
    code: str,
    venue_label: str,
    missing_message: str,
) -> dict:
    row = await _row(session, key, lock=True)
    previous = _record(row, venue_label) or {}
    resolved: dict[str, str] = {}
    for field, max_length in fields:
        raw = getattr(data, field).get_secret_value()
        value = _clean_secret(raw, max_length, code, venue_label)
        if not value and previous.get(f"{field}_ciphertext"):
            value = decrypt_secret(key_file, previous[f"{field}_ciphertext"], aad)
        resolved[field] = value
    if not all(resolved.values()):
        raise AppError(422, code, missing_message)
    stored = {
        f"{field}_ciphertext": encrypt_secret(key_file, resolved[field], aad)
        for field, _ in fields
    }
    if row is None:
        session.add(SystemSetting(key=key, value=stored))
    else:
        row.value = stored
    await session.flush()
    return stored


async def _load(session, key: str, key_file: str, aad: bytes, fields) -> dict[str, str] | None:
    """返回解密后的凭据；未配置或残缺时返回 None。不得写入日志或响应。"""
    venue_label = "Bitget" if key == BITGET_KEY else "币安"
    value = _record(await _row(session, key), venue_label)
    if value is None:
        return None
    credentials: dict[str, str] = {}
    for field, _ in fields:
        ciphertext = value.get(f"{field}_ciphertext")
        if not isinstance(ciphertext, str) or not ciphertext:
            return None
        credentials[field] = decrypt_secret(key_file, ciphertext, aad)
    return credentials


# ---------- Bitget ----------


async def read_bitget_account_settings(session) -> BitgetAccountSettingsResponse:
    value = _record(await _row(session, BITGET_KEY), "Bitget")
    flags = _flags(value, BITGET_FIELDS)
    return BitgetAccountSettingsResponse(configured=all(flags.values()), **flags)


async def save_bitget_account_settings(
    session, key_file: str, data: BitgetAccountSettingsInput
) -> BitgetAccountSettingsResponse:
    stored = await _save(
        session,
        key_file,
        BITGET_KEY,
        BITGET_AAD,
        BITGET_FIELDS,
        data,
        "BITGET_ACCOUNT_CONFIG_INVALID",
        "Bitget",
        "Bitget API Key、Secret 与 Passphrase 必须同时配置",
    )
    return BitgetAccountSettingsResponse(configured=True, **_flags(stored, BITGET_FIELDS))


async def delete_bitget_account_settings(session) -> None:
    await session.execute(delete(SystemSetting).where(SystemSetting.key == BITGET_KEY))


async def load_bitget_credentials(session, key_file: str) -> dict[str, str] | None:
    return await _load(session, BITGET_KEY, key_file, BITGET_AAD, BITGET_FIELDS)


# ---------- 币安 ----------


async def read_binance_account_settings(session) -> BinanceAccountSettingsResponse:
    value = _record(await _row(session, BINANCE_KEY), "币安")
    flags = _flags(value, BINANCE_FIELDS)
    return BinanceAccountSettingsResponse(configured=all(flags.values()), **flags)


async def save_binance_account_settings(
    session, key_file: str, data: BinanceAccountSettingsInput
) -> BinanceAccountSettingsResponse:
    stored = await _save(
        session,
        key_file,
        BINANCE_KEY,
        BINANCE_AAD,
        BINANCE_FIELDS,
        data,
        "BINANCE_ACCOUNT_CONFIG_INVALID",
        "币安",
        "币安 API Key 与 Secret 必须同时配置",
    )
    return BinanceAccountSettingsResponse(configured=True, **_flags(stored, BINANCE_FIELDS))


async def delete_binance_account_settings(session) -> None:
    await session.execute(delete(SystemSetting).where(SystemSetting.key == BINANCE_KEY))


async def load_binance_credentials(session, key_file: str) -> dict[str, str] | None:
    return await _load(session, BINANCE_KEY, key_file, BINANCE_AAD, BINANCE_FIELDS)
