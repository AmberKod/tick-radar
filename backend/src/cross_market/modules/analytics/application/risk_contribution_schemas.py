"""组合波动率与风险贡献契约。

回答一个问题：组合当前的波动里，**哪只持仓贡献了多少**。
全部数值都是「历史样本口径」的统计估计，不是风险预测，也不是仓位建议。

状态只有三档：
- `ok`：所有有市值的持仓都拿到了足够历史，权重合计覆盖完整；
- `partial`：部分持仓取不到历史或估值，已显式剔除并给出原因，覆盖权重单独列出；
- `unavailable`：连共同交易日都不够，直接给原因，不返回编造的数字。
"""

from datetime import date
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

from cross_market.modules.analytics.application.schemas import Currency

RiskContributionStatus = Literal["ok", "partial", "unavailable"]


class RiskContributionWindow(BaseModel):
    """样本窗口：请求根数、实际共同交易日与起止日期。"""

    requested_bars: int
    samples: int
    from_date: date | None = None
    to_date: date | None = None
    min_required_samples: int


class RiskContributionPortfolio(BaseModel):
    """组合层面：年化波动、无相关性基准、分散化比率与权重覆盖。"""

    annualized_volatility_pct: str | None = None
    weighted_average_volatility_pct: str | None = None
    diversification_ratio: str | None = None
    coverage_weight_pct: str | None = None
    holdings_total: int = 0
    holdings_included: int = 0


class RiskContributionHolding(BaseModel):
    """单标的：权重、年化波动、对组合的边际贡献与占比。

    `contribution_pct` 为占组合波动的百分比，纳入计算的标的合计恰为 100%
    （四舍五入后可能有 ±0.01 的显示误差）。
    """

    symbol: str
    name: str
    currency: str
    weight_pct: str | None = None
    annualized_volatility_pct: str | None = None
    beta: str | None = None
    risk_contribution_pct: str | None = None
    samples: int = 0
    data_source: str | None = None
    adjustment: str | None = None
    included: bool = True
    excluded_reason: str | None = None


class RiskContributionResponse(BaseModel):
    base_currency: Currency
    checked_at: AwareDatetime | None = None
    observation_only: Literal[True] = True
    status: RiskContributionStatus
    reason: str | None = None
    window: RiskContributionWindow
    # 收益率按各自原币计算，汇率风险不在本口径内，字段写死为 False 以便前端披露。
    fx_included: Literal[False] = False
    portfolio: RiskContributionPortfolio
    holdings: list[RiskContributionHolding] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
