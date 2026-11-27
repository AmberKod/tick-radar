from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from cross_market.modules.market_data.application.history_schemas import (
    HistoryAdjustment,
    HistoryResponse,
)


class IndicatorParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ma_period: int = Field(default=10, strict=True, ge=2, le=120)
    macd_fast: int = Field(default=6, strict=True, ge=2, le=60)
    macd_slow: int = Field(default=13, strict=True, ge=3, le=120)
    macd_signal: int = Field(default=5, strict=True, ge=2, le=60)
    kdj_lookback: int = Field(default=13, strict=True, ge=2, le=120)
    kdj_k: int = Field(default=5, strict=True, ge=2, le=60)
    kdj_d: int = Field(default=5, strict=True, ge=2, le=60)
    atr_period: int = Field(default=14, strict=True, ge=2, le=120)

    @model_validator(mode="after")
    def ordered_macd(self):
        if self.macd_fast >= self.macd_slow:
            raise ValueError("macd_fast必须小于macd_slow")
        return self


class IndicatorExtraParameters(BaseModel):
    """RSI 与 BOLL 参数：仅随计算请求提交，不属于已保存配置的八项参数。"""

    model_config = ConfigDict(extra="forbid")

    rsi_period: int = Field(default=14, strict=True, ge=2, le=120)
    boll_period: int = Field(default=20, strict=True, ge=2, le=120)
    # 十进制字符串，0.1 至 5，最多两位小数。
    boll_multiplier: str = Field(default="2", strict=True, pattern=r"^[0-5](?:\.[0-9]{1,2})?$")

    @model_validator(mode="after")
    def multiplier_range(self):
        if not Decimal("0.1") <= Decimal(self.boll_multiplier) <= Decimal(5):
            raise ValueError("boll_multiplier须在0.1至5之间")
        return self


class IndicatorRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(strict=True, min_length=1, max_length=40)
    limit: int = Field(default=120, strict=True, ge=1, le=500)
    adjustment: HistoryAdjustment = "raw"
    parameters: IndicatorParameters = Field(default_factory=IndicatorParameters)
    # 省略时不计算 RSI/BOLL，响应与预取历史均与原行为一致。
    extras: IndicatorExtraParameters | None = None

    @field_validator("symbol")
    @classmethod
    def nonempty_symbol(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("证券代码不能为空")
        return value


class IndicatorPoint(BaseModel):
    date: date
    ma: str | None
    dif: str | None
    dea: str | None
    macd: str | None
    k: str | None
    d: str | None
    j: str | None
    atr: str | None


class IndicatorExtraPoint(BaseModel):
    date: date
    rsi: str | None
    boll_mid: str | None
    boll_upper: str | None
    boll_lower: str | None


class DailyIndicatorExtras(BaseModel):
    parameters: IndicatorExtraParameters
    algorithm_version: Literal["daily-extras-v1"] = "daily-extras-v1"
    parameter_hash: str
    warmup_requested: int
    points: list[IndicatorExtraPoint]
    formula_notes: list[str]


class DailyIndicatorsResponse(BaseModel):
    history: HistoryResponse
    parameters: IndicatorParameters
    algorithm_version: Literal["daily-v1"] = "daily-v1"
    parameter_hash: str
    source_bars: int
    warmup_bars: int
    warmup_requested: int
    visible_bars: int
    points: list[IndicatorPoint]
    as_of: date | None
    calculated_at: datetime
    warnings: list[str]
    observation_only: Literal[True] = True
    formula_notes: list[str]
    extras: DailyIndicatorExtras | None = None
