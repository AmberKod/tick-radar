from datetime import UTC, date, datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, field_validator

from cross_market.modules.portfolio.application.schemas import StrictModel


class FxBatchDTO(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    source: Literal["FRANKFURTER_ECB_REFERENCE"]
    source_url: str
    reference_date: date
    pivot_currency: Literal["EUR"]
    eur_rates: dict[str, str]
    fetched_at: AwareDatetime


class FxLatestResponse(BaseModel):
    batch: FxBatchDTO | None
    checked_at: AwareDatetime
    age_days: int | None
    status: Literal["REFERENCE", "STALE", "UNAVAILABLE"]
    warnings: list[str]
    observation_only: Literal[True] = True


class FxReferenceRequest(StrictModel):
    reference_date: date

    @field_validator("reference_date", mode="before")
    @classmethod
    def validate_reference_date(cls, value):
        if not isinstance(value, str):
            raise ValueError("参考日期必须为 ISO 日期字符串")
        try:
            parsed = date.fromisoformat(value)
        except ValueError:
            raise ValueError("参考日期必须为 YYYY-MM-DD") from None
        if parsed.isoformat() != value:
            raise ValueError("参考日期必须为 YYYY-MM-DD")
        if not date(1999, 1, 4) <= parsed <= datetime.now(UTC).date():
            raise ValueError("参考日期必须介于 1999-01-04 与当前 UTC 日期之间")
        return parsed


class FxReferenceResponse(BaseModel):
    requested_date: date
    batch: FxBatchDTO
    checked_at: AwareDatetime
    warnings: list[str]
    observation_only: Literal[True] = True


class FxHistoryResponse(BaseModel):
    items: list[FxBatchDTO]
    page: int
    page_size: int
    total: int
