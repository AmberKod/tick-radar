"""加密平台股票类标的的独立 K 线契约。

与 market_data 的 HistoryResponse / MinuteHistoryResponse 完全分离：不共用复权口径、
不共用交易日历、不共用「日」标签；数值一律为供应商原文字符串，缺失为 None。
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from cross_market.modules.exchange_quotes.application.schemas import (
    ExchangeQuoteError,
    FieldStatus,
    Product,
    Source,
    Venue,
)
from cross_market.modules.exchange_quotes.domain.candles import (
    CANDLE_DISCLOSURE_SUFFIX,
    CANDLE_WARNING,
    INTERVALS,
    LAST_BAR_WARNING,
    MAX_LIMIT,
    MIN_LIMIT,
)
from cross_market.modules.exchange_quotes.domain.quotes import DISCLOSURE

CandleInterval = Literal["1m", "5m", "15m", "1h", "1d"]
CANDLE_DISCLOSURE = DISCLOSURE + CANDLE_DISCLOSURE_SUFFIX


class ExchangeCandleBar(BaseModel):
    """单根 K 线；open_time_utc 只是源端毫秒原文的确定换算，不代表已核验语义。"""

    open_time_raw: str
    open_time_utc: datetime
    open: str
    high: str
    low: str
    close: str
    volume: str | None = None
    close_time_raw: str | None = None
    # 两所均未提供已收盘确认标志；恒 None，不推断。
    confirmed: bool | None = None


class ExchangeCandlesResponse(BaseModel):
    symbol: str
    venue: Venue
    product: Product
    venue_symbol: str
    source: Source
    interval: CandleInterval
    # 实际发给供应商的周期参数，便于追溯两所命名差异（1h→1H、1d→1D）。
    interval_parameter: str
    limit: int
    source_time_field: str
    bars: list[ExchangeCandleBar] = Field(default_factory=list)
    field_availability: dict[str, FieldStatus]
    timestamp_semantics: Literal["VENDOR_RAW_UNVERIFIED"] = "VENDOR_RAW_UNVERIFIED"
    last_bar_status: Literal["UNCONFIRMED_UNVERIFIED"] = "UNCONFIRMED_UNVERIFIED"
    market_status: Literal["ALWAYS_OPEN"] = "ALWAYS_OPEN"
    delay_status: Literal["UNKNOWN"] = "UNKNOWN"
    quality_status: Literal["UNKNOWN", "STALE", "UNAVAILABLE", "INVALID"] = "UNAVAILABLE"
    observation_only: Literal[True] = True
    received_at: datetime | None = None
    attempted_at: datetime | None = None
    cache_age_seconds: float | None = None
    disclosure: str = CANDLE_DISCLOSURE
    error: ExchangeQuoteError | None = None
    warnings: list[str] = Field(
        default_factory=lambda: [
            CANDLE_WARNING,
            LAST_BAR_WARNING,
            "7×24 交易，无收盘概念",
            "不构成投资建议",
        ]
    )
    checked_at: datetime


def validate_interval(value: str) -> str:
    if value not in INTERVALS:
        raise ValueError("不支持的 K 线周期")
    return value


def validate_limit(value: int) -> int:
    if not MIN_LIMIT <= value <= MAX_LIMIT:
        raise ValueError("K 线根数超出独立上限")
    return value
