"""定时趋势播报规则配置（存入 system_settings，无需额外业务表迁移）。

支持按 5/15/30/60 分钟频率，将 Bitget/币安合约持仓与候选、股票持仓与自选的变化趋势
定向推送到选定的通知渠道（飞书卡片 / 邮箱 / Telegram / Bark / 站内通知）。
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select

from cross_market.modules.system.infrastructure.models import SystemSetting
from cross_market.shared.exceptions import AppError
from cross_market.shared.identifiers import new_id

TREND_DIGEST_SETTING_KEY = "notifications.trend_digests"
MAX_DIGEST_RULES = 10
_HHMM = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")

DigestInterval = Literal[5, 15, 30, 60]
DigestChannel = Literal["FEISHU", "FEISHU_APP", "EMAIL", "TELEGRAM", "BARK", "IN_APP"]
DigestScope = Literal[
    "BITGET_POSITIONS",
    "BITGET_CANDIDATES",
    "BINANCE_POSITIONS",
    "BINANCE_CANDIDATES",
    "STOCK_POSITIONS",
    "STOCK_WATCHLIST",
]


def _invalid(message: str) -> AppError:
    return AppError(422, "TREND_DIGEST_INVALID", message)


class TrendDigestRuleInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    enabled: bool = False
    interval_minutes: DigestInterval = 60
    # 新版优先按通知渠道实例 ID 列表（channel_ids）绑定；保留 channels 字段兼容旧规则。
    channels: list[DigestChannel] = Field(default_factory=list, max_length=6)
    channel_ids: list[str] = Field(default_factory=list, max_length=20)
    include_in_app: bool = False
    scopes: list[DigestScope] = Field(min_length=1, max_length=6)
    min_change_pct: str = "0"
    top_n: int = Field(default=12, ge=3, le=50)
    quiet_start: str | None = None
    quiet_end: str | None = None

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("播报规则名称不能为空")
        return cleaned

    @field_validator("channels", "channel_ids", "scopes")
    @classmethod
    def dedupe_list(cls, value: list) -> list:
        return list(dict.fromkeys(value))

    @field_validator("min_change_pct")
    @classmethod
    def validate_threshold(cls, value: str) -> str:
        raw = str(value).strip()
        try:
            number = Decimal(raw)
        except (InvalidOperation, ValueError) as exc:
            raise ValueError("异动门槛必须是 0 至 100 的数字") from exc
        if not number.is_finite() or number < 0 or number > 100:
            raise ValueError("异动门槛必须在 0 至 100 之间")
        return format(number.normalize(), "f") if number != 0 else "0"

    @model_validator(mode="after")
    def validate_quiet_window(self):
        start = (self.quiet_start or "").strip() or None
        end = (self.quiet_end or "").strip() or None
        if bool(start) != bool(end):
            raise ValueError("静默时段开始与结束时间必须同时填写或同时留空")
        if start and end:
            if not (_HHMM.fullmatch(start) and _HHMM.fullmatch(end)):
                raise ValueError("静默时段格式必须为 HH:MM（北京时间）")
            if start == end:
                raise ValueError("静默时段开始与结束时间不能相同")
        self.quiet_start = start
        self.quiet_end = end
        if not self.channel_ids and not self.channels and not self.include_in_app:
            raise ValueError("请至少选择一个推送渠道")
        return self


class TrendDigestRule(TrendDigestRuleInput):
    id: str
    last_slot: str | None = None
    last_sent_at: str | None = None
    last_status: str | None = None


class TrendDigestListResponse(BaseModel):
    items: list[TrendDigestRule]


def _parse_rules(row: SystemSetting | None) -> list[TrendDigestRule]:
    if row is None:
        return []
    value = row.value
    if not isinstance(value, dict) or not isinstance(value.get("items"), list):
        return []
    items: list[TrendDigestRule] = []
    for raw in value["items"]:
        if not isinstance(raw, dict):
            continue
        try:
            items.append(TrendDigestRule.model_validate(raw))
        except Exception:  # noqa: BLE001 - 单条脏记录不阻断其余规则读取
            continue
    return items


async def _load_row(session) -> SystemSetting | None:
    return await session.scalar(
        select(SystemSetting).where(SystemSetting.key == TREND_DIGEST_SETTING_KEY)
    )


async def _save_rules(session, row: SystemSetting | None, items: list[TrendDigestRule]) -> None:
    payload = {"items": [item.model_dump() for item in items]}
    if row is None:
        session.add(SystemSetting(key=TREND_DIGEST_SETTING_KEY, value=payload))
    else:
        row.value = payload
    await session.flush()


async def list_trend_digests(session) -> TrendDigestListResponse:
    row = await _load_row(session)
    return TrendDigestListResponse(items=_parse_rules(row))


async def count_digests_using_channel(session, channel_id: str) -> int:
    """统计定时趋势播报规则中显式绑定了该通知渠道实例的数量。"""
    row = await _load_row(session)
    return sum(1 for item in _parse_rules(row) if channel_id in item.channel_ids)
async def get_trend_digest(session, rule_id: str) -> TrendDigestRule:
    row = await _load_row(session)
    for item in _parse_rules(row):
        if item.id == rule_id:
            return item
    raise AppError(404, "TREND_DIGEST_NOT_FOUND", "定时趋势播报规则不存在")


async def create_trend_digest(session, data: TrendDigestRuleInput) -> TrendDigestRule:
    row = await _load_row(session)
    items = _parse_rules(row)
    if len(items) >= MAX_DIGEST_RULES:
        raise _invalid(f"最多可配置 {MAX_DIGEST_RULES} 条定时趋势播报规则")
    created = TrendDigestRule(id=new_id(), **data.model_dump())
    items.append(created)
    await _save_rules(session, row, items)
    return created


async def update_trend_digest(
    session, rule_id: str, data: TrendDigestRuleInput
) -> TrendDigestRule:
    row = await _load_row(session)
    items = _parse_rules(row)
    for index, existing in enumerate(items):
        if existing.id == rule_id:
            updated = TrendDigestRule(
                id=rule_id,
                **data.model_dump(),
                last_slot=existing.last_slot,
                last_sent_at=existing.last_sent_at,
                last_status=existing.last_status,
            )
            items[index] = updated
            await _save_rules(session, row, items)
            return updated
    raise AppError(404, "TREND_DIGEST_NOT_FOUND", "定时趋势播报规则不存在")


async def delete_trend_digest(session, rule_id: str) -> None:
    row = await _load_row(session)
    items = _parse_rules(row)
    remaining = [item for item in items if item.id != rule_id]
    if len(remaining) == len(items):
        raise AppError(404, "TREND_DIGEST_NOT_FOUND", "定时趋势播报规则不存在")
    await _save_rules(session, row, remaining)


async def mark_trend_digest_run(
    session,
    rule_id: str,
    *,
    slot: str,
    status: str,
    sent_at: str | None = None,
) -> None:
    row = await _load_row(session)
    items = _parse_rules(row)
    changed = False
    for index, existing in enumerate(items):
        if existing.id == rule_id:
            items[index] = existing.model_copy(
                update={
                    "last_slot": slot,
                    "last_status": status,
                    "last_sent_at": sent_at if sent_at is not None else existing.last_sent_at,
                }
            )
            changed = True
            break
    if changed:
        await _save_rules(session, row, items)
