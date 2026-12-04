"""策略观察台账契约。

一条观察 = 一次回测的冻结结果。参数里必须带上样本上限与复权口径，否则「收益 20%」
这种数字没有可比性；`strategy` 目前只有 `ma_cross`，保留字段是为了多策略并行观察。
"""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from cross_market.modules.analytics.application.backtest_schemas import (
    BacktestMetrics,
    BacktestRequest,
)
from cross_market.modules.market_data.application.history_schemas import HistoryAdjustment
from cross_market.shared.identifiers import EntityId

StrategyKey = Literal["ma_cross"]


class ObservationSaveRequest(BacktestRequest):
    """跑一次回测并落库。`request_id` 用于幂等，重复提交不会产生第二条记录。"""

    request_id: EntityId
    label: str = Field(default="", max_length=80)
    note: str = Field(default="", max_length=500)


class ObservationParamsEcho(BaseModel):
    fast: int
    slow: int
    limit: int
    adjustment: HistoryAdjustment
    fee_rate: str
    slippage_rate: str
    initial_cash: str


class StrategyObservationDTO(BaseModel):
    id: str
    request_id: str
    symbol: str
    market: Literal["CN", "HK", "US"]
    currency: Literal["CNY", "HKD", "USD"]
    strategy: StrategyKey
    label: str
    note: str
    params: ObservationParamsEcho
    metrics: BacktestMetrics
    data_source: str
    bars_used: int
    from_date: date
    to_date: date
    open_position: bool
    created_at: datetime
    observation_only: Literal[True] = True


class ObservationListResponse(BaseModel):
    items: list[StrategyObservationDTO]
    total: int
