from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from cross_market.modules.market_data.domain.quotes import provider_symbol

MarketLiteral = Literal["CN", "HK", "US"]
CurrencyLiteral = Literal["CNY", "HKD", "USD"]


class SparklinePoint(BaseModel):
    date: date
    close: str = Field(max_length=64)


class SparklineError(BaseModel):
    code: str
    message: str


class SparklineItem(BaseModel):
    """单只标的的近 N 个交易日收盘序列，仅用于形态观察。"""

    symbol: str
    market: MarketLiteral
    currency: CurrencyLiteral
    source: Literal["tencent_history_public"] = "tencent_history_public"
    points: list[SparklinePoint] = Field(default_factory=list)
    point_count: int = 0
    first_close: str | None = None
    last_close: str | None = None
    period_change_percent: str | None = None
    # 命中 5 分钟缓存时标记，便于前端区分「刚抓取」与「复用」。
    cached: bool = False
    error: SparklineError | None = None


class SparklineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbols: list[str] = Field(min_length=1, max_length=20)
    points: int = Field(default=20, ge=5, le=60)

    @field_validator("symbols")
    @classmethod
    def validate_symbols(cls, symbols: list[str]) -> list[str]:
        for symbol in symbols:
            # provider_symbol 只接受 CN/HK/US，CX 观察域不会进入本端点。
            provider_symbol(symbol)
        return symbols


class SparklineResponse(BaseModel):
    items: list[SparklineItem]
    checked_at: datetime
    observation_only: Literal[True] = True
    warnings: list[str] = Field(default_factory=list)
