from datetime import date
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

from cross_market.modules.portfolio.application.consolidated_schemas import (
    ConsolidatedValuationResponse,
    Currency,
)
from cross_market.modules.portfolio.application.fx_schemas import FxBatchDTO
from cross_market.modules.portfolio.application.schemas import StrictModel
from cross_market.shared.identifiers import EntityId


class SnapshotCreate(StrictModel):
    request_id: EntityId
    base_currency: Currency = "CNY"
    note: str = Field(default="", strict=True, max_length=300)


class SnapshotBackfillCreate(StrictModel):
    request_id: EntityId
    base_currency: Currency = "CNY"
    # 目标交易日：必须已收市、且不早于该币种最新一条快照。
    trade_date: date
    note: str = Field(default="", strict=True, max_length=300)


class BackfillCandidate(BaseModel):
    trade_date: date
    close_at: AwareDatetime
    # 该日收盘时点不晚于最新快照，补录会被链约束拒绝。
    already_covered: bool


class BackfillCandidatesResponse(BaseModel):
    base_currency: Currency
    latest_snapshot_at: AwareDatetime | None
    items: list[BackfillCandidate]


class SnapshotExternalFlow(BaseModel):
    entry_id: str
    account_id: str
    occurred_at: AwareDatetime
    currency: Currency
    native_amount: str
    base_amount: str | None
    fx_basis: Literal["IDENTITY", "DAILY_REFERENCE", "MISSING"]
    fx_batch: FxBatchDTO | None = None


class SnapshotComparison(BaseModel):
    previous_snapshot_id: str | None = None
    status: Literal[
        "FIRST_SNAPSHOT", "COMPARABLE", "INCOMPLETE_VALUATION", "LEDGER_REVISED", "MISSING_FLOW_FX"
    ]
    external_net_flow: str | None = None
    interval_pnl: str | None = None
    flows: list[SnapshotExternalFlow] = Field(default_factory=list)
    missing_fx_dates: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ObservationSnapshot(BaseModel):
    id: str
    request_id: str
    base_currency: Currency
    # MANUAL_OBSERVATION 为现时估值；HISTORICAL_CLOSE_BACKFILL 为按历史收盘价补录。
    kind: Literal["MANUAL_OBSERVATION", "HISTORICAL_CLOSE_BACKFILL"] = "MANUAL_OBSERVATION"
    generated_at: AwareDatetime
    note: str
    valuation: ConsolidatedValuationResponse
    comparison: SnapshotComparison
    payload_sha256: str
    warnings: list[str] = Field(default_factory=list)


class SnapshotListItem(BaseModel):
    id: str
    base_currency: Currency
    kind: Literal["MANUAL_OBSERVATION", "HISTORICAL_CLOSE_BACKFILL"] = "MANUAL_OBSERVATION"
    generated_at: AwareDatetime
    note: str
    complete: bool
    net_asset_value: str | None
    known_net_asset_value: str
    comparison_status: str
    interval_pnl: str | None
    external_net_flow: str | None = None
    previous_snapshot_id: str | None = None
    external_flow_count: int = 0


class SnapshotPage(BaseModel):
    items: list[SnapshotListItem]
    total: int
    page: int
    page_size: int


class PortfolioReturnPeriod(BaseModel):
    from_snapshot_id: str
    to_snapshot_id: str
    from_time: AwareDatetime
    to_time: AwareDatetime
    interval_pnl: str | None
    external_net_flow: str | None
    return_rate: str | None
    status: str


class PortfolioReturns(BaseModel):
    base_currency: Currency
    snapshot_count: int
    twr_status: str
    twr_cumulative: str | None
    mwr_status: str
    mwr_annualized: str | None
    mwr_from: AwareDatetime | None = None
    mwr_to: AwareDatetime | None = None
    periods: list[PortfolioReturnPeriod] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
