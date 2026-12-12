"""组合层网格寻优与样本外验证契约。

设计取舍（与单票网格保持同一套原则，另加组合特有的三条）：

- 网格用**显式取值列表**，组合数有硬上限（`MAX_COMBINATIONS`）；
- 排序只吃**样本内**指标，样本外只做检验，响应里两段并列展示；
- **再平衡频率与权重模式不参与寻优**：它们是结构性选择，不是拟合参数。
  把它们塞进网格会让「样本内最优」变成「样本内最优的再平衡频率」，样本外几乎没有延续性；
- **异构组合按两套轴同时展开**：参数是全局一套，均线与 RSI 的选择互相影响，
  组合数上限会直接拦住「两套轴相乘爆炸」的请求；
- 样本外只回报**最优那组**的逐标的贡献：其余候选只看指标，
  否则响应体积会随 top_n × 标的数膨胀。
"""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from cross_market.modules.analytics.application.backtest_grid_schemas import (
    GridParams,
    GridSplit,
    unique_int_in_range,
    unique_thresholds,
)
from cross_market.modules.analytics.application.backtest_schemas import StrategyKey
from cross_market.modules.analytics.application.portfolio_backtest_schemas import (
    MAX_LEGS,
    PortfolioAssetDTO,
    PortfolioLeg,
    PortfolioMetrics,
    RebalanceKey,
    WeightMode,
    check_leg_weights,
)
from cross_market.modules.analytics.domain.backtest_grid import (
    MAX_COMBINATIONS,
    RankBy,
)
from cross_market.modules.market_data.application.history_schemas import HistoryAdjustment

Verdict = Literal["positive", "weaker", "negative"]


class PortfolioGridRequest(BaseModel):
    strategy: StrategyKey = "ma_cross"
    symbols: list[PortfolioLeg] = Field(min_length=2, max_length=MAX_LEGS)
    # 结构性选择：整个网格共用一套，不参与寻优。
    weight_mode: WeightMode = "signal"
    rebalance: RebalanceKey = "monthly"
    # 网格要切出两段，下限比单次组合回测高。
    limit: int = Field(default=400, ge=120, le=640)
    adjustment: HistoryAdjustment = "raw"
    fast_values: list[int] = Field(default_factory=lambda: [3, 5, 10, 20])
    slow_values: list[int] = Field(default_factory=lambda: [20, 30, 60])
    rsi_period_values: list[int] = Field(default_factory=lambda: [7, 14, 21])
    oversold_values: list[Decimal] = Field(default_factory=lambda: [Decimal("20"), Decimal("30")])
    overbought_values: list[Decimal] = Field(default_factory=lambda: [Decimal("70"), Decimal("80")])
    split_ratio: Decimal = Field(default=Decimal("0.7"), gt=Decimal("0.4"), lt=Decimal("0.9"))
    rank_by: RankBy = "total_return"
    top_n: int = Field(default=10, ge=1, le=20)
    fee_rate: Decimal = Field(default=Decimal("0.0003"), ge=0, le=Decimal("0.01"))
    slippage_rate: Decimal = Field(default=Decimal("0.0005"), ge=0, le=Decimal("0.02"))
    initial_cash: Decimal = Field(default=Decimal("100000"), gt=0, le=Decimal("1000000000"))

    @field_validator("fast_values")
    @classmethod
    def _fast(cls, values: list[int]) -> list[int]:
        return unique_int_in_range(values, 2, 60, "快线窗口")

    @field_validator("slow_values")
    @classmethod
    def _slow(cls, values: list[int]) -> list[int]:
        return unique_int_in_range(values, 3, 250, "慢线窗口")

    @field_validator("rsi_period_values")
    @classmethod
    def _period(cls, values: list[int]) -> list[int]:
        return unique_int_in_range(values, 2, 120, "RSI 周期")

    @field_validator("oversold_values", "overbought_values")
    @classmethod
    def _thresholds(cls, values: list[Decimal]) -> list[Decimal]:
        return unique_thresholds(values)

    @model_validator(mode="after")
    def _legs(self) -> "PortfolioGridRequest":
        check_leg_weights(self.symbols)
        return self

    @property
    def strategies(self) -> list[str]:
        """组合实际会跑到的策略（已解析「跟随默认」）。"""
        return sorted({leg.strategy or self.strategy for leg in self.symbols})

    @model_validator(mode="after")
    def _combination_budget(self) -> "PortfolioGridRequest":
        total = 1
        if "ma_cross" in self.strategies:
            total *= len(self.fast_values) * len(self.slow_values)
        if "rsi_reversal" in self.strategies:
            total *= (
                len(self.rsi_period_values)
                * len(self.oversold_values)
                * len(self.overbought_values)
            )
        if total > MAX_COMBINATIONS:
            hint = (
                "异构组合会同时搜索均线与 RSI 两套参数，组合数相乘很快超限"
                if len(self.strategies) > 1
                else "请减少取值或缩短网格"
            )
            raise ValueError(
                f"参数组合数 {total} 超过上限 {MAX_COMBINATIONS}，{hint}"
            )
        return self


class PortfolioGridSummary(BaseModel):
    combinations: int
    rejected: int
    rejected_reasons: list[str]
    evaluated: int
    rank_by: RankBy
    top_n: int
    # 组合里实际跑到的策略；异构组合下 length > 1。
    strategies: list[StrategyKey]


class PortfolioGridBenchmark(BaseModel):
    in_sample_return_pct: str
    out_sample_return_pct: str
    note: str


class PortfolioGridCandidate(BaseModel):
    rank: int
    params: GridParams
    in_sample: PortfolioMetrics
    out_sample: PortfolioMetrics
    # 样本内 - 样本外（正数表示衰减）。
    return_decay_pct: str
    # 样本外收益 - 同期等权买入持有，正数才算真的跑赢。
    out_sample_excess_pct: str


class PortfolioGridResponse(BaseModel):
    # 请求级**默认**策略；逐标的生效策略见 `best_out_sample_assets[].strategy`。
    strategy: StrategyKey
    weight_mode: WeightMode
    rebalance: RebalanceKey
    adjustment: HistoryAdjustment
    currency: Literal["CNY", "HKD", "USD"]
    from_date: date
    to_date: date
    trading_days: int
    split: GridSplit
    grid: PortfolioGridSummary
    benchmark: PortfolioGridBenchmark
    best: PortfolioGridCandidate
    candidates: list[PortfolioGridCandidate]
    # 最优参数在样本外段的逐标的贡献，用来判断「是不是靠某一个标的撑起来的」。
    best_out_sample_assets: list[PortfolioAssetDTO]
    verdict: Verdict
    observation_only: Literal[True] = True
    lookahead_guard: str
    warnings: list[str]
