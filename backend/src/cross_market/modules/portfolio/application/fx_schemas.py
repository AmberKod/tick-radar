from datetime import date
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict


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


class FxHistoryResponse(BaseModel):
    items: list[FxBatchDTO]
    page: int
    page_size: int
    total: int
