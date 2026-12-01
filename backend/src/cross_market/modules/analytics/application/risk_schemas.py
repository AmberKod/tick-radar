"""组合风险与暴露契约。

每个旗标只有四种状态：alert（已触发）、watch（接近阈值）、ok（有完整证据且正常）、
unavailable（缺少数据证据）。缺数据一律显式标 unavailable，绝不伪装成 ok 或零。
"""

from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

from cross_market.modules.analytics.application.schemas import AllocationBucket, Currency

RiskFlagKey = Literal[
    "position_concentration",
    "sector_concentration",
    "drawdown",
    "stop_loss",
    "price_quality",
]
RiskFlagStatus = Literal["alert", "watch", "ok", "unavailable"]


class RiskFlag(BaseModel):
    key: RiskFlagKey
    label: str
    status: RiskFlagStatus
    detail: str
    metrics: dict[str, str] = Field(default_factory=dict)


class RiskCoverage(BaseModel):
    """价格覆盖：缺价与过期价分别计数，同一持仓只计一次。"""

    total_positions: int
    priced_positions: int
    missing_price: int
    stale_price: int


class PortfolioRiskResponse(BaseModel):
    base_currency: Currency
    checked_at: AwareDatetime
    observation_only: Literal[True] = True
    complete: bool
    flags: list[RiskFlag]
    by_market: list[AllocationBucket] = Field(default_factory=list)
    by_currency: list[AllocationBucket] = Field(default_factory=list)
    coverage: RiskCoverage
    warnings: list[str] = Field(default_factory=list)
