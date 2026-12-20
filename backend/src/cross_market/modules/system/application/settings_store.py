"""系统键值配置的 application 层读写入口，供其它模块访问 system_settings。"""

from __future__ import annotations

from sqlalchemy import select

from cross_market.modules.system.infrastructure.models import SystemSetting


async def get_setting_value(session, key: str) -> object | None:
    """读取单个系统配置项的 JSON 值；不存在返回 None。"""
    return await session.scalar(select(SystemSetting.value).where(SystemSetting.key == key))


async def save_setting_value(session, key: str, value: object) -> None:
    """写入或覆盖单个系统配置项的 JSON 值。"""
    row = await session.scalar(select(SystemSetting).where(SystemSetting.key == key))
    if row is None:
        session.add(SystemSetting(key=key, value=value))
    else:
        row.value = value
    await session.flush()
