"""参数网格寻优与样本外验证契约。

设计取舍：

- 网格用**显式取值列表**而不是 start/stop/step，前端给什么就搜什么，避免后端替用户
  决定「步长应该是多少」；
- 组合数有硬上限（120），超出直接 422，不让一次请求把 CPU 跑满；
- 排序只吃**样本内**指标，样本外只做检验；响应里两段并列展示，谁也不能只贴一半。
"""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from cross_market.modules.analytics.application.backtest_schemas import (
    BacktestMetrics,
    StrategyKey,
)
from cross_market.modules.analytics.domain.backtest_grid import MAX_COMBINATIONS, RankBy
from cross_market.modules.market_data.application.history_schemas import HistoryAdjustment

Verdict = Literal["positive", "weaker", "negative"]


def unique_int_in_range(values: list[int], low: int, high: int, label: str) -> list[int]:
    """去重并保序，同时逐项校验范围；空列表视为参数缺失。"""
    cleaned: list[int] = []
    for value in values:
        if value < low or value > high:
            raise ValueError(f"{label}取值需在 {low}–{high} 之间，收到 {value}")
        if value not in cleaned:
            cleaned.append(value)
    if not cleaned:
        raise ValueError(f"{label}至少需要一个取值")
    return cleaned


def unique_thresholds(values: list[Decimal], label: str = "RSI 阈值") -> list[Decimal]:
    """RSI 阈值去重并校验 0–100；开区间，端点没有意义。"""
    cleaned: list[Decimal] = []
    for value in values:
        if not (Decimal(0) < value < Decimal(100)):
            raise ValueError(f"{label}需在 0–100 之间，收到 {value}")
        if value not in cleaned:
            cleaned.append(value)
    if not cleaned:
        raise ValueError(f"{label}至少需要一个取值")
    return cleaned


class BacktestGridRequest(BaseModel):
    strategy: StrategyKey = "ma_cross"
    symbol: str = Field(min_length=3, max_length=40)
    # 网格需要足够长的样本才切得出有意义的样本外段，下限比单次回测高。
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
    def _combination_budget(self) -> "BacktestGridRequest":
        if self.strategy == "ma_cross":
            total = len(self.fast_values) * len(self.slow_values)
        else:
            total = (
                len(self.rsi_period_values)
                * len(self.oversold_values)
                * len(self.overbought_values)
            )
        if total > MAX_COMBINATIONS:
            raise ValueError(
                f"参数组合数 {total} 超过上限 {MAX_COMBINATIONS}，请减少取值或缩短网格"
            )
        return self


class GridParams(BaseModel):
    strategy: StrategyKey
    fast: int | None = None
    slow: int | None = None
    rsi_period: int | None = None
    oversold: str | None = None
    overbought: str | None = None


class GridSplit(BaseModel):
    # 样本内占比，百分数字符串（如 70.00 表示前 70% 做样本内）。
    ratio_pct: str
    in_sample_bars: int
    out_sample_bars: int
    in_sample_from: date
    in_sample_to: date
    out_sample_from: date
    out_sample_to: date


class GridSummary(BaseModel):
    combinations: int
    rejected: int
    rejected_reasons: list[str]
    evaluated: int
    rank_by: RankBy
    top_n: int


class GridBenchmark(BaseModel):
    in_sample_return_pct: str
    out_sample_return_pct: str
    note: str


class GridCandidate(BaseModel):
    rank: int
    params: GridParams
    in_sample: BacktestMetrics
    out_sample: BacktestMetrics
    # 样本内 - 样本外（正数表示衰减），用于一眼看出排名有没有延续。
    return_decay_pct: str
    # 样本外收益 - 同期买入持有收益，正数才算真的跑赢。
    out_sample_excess_pct: str


class BacktestGridResponse(BaseModel):
    strategy: StrategyKey
    symbol: str
    market: Literal["CN", "HK", "US"]
    currency: Literal["CNY", "HKD", "USD"]
    adjustment: HistoryAdjustment
    data_source: str
    bars_used: int
    from_date: date
    to_date: date
    split: GridSplit
    grid: GridSummary
    benchmark: GridBenchmark
    best: GridCandidate
    candidates: list[GridCandidate]
    verdict: Verdict
    observation_only: Literal[True] = True
    lookahead_guard: str
    warnings: list[str]
