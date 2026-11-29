from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field


class MinuteBar(BaseModel):
    timestamp: AwareDatetime
    source_time_raw: str = Field(max_length=64)
    open: str = Field(max_length=64)
    high: str = Field(max_length=64)
    low: str = Field(max_length=64)
    close: str = Field(max_length=64)
    volume: str = Field(max_length=64)


class MinuteHistoryResponse(BaseModel):
    symbol: str
    market: Literal["CN", "HK", "US"] = "CN"
    currency: Literal["CNY", "HKD", "USD"] = "CNY"
    source: Literal[
        "tencent_minute_public", "alpaca_minute_iex", "tdx_mac_ex"
    ] = "tencent_minute_public"
    period: Literal["m15"] = "m15"
    adjustment: Literal["vendor_unverified", "raw"] = "vendor_unverified"
    timezone: Literal["Asia/Shanghai", "Asia/Hong_Kong", "America/New_York"] = "Asia/Shanghai"
    timestamp_semantics: Literal[
        "VENDOR_BAR_LABEL_UNVERIFIED",
        "UTC_BAR_OPEN",
        "SESSION_DATE_WITH_BEIJING_CLOCK_NORMALIZED",
    ] = "VENDOR_BAR_LABEL_UNVERIFIED"
    bars: list[MinuteBar]
    requested_limit: int
    actual_count: int
    # 当前生效的分钟线宽限期（秒）：只呈现时间标签不晚于「当前 UTC - 本值」的 Bar。
    bar_grace_seconds: int = Field(ge=0, le=3600)
    earliest_timestamp: AwareDatetime | None
    latest_timestamp: AwareDatetime | None
    checked_at: AwareDatetime
    data_as_of: AwareDatetime | None
    observation_only: Literal[True] = True
    history_complete: bool
    coverage_reason: str
    warnings: list[str]
