"""组合收益归因契约（冻结观察快照口径）。

归因只回答一个问题：两个可比较的冻结快照之间，净资产的变化里有多少来自
**价格**、多少来自**交易换手与现金**、多少来自**汇率重估**、还有多少**无法解释**。

金额一律用字符串承载十进制，避免 JSON 浮点丢精度；`residual` 故意保留并显式暴露，
任何对不上的部分都必须能被看见，而不是被均摊进价格贡献里。
"""

from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

from cross_market.modules.analytics.application.schemas import Currency

AttributionStatus = Literal["ok", "unavailable"]


class AttributionWindow(BaseModel):
    """归因窗口：起止快照与净资产变化。"""

    start_snapshot_id: str
    start_generated_at: AwareDatetime
    end_snapshot_id: str
    end_generated_at: AwareDatetime
    start_nav: str
    end_nav: str
    nav_change: str
    external_net_flow: str | None = None
    observed_return: str | None = None
    observed_return_pct: str | None = None


class AttributionContribution(BaseModel):
    """单标的归因。`price_effect + trade_effect` 恒等于 `base_change`（均为折算后本币）。"""

    symbol: str
    name: str
    market: str
    currency: str
    base_change: str
    price_effect: str
    trade_effect: str
    weight_pct: str | None = None
    price_change_pct: str | None = None
    start_quantity: str
    end_quantity: str
    still_held: bool
    note: str | None = None


class AttributionBreakdown(BaseModel):
    """四类贡献 + 残差。`price + trade + cash + fx + residual` 恒等于 `nav_change`。"""

    price_effect: str
    trade_effect: str
    cash_effect: str
    fx_effect: str
    residual: str


class AttributionCoverage(BaseModel):
    accounts_total: int
    accounts_attributed: int
    symbols_total: int
    symbols_attributed: int
    missing_price_symbols: int = 0


class AttributionResponse(BaseModel):
    base_currency: Currency
    checked_at: AwareDatetime
    observation_only: Literal[True] = True
    status: AttributionStatus
    reason: str | None = None
    window: AttributionWindow | None = None
    breakdown: AttributionBreakdown | None = None
    contributions: list[AttributionContribution] = Field(default_factory=list)
    coverage: AttributionCoverage | None = None
    warnings: list[str] = Field(default_factory=list)
