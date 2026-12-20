import re
import unicodedata
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from cross_market.modules.alerts.domain.engine import SIGNAL_RULE_TYPES, UPWARD
from cross_market.modules.alerts.domain.smart_engine import (
    COMPOSITE_CONDITIONS,
    HHMM_PATTERN,
    INDICATOR_SIGNALS,
)
from cross_market.modules.exchange_quotes.application.schemas import ExchangeQuoteDTO
from cross_market.modules.market_data.application.schemas import QuoteDTO
from cross_market.shared.identifiers import EntityId

AlertQuoteSnapshot = QuoteDTO | ExchangeQuoteDTO

RuleType = Literal[
    "PRICE_CROSS_UP",
    "PRICE_CROSS_DOWN",
    "DAY_CHANGE_ABOVE",
    "DAY_CHANGE_BELOW",
    "POSITION_PNL_ABOVE",
    "POSITION_PNL_BELOW",
    "INDICATOR_SIGNAL",
    "COMPOSITE",
]
Mode = Literal["OBSERVATION", "REALTIME"]
Version = Annotated[int, Field(strict=True, ge=1)]

_VALUE_CONDITIONS = frozenset(
    {"PRICE_ABOVE", "PRICE_BELOW", "DAY_CHANGE_ABOVE", "DAY_CHANGE_BELOW"}
)
_OPTIONAL_LEVEL_SIGNALS = frozenset(
    {"KDJ_OVERSOLD", "KDJ_OVERBOUGHT", "RSI_OVERSOLD", "RSI_OVERBOUGHT"}
)


def _validate_positive_int(val, name: str, lo: int, hi: int) -> None:
    if type(val) is not int or not lo <= val <= hi:
        raise ValueError(f"{name} 须为 {lo}–{hi} 的整数")


def _validate_indicator_params(params: object) -> None:
    if params is None:
        return
    if not isinstance(params, dict):
        raise ValueError("indicator_params 必须为对象")
    bounds = {
        "ma_period": (2, 120),
        "macd_fast": (2, 60),
        "macd_slow": (3, 120),
        "macd_signal": (2, 60),
        "kdj_lookback": (2, 120),
        "kdj_k": (2, 60),
        "kdj_d": (2, 60),
        "atr_period": (2, 120),
        "rsi_period": (2, 120),
        "boll_period": (2, 120),
    }
    for key, val in params.items():
        if key == "boll_multiplier":
            if not isinstance(val, str) or not re.fullmatch(r"[0-5](?:\.\d{1,2})?", val):
                raise ValueError("boll_multiplier 须为 0.1–5 的十进制字符串")
            num = Decimal(val)
            if not Decimal("0.1") <= num <= Decimal("5"):
                raise ValueError("boll_multiplier 须在 0.1–5 之间")
            continue
        if key not in bounds:
            raise ValueError(f"不支持的指标参数：{key}")
        lo, hi = bounds[key]
        _validate_positive_int(val, key, lo, hi)
    fast = params.get("macd_fast", 6)
    slow = params.get("macd_slow", 13)
    if fast >= slow:
        raise ValueError("MACD 快线周期必须小于慢线周期")


def _validate_rule_config(rule_type: str, config: dict | None) -> None:
    if rule_type not in SIGNAL_RULE_TYPES:
        if config is not None:
            raise ValueError("基础规则不能传入 rule_config")
        return
    if not isinstance(config, dict):
        raise ValueError("指标信号或复合规则必须提供 rule_config")
    timeframe = config.get("timeframe", "day")
    if timeframe not in {"day", "m15"}:
        raise ValueError("timeframe 仅支持 day 或 m15")
    adjustment = config.get("adjustment", "qfq" if timeframe == "day" else "vendor_unverified")
    if timeframe == "day" and adjustment not in {"raw", "qfq", "hfq"}:
        raise ValueError("日线复权方式仅支持 raw/qfq/hfq")
    _validate_indicator_params(config.get("indicator_params"))

    if rule_type == "INDICATOR_SIGNAL":
        signal = config.get("signal")
        if signal not in INDICATOR_SIGNALS:
            raise ValueError("不支持的技术指标信号类型")
        level = config.get("level")
        if level is not None:
            if signal not in _OPTIONAL_LEVEL_SIGNALS:
                raise ValueError("当前指标信号不接受 level 阈值")
            if not isinstance(level, str) or not re.fullmatch(
                r"-?[0-9]{1,6}(?:\.[0-9]{1,4})?", level
            ):
                raise ValueError("level 须为有效十进制字符串")
        return

    # COMPOSITE
    operator = config.get("operator")
    if operator not in {"AND", "OR"}:
        raise ValueError("复合规则 operator 仅支持 AND 或 OR")
    conditions = config.get("conditions")
    if not isinstance(conditions, list) or not 2 <= len(conditions) <= 5:
        raise ValueError("复合规则必须包含 2 至 5 条子条件")
    for item in conditions:
        if not isinstance(item, dict):
            raise ValueError("子条件必须为对象")
        kind = item.get("kind")
        if kind not in COMPOSITE_CONDITIONS:
            raise ValueError(f"不支持的复合子条件：{kind}")
        val = item.get("value")
        if kind in _VALUE_CONDITIONS:
            if not isinstance(val, str) or not re.fullmatch(
                r"-?[0-9]{1,16}(?:\.[0-9]{1,8})?", val
            ):
                raise ValueError(f"子条件 {kind} 必须提供有效数值字符串")
            if kind.startswith("PRICE_") and Decimal(val) <= 0:
                raise ValueError("价格子条件阈值必须大于零")
        elif val is not None:
            if kind not in _OPTIONAL_LEVEL_SIGNALS:
                raise ValueError(f"子条件 {kind} 不接受阈值参数")
            if not isinstance(val, str) or not re.fullmatch(r"-?[0-9]{1,6}(?:\.[0-9]{1,4})?", val):
                raise ValueError(f"子条件 {kind} 阈值格式无效")


class AlertRuleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80, strict=True)
    security_id: EntityId
    account_id: EntityId | None = None
    rule_type: RuleType
    mode: Mode = "OBSERVATION"
    threshold: str = "1"
    reset_threshold: str = "0"
    cooldown_seconds: int = Field(default=300, strict=True, ge=0, le=86400)
    # 0 表示不限；>0 为北京时间自然日内最多触发次数。
    max_triggers_per_day: int = Field(default=0, strict=True, ge=0, le=100)
    # 只提醒一次：触发过后不再重复，需显式重置规则才恢复布防。
    once: bool = Field(default=False, strict=True)
    quiet_start: str | None = None
    quiet_end: str | None = None
    rule_config: dict | None = None
    # 可选通知渠道实例 ID 列表：None 沿用默认渠道，[] 仅站内通知，非空列表精准投递。
    channel_ids: list[EntityId] | None = Field(default=None, max_length=20)
    enabled: bool = Field(default=False, strict=True)

    @field_validator("name", mode="before")
    @classmethod
    def name_clean(cls, value):
        if isinstance(value, str):
            if any(unicodedata.category(char).startswith("C") for char in value):
                raise ValueError("名称不可含控制字符")
            return value.strip()
        return value

    @model_validator(mode="after")
    def thresholds(self):
        if bool(self.quiet_start) != bool(self.quiet_end):
            raise ValueError("静默开始与结束时间必须同时填写或同时留空")
        if self.quiet_start and self.quiet_end:
            if not (
                HHMM_PATTERN.fullmatch(self.quiet_start) and HHMM_PATTERN.fullmatch(self.quiet_end)
            ):
                raise ValueError("静默时间须为 HH:MM 格式（00:00–23:59）")
            if self.quiet_start == self.quiet_end:
                raise ValueError("静默开始与结束时间不能相同")
        _validate_rule_config(self.rule_type, self.rule_config)

        if self.rule_type in SIGNAL_RULE_TYPES:
            if self.account_id is not None:
                raise ValueError("指标信号或复合规则不能指定持仓账户")
            self.threshold = "1"
            self.reset_threshold = "0"
            return self

        if self.rule_type.startswith("POSITION") != (self.account_id is not None):
            raise ValueError("持仓盈亏规则必须指定账户，其他规则不能指定账户")
        price = self.rule_type.startswith("PRICE")
        pattern = r"[0-9]{1,16}(?:\.[0-9]{1,8})?" if price else r"-?[0-9]{1,16}(?:\.[0-9]{1,8})?"
        if not all(
            re.fullmatch(pattern, value) for value in (self.threshold, self.reset_threshold)
        ):
            raise ValueError("阈值须为最多16位整数、8位小数的字符串")
        threshold, reset = Decimal(self.threshold), Decimal(self.reset_threshold)
        if price and (threshold <= 0 or reset <= 0):
            raise ValueError("价格阈值必须大于零")
        upward = self.rule_type in UPWARD
        if (upward and reset >= threshold) or (not upward and reset <= threshold):
            raise ValueError("复位阈值方向不正确")
        return self


class AlertRuleUpdate(AlertRuleCreate):
    version: Version


class AlertResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Version


class UTCResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    @field_validator("*", mode="before")
    @classmethod
    def utc(cls, value):
        if isinstance(value, datetime):
            return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        return value


class AlertStateResponse(UTCResponse):
    phase: Literal["DISABLED", "ARMED", "TRIGGERED"]
    last_value: str | None
    last_sample_key: str | None
    last_received_at: AwareDatetime | None
    last_triggered_at: AwareDatetime | None
    last_reset_at: AwareDatetime | None
    evaluation_status: str
    evaluation_reason: str
    checked_at: AwareDatetime | None
    trigger_count: int


class AlertRuleResponse(UTCResponse):
    id: str
    name: str
    security_id: str
    account_id: str | None
    symbol: str
    security_name: str
    rule_type: RuleType
    mode: Mode
    threshold: str
    reset_threshold: str
    cooldown_seconds: int
    max_triggers_per_day: int = 0
    once: bool = False
    quiet_start: str | None = None
    quiet_end: str | None = None
    rule_config: dict | None = None
    channel_ids: list[str] | None = None
    enabled: bool
    version: int
    created_at: AwareDatetime
    updated_at: AwareDatetime
    state: AlertStateResponse


class AlertRulesResponse(BaseModel):
    items: list[AlertRuleResponse]


class AlertPositionSnapshot(BaseModel):
    """触发时的持仓成本摘要；金额为账户原币十进制字符串。"""

    account_id: str
    quantity: str
    total_cost: str
    average_cost: str


class AlertEventResponse(UTCResponse):
    id: str
    rule_id: str
    rule_name: str
    rule_version: int
    security_id: str
    symbol: str
    rule_type: RuleType
    mode: Mode
    value: str
    threshold: str
    reason: str
    quote: AlertQuoteSnapshot
    position: AlertPositionSnapshot | None
    created_at: AwareDatetime
    outbox_id: str | None


class AlertEventPage(BaseModel):
    items: list[AlertEventResponse]
    total: int
    page: int
    page_size: int


class AlertPreviewResponse(BaseModel):
    rule_id: str
    eligible: bool
    would_trigger: bool
    value: str | None
    status: str
    reason: str
    quote: AlertQuoteSnapshot | None
    position: AlertPositionSnapshot | None
    state_before: AlertStateResponse
    state_after: AlertStateResponse
    observation_only: Literal[True] = True
