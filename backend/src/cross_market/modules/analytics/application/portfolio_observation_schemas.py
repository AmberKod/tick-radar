"""组合回测观察台账契约。

一条组合观察 = 一次组合回测的冻结结果。之所以把 `legs`、`assets`、`benchmark` 整体
存进 DTO，是因为台账的主要用途是**并排对比多个配置**：只有指标没有标的与权重，
看的人无法回答「这两条记录差在哪」。
"""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from cross_market.modules.analytics.application.backtest_schemas import (
    BacktestParamsEcho,
    StrategyKey,
)
from cross_market.modules.analytics.application.portfolio_backtest_schemas import (
    PortfolioAssetDTO,
    PortfolioBacktestRequest,
    PortfolioBenchmark,
    PortfolioMetrics,
    RebalanceKey,
    WeightMode,
)
from cross_market.shared.identifiers import EntityId


class PortfolioObservationSaveRequest(PortfolioBacktestRequest):
    """跑一次组合回测并落库；`request_id` 用于幂等，重复提交返回已有记录。"""

    request_id: EntityId
    label: str = Field(default="", max_length=80)
    note: str = Field(default="", max_length=500)


class PortfolioObservationLeg(BaseModel):
    symbol: str
    # 冻结的是**目标权重**（小数），不是期末漂移后的实际权重。
    weight: str
    # 该标的实际生效的策略。0020 之前的记录没有这一项，读取时用记录级策略补齐
    # （当时所有标的都只能跟随记录级策略，补齐是等价还原，不是猜测）。
    strategy: StrategyKey


class PortfolioObservationParamsEcho(BacktestParamsEcho):
    limit: int
    adjustment: str
    weight_mode: WeightMode
    rebalance: RebalanceKey


class PortfolioObservationDTO(BaseModel):
    id: str
    request_id: str
    label: str
    note: str
    # 记录级**默认**策略（逐标的策略见 `legs[].strategy` / `assets[].strategy`）。
    strategy: StrategyKey
    weight_mode: WeightMode
    rebalance: RebalanceKey
    adjustment: str
    currency: Literal["CNY", "HKD", "USD"]
    legs: list[PortfolioObservationLeg]
    params: PortfolioObservationParamsEcho
    metrics: PortfolioMetrics
    benchmark: PortfolioBenchmark
    assets: list[PortfolioAssetDTO]
    from_date: date
    to_date: date
    trading_days: int
    created_at: datetime
    observation_only: Literal[True] = True


class PortfolioObservationListResponse(BaseModel):
    items: list[PortfolioObservationDTO]
    total: int
