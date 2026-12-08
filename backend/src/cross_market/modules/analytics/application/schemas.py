from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

Currency = Literal["CNY", "HKD", "USD"]


class AllocationBucket(BaseModel):
    key: str
    label: str
    amount: str
    weight_pct: str


class PositionConcentrationItem(BaseModel):
    symbol: str
    name: str
    market: str
    currency: Currency
    native_market_value: str
    base_market_value: str
    weight_pct: str
    native_unrealized_pnl: str | None = None
    base_unrealized_pnl: str | None = None
    concentration_warning: bool = False


class ReturnBreakdown(BaseModel):
    """观察口径收益拆解；任一持仓/账户缺少有效汇率或报价时对应汇总项为 None，不伪造零值。"""

    complete: bool
    unrealized_pnl: str | None = None
    realized_pnl: str | None = None
    dividend_income: str | None = None
    standalone_fees: str | None = None
    total_observation_return: str | None = None
    known_unrealized_pnl: str
    known_realized_pnl: str
    known_dividend_income: str
    known_standalone_fees: str
    warnings: list[str] = Field(default_factory=list)


class NavTrendPoint(BaseModel):
    snapshot_id: str
    generated_at: AwareDatetime
    complete: bool
    net_asset_value: str | None = None
    known_net_asset_value: str
    interval_pnl: str | None = None
    external_net_flow: str | None = None
    previous_snapshot_id: str | None = None
    external_flow_count: int = 0
    comparison_status: str = "UNKNOWN"


class DrawdownPoint(BaseModel):
    snapshot_id: str
    generated_at: AwareDatetime
    segment_id: str
    net_asset_value: str
    normalized_nav: str
    high_water_mark: str
    drawdown_pct: str


class DrawdownSummary(BaseModel):
    snapshot_count: int
    complete_snapshot_count: int
    max_drawdown_pct: str | None = None
    peak_nav: str | None = None
    trough_nav: str | None = None
    peak_at: AwareDatetime | None = None
    trough_at: AwareDatetime | None = None
    min_nav: str | None = None
    max_nav: str | None = None
    cumulative_interval_pnl: str | None = None
    comparable_intervals: int = 0
    current_drawdown_pct: str | None = None
    recovery_status: Literal[
        "RECOVERED", "UNDERWATER", "INSUFFICIENT", "DATA_GAP", "NO_DRAWDOWN"
    ] = "INSUFFICIENT"
    recovery_days: int | None = None
    included_snapshots: int = 0
    excluded_intervals: int = 0
    recovery_at: AwareDatetime | None = None
    points: list[DrawdownPoint] = Field(default_factory=list)


class AnalyticsOverviewResponse(BaseModel):
    base_currency: Currency
    checked_at: AwareDatetime
    observation_only: Literal[True] = True
    complete: bool
    net_asset_value: str | None = None
    known_net_asset_value: str
    cash_balance: str | None = None
    known_cash_balance: str
    market_value: str | None = None
    known_market_value: str
    position_ratio_pct: str | None = None
    cash_ratio_pct: str | None = None
    total_accounts: int
    valued_accounts: int
    total_positions: int
    hhi_index: str | None = None
    top_holding_pct: str | None = None
    returns: ReturnBreakdown
    by_currency: list[AllocationBucket] = Field(default_factory=list)
    by_market: list[AllocationBucket] = Field(default_factory=list)
    by_account: list[AllocationBucket] = Field(default_factory=list)
    top_positions: list[PositionConcentrationItem] = Field(default_factory=list)
    nav_trend: list[NavTrendPoint] = Field(default_factory=list)
    drawdown: DrawdownSummary
    warnings: list[str] = Field(default_factory=list)
