from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from cross_market.modules.portfolio.application.schemas import PortfolioSummary, StrictModel


class AsOfRequest(StrictModel):
    cutoff: AwareDatetime
    view: Literal["RECORDED", "RESTATED"] = "RECORDED"
    known_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def shape(self):
        if self.view == "RESTATED" and self.known_at is not None:
            raise ValueError("最新纠错视图不接受知悉截止时间")
        return self


class AsOfResponse(StrictModel):
    account_id: str
    cutoff: AwareDatetime
    known_at: AwareDatetime
    view: Literal["RECORDED", "RESTATED"]
    summary: PortfolioSummary
    included_entry_ids: list[str]
    reversed_entry_ids: list[str]
    excluded_late_entry_count: int
    audit_sha256: str
    policy_version: Literal["as-of-v1"] = "as-of-v1"
    metadata_basis: Literal["CURRENT_METADATA"] = "CURRENT_METADATA"
    warnings: list[str] = Field(default_factory=list)
