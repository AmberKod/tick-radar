"""同一业务截止的组合预检合同；不输出历史净资产或可提交快照许可。"""

from typing import Literal

from pydantic import AwareDatetime, Field

from cross_market.modules.portfolio.application.as_of_schemas import AsOfRequest
from cross_market.modules.portfolio.application.close_schemas import ClosePreviewResponse
from cross_market.modules.portfolio.application.fx_schemas import FxBatchDTO
from cross_market.modules.portfolio.application.schemas import PortfolioAccount, StrictModel


class PortfolioCloseRequest(AsOfRequest):
    base_currency: Literal["CNY", "HKD", "USD"] = "CNY"


class PortfolioClosePosition(StrictModel):
    security_id: str
    symbol: str
    name: str
    currency: str
    quantity: str
    total_cost: str


class PortfolioCloseAccount(StrictModel):
    account: PortfolioAccount
    status: Literal["REPLAYED", "LEDGER_INVALID"]
    error_code: str | None = None
    reason: str | None = None
    cash_balance: str | None = None
    total_cost: str | None = None
    included_entry_count: int = 0
    reversed_entry_count: int = 0
    excluded_late_entry_count: int = 0
    recorded_split_count: int = 0
    audit_sha256: str | None = None
    positions: list[PortfolioClosePosition] = Field(default_factory=list)


class PortfolioCloseSecurity(StrictModel):
    security_id: str
    symbol: str
    exchange: str
    currency: str
    status: Literal["CHECKED", "LIMIT_EXCEEDED", "TIME_BUDGET_EXCEEDED", "IDENTITY_INVALID"]
    preview: ClosePreviewResponse | None = None
    reason: str | None = None


class PortfolioCloseFx(StrictModel):
    status: Literal["NOT_REQUIRED", "ARCHIVED_REFERENCE", "MISSING"]
    required_currencies: list[str] = Field(default_factory=list)
    batch: FxBatchDTO | None = None
    policy: Literal["UTC_DATE_7D_KNOWN_AT"] = "UTC_DATE_7D_KNOWN_AT"


class PortfolioCloseBlocker(StrictModel):
    code: str
    reason: str
    account_id: str | None = None
    security_id: str | None = None


class PortfolioCloseResponse(StrictModel):
    cutoff: AwareDatetime
    known_at: AwareDatetime
    view: Literal["RECORDED", "RESTATED"]
    base_currency: Literal["CNY", "HKD", "USD"]
    checked_at: AwareDatetime
    status: Literal["EMPTY", "INCOMPLETE", "DATA_OBSERVED"]
    data_complete: bool
    accounts: list[PortfolioCloseAccount]
    securities: list[PortfolioCloseSecurity]
    excluded_account_count: int
    total_securities: int
    checked_securities: int
    security_limit: int = 10
    fx: PortfolioCloseFx
    blockers: list[PortfolioCloseBlocker]
    input_sha256: str
    ledger_policy: Literal["GLOBAL_UTC_CUTOFF"] = "GLOBAL_UTC_CUTOFF"
    session_policy: Literal["MARKET_LOCAL_DATE_AT_CUTOFF"] = "MARKET_LOCAL_DATE_AT_CUTOFF"
    metadata_basis: Literal["CURRENT_METADATA"] = "CURRENT_METADATA"
    observation_only: Literal[True] = True
    formal_snapshot_ready: Literal[False] = False
    warnings: list[str] = Field(default_factory=list)
