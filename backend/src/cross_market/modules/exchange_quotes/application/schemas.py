"""加密平台股票类标的的独立报价契约。

与 market_data.QuoteDTO 完全分离：不共用 source 枚举、交易日历状态、涨跌幅「日」口径、
缓存与预算键。字段缺失一律为 None 并由 field_availability 说明原因，不补零、不跨场所拼接。
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from cross_market.modules.exchange_quotes.domain.quotes import DISCLOSURE

Venue = Literal["BINANCE", "BITGET"]
Product = Literal["PERP", "SPOT"]
AssetClass = Literal["EXCHANGE_DERIVATIVE", "TOKENIZED_EQUITY"]
FieldStatus = Literal["AVAILABLE", "LOCATION_RESTRICTED", "NOT_PROVIDED_BY_SOURCE"]
Source = Literal["binance_usdm_public", "bitget_usdt_futures_public"]

WARNING = "观察报价，实时时效、授权与源独立性尚未验收"


class ExchangeQuoteError(BaseModel):
    code: str
    message: str


class ExchangeQuoteDTO(BaseModel):
    symbol: str
    venue: Venue
    product: Product
    venue_symbol: str
    asset_class: AssetClass
    source: Source
    # 价格数值原文（字符串），未做精度换算；USDT 保证金结算，价格单位按美元数值呈现。
    price: str | None = None
    index_price: str | None = None
    mark_price: str | None = None
    funding_rate_raw: str | None = None
    change_24h_raw: str | None = None
    high_24h: str | None = None
    low_24h: str | None = None
    # 供应商原始时点，只保留原文；不转 UTC、不猜时区、不推断是成交时间还是服务器时间。
    source_time_raw: str | None = None
    source_time_field: str | None = None
    timestamp_semantics: Literal["VENDOR_RAW_UNVERIFIED"] = "VENDOR_RAW_UNVERIFIED"
    field_availability: dict[str, FieldStatus]
    # 7×24 无收盘概念；不套用盘中/午休/闭市标签，也不计算「日涨跌幅」。
    market_status: Literal["ALWAYS_OPEN"] = "ALWAYS_OPEN"
    # 地域限制：币安 24hr/fundingRate 在当前出口被 Eligibility 拒绝，不绕过、不伪造。
    location_restricted: bool = False
    received_at: datetime | None = None
    attempted_at: datetime | None = None
    # 7×24 新鲜度以接收龄为准，不套用交易所盘中判定。
    cache_age_seconds: float | None = None
    delay_status: Literal["UNKNOWN"] = "UNKNOWN"
    quality_status: Literal["UNKNOWN", "STALE", "UNAVAILABLE", "INVALID"] = "UNAVAILABLE"
    observation_only: Literal[True] = True
    disclosure: str = DISCLOSURE
    error: ExchangeQuoteError | None = None
    warnings: list[str] = Field(
        default_factory=lambda: [WARNING, "7×24 交易，无收盘概念", "不构成投资建议"]
    )


class ExchangeQuotesResponse(BaseModel):
    model_config = ConfigDict()
    quotes: list[ExchangeQuoteDTO]
    checked_at: datetime
    observation_only: Literal[True] = True


class ExchangeQuoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbols: list[str] = Field(min_length=1, max_length=20)
