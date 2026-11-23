from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

from cross_market.modules.portfolio.application.fx_schemas import FxLatestResponse
from cross_market.modules.portfolio.application.valuation_schemas import ValuedPortfolioPosition

Currency = Literal["CNY", "HKD", "USD"]
FxStatus = Literal["IDENTITY", "REFERENCE", "STALE", "UNAVAILABLE"]


class ConsolidatedAccountValuation(BaseModel):
    account_id: str
    name: str
    is_active: bool
    currency: Currency
    cash_balance: str
    known_market_value: str
    market_value: str | None
    net_asset_value: str | None
    base_cash_balance: str | None
    base_known_market_value: str | None
    base_market_value: str | None
    base_net_asset_value: str | None
    fx_rate_to_base: str | None
    fx_status: FxStatus
    complete: bool
    valued_positions: int
    total_positions: int
    positions: list[ValuedPortfolioPosition]
    warnings: list[str] = Field(default_factory=list)


class ConsolidatedValuationResponse(BaseModel):
    base_currency: Currency
    checked_at: AwareDatetime
    observation_only: Literal[True] = True
    complete: bool
    known_cash_balance: str
    known_market_value: str
    known_net_asset_value: str
    cash_balance: str | None
    market_value: str | None
    net_asset_value: str | None
    total_accounts: int
    valued_accounts: int
    fx: FxLatestResponse
    accounts: list[ConsolidatedAccountValuation]
    warnings: list[str] = Field(default_factory=list)
