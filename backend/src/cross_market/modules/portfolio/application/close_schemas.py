from datetime import date
from typing import Literal

from pydantic import AwareDatetime, Field, field_validator

from cross_market.modules.market_calendar.application.schemas import Exchange
from cross_market.modules.portfolio.application.schemas import StrictModel


class ClosePreviewRequest(StrictModel):
    symbol: str = Field(strict=True, min_length=1, max_length=40)
    exchange: Exchange | None = None
    valuation_date: date

    @field_validator("valuation_date", mode="before")
    @classmethod
    def iso_date(cls, value):
        if not isinstance(value, str):
            raise ValueError("日期必须为YYYY-MM-DD")
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError("日期必须为YYYY-MM-DD")
        return parsed


class ClosePreviewResponse(StrictModel):
    symbol: str
    exchange: Exchange
    valuation_date: date
    price_date: date | None = None
    carried_forward: bool = False
    session_open: AwareDatetime | None = None
    session_close: AwareDatetime | None = None
    calendar_basis: str
    calendar_version: str
    checked_at: AwareDatetime
    status: Literal[
        "CALENDAR_UNKNOWN",
        "WAITING_CLOSE",
        "HISTORY_DATE_UNAVAILABLE",
        "PRICE_MISSING",
        "SOURCE_UNAVAILABLE",
        "CLOSE_OBSERVED",
    ]
    reason: str
    close: str | None = None
    currency: Literal["CNY", "HKD", "USD"]
    source: str | None = None
    source_checked_at: AwareDatetime | None = None
    input_sha256: str | None = None
    observation_only: Literal[True] = True
    formal_snapshot_ready: Literal[False] = False
    warnings: list[str] = Field(default_factory=list)
