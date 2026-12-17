from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from cross_market.modules.market_data.domain.quotes import WARNING, provider_symbol


class QuoteError(BaseModel):
    code: str
    message: str


class QuoteDTO(BaseModel):
    symbol: str
    name: str | None = None
    market: Literal["CN", "HK", "US"]
    currency: Literal["CNY", "HKD", "USD"]
    currency_basis: Literal["MARKET_METADATA"] = "MARKET_METADATA"
    source: Literal[
        "futu_openapi",
        "usmart_openapi",
        "tencent_public",
        "sina_public",
        "tdx",
        "finnhub_rest",
        "finnhub_ws",
    ] = "tencent_public"
    # 主源未返回可用报价、按标的降级到备用源时为真；不代表实时性或授权通过。
    fallback_used: bool = False
    provider_symbol: str
    provider_exchange: Literal["SSE", "SZSE", "BSE", "HKEX", "NASDAQ", "NYSE", "AMEX"] | None = None
    price: str | None = None
    prev_close: str | None = None
    change: str | None = None
    change_percent: str | None = None
    market_timestamp: datetime | None = None
    source_time_raw: str | None = None
    timestamp_semantics: Literal["VENDOR_UPDATE_UNVERIFIED"] = "VENDOR_UPDATE_UNVERIFIED"
    timestamp_timezone_basis: str = "UNVERIFIED"
    received_at: datetime | None = None
    attempted_at: datetime | None = None
    cache_age_seconds: float | None = None
    source_age_seconds: float | None = None
    source_time_status: Literal["UNKNOWN", "RECENT", "STALE", "FUTURE"] = "UNKNOWN"
    market_status: Literal["MARKET_CLOSED", "UNKNOWN"] = "UNKNOWN"
    market_state: Literal[
        "REGULAR_SESSION",
        "LUNCH_BREAK",
        "PRE_MARKET",
        "AFTER_HOURS",
        "OVERNIGHT_SESSION",
        "OUTSIDE_REGULAR_SESSION",
        "CLOSED",
        "UNKNOWN",
    ] = "UNKNOWN"
    market_state_reason: str = "交易日历尚未接入"
    market_state_basis: str = "UNAVAILABLE"
    delay_status: Literal["UNKNOWN"] = "UNKNOWN"
    quality_status: Literal["UNKNOWN", "MARKET_CLOSED", "STALE", "UNAVAILABLE", "INVALID"] = (
        "UNAVAILABLE"
    )
    error: QuoteError | None = None
    observation_only: Literal[True] = True
    warnings: list[str] = Field(
        default_factory=lambda: [
            WARNING,
            "来源未提供授权及实时时效证明，市场显示授权尚未冻结",
            "不构成投资建议",
        ]
    )


class QuotesResponse(BaseModel):
    quotes: list[QuoteDTO]
    checked_at: datetime
    observation_only: Literal[True] = True


class QuoteStreamEvent(BaseModel):
    id: str
    event: Literal["snapshot", "quote.updated", "heartbeat", "error"]
    schema_version: Literal[1] = 1
    # 连接级帧信封：客户端据此发现断号并主动重连补齐快照。
    # 旧客户端可忽略，缺失时无法校验顺序。
    connection_id: str | None = None
    sequence: int | None = None
    server_time: datetime | None = None
    symbols: list[str]
    quotes: list[QuoteDTO]
    checked_at: datetime
    observation_only: Literal[True] = True
    error: QuoteError | None = None


class RefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbols: list[str] = Field(min_length=1, max_length=50)

    @field_validator("symbols")
    @classmethod
    def validate_symbols(cls, symbols):
        for symbol in symbols:
            provider_symbol(symbol)
        return symbols


class SourceHealthItem(BaseModel):
    name: str
    label: str
    markets: list[str]
    transport: Literal["REST", "WS", "REST+WS"]
    enabled: bool
    proxy_configured: bool = False
    circuit_status: Literal["closed", "open", "half_open", "n/a"] = "closed"
    consecutive_failures: int = 0
    cooldown_remaining_seconds: float = 0.0
    last_error_code: str | None = None
    note: str = ""


class SourcesHealthResponse(BaseModel):
    checked_at: datetime
    sources: list[SourceHealthItem]
