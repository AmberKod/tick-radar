"""标的池监控契约：混合标的池、实时阈值规则、成员行情与触发历史。"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from cross_market.shared.identifiers import EntityId

PoolKind = Literal["EXCHANGE_CONTRACT", "CRYPTO_SPOT", "SECURITY"]
PoolVenue = Literal["BITGET", "BINANCE"]
ConditionType = Literal[
    "PRICE_ABOVE",
    "PRICE_BELOW",
    "CHANGE_ABOVE",
    "CHANGE_BELOW",
    "FUNDING_RATE_ABOVE",
    "FUNDING_RATE_BELOW",
    "VOLUME24H_ABOVE",
]
ConditionWindow = Literal["5m", "1h", "24h", "7d"]
MatchMode = Literal["ANY", "ALL"]

KIND_LABELS: dict[str, str] = {
    "EXCHANGE_CONTRACT": "交易所合约",
    "CRYPTO_SPOT": "加密现货",
    "SECURITY": "股票/ETF",
}
CONDITION_LABELS: dict[str, str] = {
    "PRICE_ABOVE": "价格高于",
    "PRICE_BELOW": "价格低于",
    "CHANGE_ABOVE": "涨跌幅高于",
    "CHANGE_BELOW": "涨跌幅低于",
    "FUNDING_RATE_ABOVE": "资金费率高于",
    "FUNDING_RATE_BELOW": "资金费率低于",
    "VOLUME24H_ABOVE": "24h成交额高于",
}
WINDOW_LABELS: dict[str, str] = {"5m": "5分钟", "1h": "1小时", "24h": "24小时", "7d": "7天"}
_HHMM = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_DECIMAL = re.compile(r"^-?[0-9]{1,16}(?:\.[0-9]{1,8})?$")


def _decimal_text(value: object, label: str) -> str:
    raw = str(value).strip()
    if not _DECIMAL.fullmatch(raw):
        raise ValueError(f"{label}须为有效数字")
    try:
        number = Decimal(raw)
    except InvalidOperation as exc:  # pragma: no cover - 正则已拦截
        raise ValueError(f"{label}须为有效数字") from exc
    if not number.is_finite():
        raise ValueError(f"{label}须为有限数字")
    return format(number.normalize(), "f") if number != 0 else "0"


class PoolQuoteDTO(BaseModel):
    price: str | None = None
    change_5m: str | None = None
    change_1h: str | None = None
    change_24h: str | None = None
    change_7d: str | None = None
    funding_rate: str | None = None
    volume_24h: str | None = None
    quality_status: str = "UNAVAILABLE"


class PoolMemberCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: PoolKind
    venue: PoolVenue | None = None
    symbol: str = Field(min_length=2, max_length=40)

    @field_validator("symbol")
    @classmethod
    def clean_symbol(cls, value: str) -> str:
        text = value.strip().upper()
        if not text:
            raise ValueError("标的代码不能为空")
        return text

    @model_validator(mode="after")
    def validate_venue(self):
        if self.kind == "SECURITY":
            if self.venue is not None:
                raise ValueError("股票/ETF 标的不需要填写交易所")
        elif self.venue is None:
            raise ValueError("交易所合约/加密现货必须选择交易所")
        return self


class PoolMemberDTO(BaseModel):
    id: str
    pool_id: str
    kind: str
    venue: str | None = None
    symbol: str
    item_key: str
    display_name: str
    quote: PoolQuoteDTO | None = None
    created_at: datetime


class PoolCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=200)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("标的池名称不能为空")
        return text

    @field_validator("description")
    @classmethod
    def clean_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        return text or None


class PoolUpdate(PoolCreate):
    pass


class PoolDTO(BaseModel):
    id: str
    name: str
    description: str | None = None
    member_count: int = 0
    rule_count: int = 0
    created_at: datetime
    updated_at: datetime


class PoolListResponse(BaseModel):
    items: list[PoolDTO]


class PoolMembersResponse(BaseModel):
    pool_id: str
    items: list[PoolMemberDTO]


class RuleCondition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: ConditionType
    window: ConditionWindow | None = None
    threshold: str

    @field_validator("threshold")
    @classmethod
    def clean_threshold(cls, value: str) -> str:
        return _decimal_text(value, "阈值")

    @model_validator(mode="after")
    def validate_window_and_threshold(self):
        number = Decimal(self.threshold)
        if self.type.startswith("CHANGE_"):
            if self.window is None:
                raise ValueError("涨跌幅条件必须选择统计窗口（5m/1h/24h/7d）")
        elif self.window is not None:
            raise ValueError("仅涨跌幅条件需要统计窗口")
        if self.type in {"PRICE_ABOVE", "PRICE_BELOW", "VOLUME24H_ABOVE"} and number <= 0:
            raise ValueError("价格/成交额阈值必须大于 0")
        return self


class PoolRuleInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pool_id: EntityId
    name: str = Field(min_length=1, max_length=80)
    enabled: bool = False
    match_mode: MatchMode = "ANY"
    conditions: list[RuleCondition] = Field(min_length=1, max_length=5)
    cooldown_seconds: int = Field(default=1800, ge=0, le=86400)
    quiet_start: str | None = None
    quiet_end: str | None = None
    channel_ids: list[str] = Field(default_factory=list, max_length=20)
    include_in_app: bool = False

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("规则名称不能为空")
        return text

    @field_validator("channel_ids")
    @classmethod
    def dedupe_channels(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def validate_rule(self):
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
        if not self.channel_ids and not self.include_in_app:
            raise ValueError("请至少选择一个推送渠道或勾选站内通知")
        return self


class PoolRuleDTO(PoolRuleInput):
    id: str
    pool_name: str = ""
    last_triggered_at: datetime | None = None
    last_status: str | None = None
    created_at: datetime
    updated_at: datetime


class PoolRuleListResponse(BaseModel):
    items: list[PoolRuleDTO]


class PoolEventDTO(BaseModel):
    id: str
    pool_id: str
    pool_name: str
    rule_id: str
    rule_name: str
    item_count: int
    symbols_summary: str
    title: str
    body: str
    items: list[dict] = Field(default_factory=list)
    created_at: datetime


class PoolEventsResponse(BaseModel):
    items: list[PoolEventDTO]
    total: int
