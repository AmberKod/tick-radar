"""VaR / CVaR 与情景压力测试契约。

只回答两个问题：**样本内最差 5% / 1% 的交易日长什么样**，
以及**如果明天整体跌 X%，我的持仓会少多少钱**。

`var_return_pct` / `cvar_return_pct` 是**带符号**收益（负数代表损失），
`var_loss_amount` / `cvar_loss_amount` 才是正的损失金额，两者不要混用。
"""

from datetime import date
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

from cross_market.modules.analytics.application.schemas import Currency

StressStatus = Literal["ok", "partial", "unavailable"]


class StressWindow(BaseModel):
    requested_bars: int
    samples: int
    from_date: date | None = None
    to_date: date | None = None
    min_required_samples: int


class VarEstimate(BaseModel):
    """历史模拟法单日风险估计。"""

    confidence_pct: str
    horizon_days: Literal[1] = 1
    method: Literal["historical_simulation"] = "historical_simulation"
    var_return_pct: str
    var_loss_amount: str
    cvar_return_pct: str
    cvar_loss_amount: str
    tail_days: int
    worst_return_pct: str
    worst_date: date


class StressScenarioImpact(BaseModel):
    """线性情景冲击：`impact_amount` 为负数代表市值减少。"""

    key: str
    label: str
    description: str
    shock_pct: str
    impact_amount: str
    impact_pct_of_market_value: str


class StressTestResponse(BaseModel):
    base_currency: Currency
    checked_at: AwareDatetime | None = None
    observation_only: Literal[True] = True
    status: StressStatus
    reason: str | None = None
    window: StressWindow
    confidence_pct: str
    market_value: str | None = None
    coverage_weight_pct: str | None = None
    var: VarEstimate | None = None
    scenarios: list[StressScenarioImpact] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
