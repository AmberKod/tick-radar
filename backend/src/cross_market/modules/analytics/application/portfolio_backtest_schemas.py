"""组合级回测契约。

与单票回测（`backtest_schemas.py`）刻意保持同一套字符串金额/比率口径：
JSON 里不出现浮点，前端拿到的就是后端算出来的十进制结果。

权重用**小数**（0.4 = 40%），不是百分数——契约里只允许一种表达，
避免前端传 40、后端当 0.4 或反之这种「静默差 100 倍」的事故。
"""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from cross_market.modules.analytics.application.backtest_schemas import (
    BacktestParamsEcho,
    StrategyKey,
)
from cross_market.modules.market_data.application.history_schemas import HistoryAdjustment

WeightMode = Literal["signal", "static"]
RebalanceKey = Literal["none", "weekly", "monthly", "quarterly"]

MAX_LEGS = 8


class PortfolioLeg(BaseModel):
    symbol: str = Field(min_length=3, max_length=40)
    weight: Decimal = Field(gt=0, le=1)
    # 该标的自己的策略；留空则跟随请求级 `strategy`。异构组合（A 跑均线、B 跑 RSI）
    # 就是靠这一项，参数（均线窗口 / RSI 周期）仍是全局一套。
    strategy: StrategyKey | None = None

    @field_validator("symbol")
    @classmethod
    def _normalize(cls, value: str) -> str:
        return value.strip().upper()


def check_leg_weights(legs: list[PortfolioLeg]) -> None:
    """标的不得重复、目标权重合计不得超过 100%。单次回测与网格寻优共用。"""
    seen: set[str] = set()
    total = Decimal(0)
    for leg in legs:
        if leg.symbol in seen:
            raise ValueError(f"标的 {leg.symbol} 重复出现，同一标的只能有一个目标权重")
        seen.add(leg.symbol)
        total += leg.weight
    if total > Decimal(1):
        raise ValueError("目标权重合计不能超过 1（差额留作现金）")


class PortfolioBacktestRequest(BaseModel):
    strategy: StrategyKey = "ma_cross"
    # 每个标的都要单独取一次历史日线，条数上限压住单次请求的取数耗时。
    symbols: list[PortfolioLeg] = Field(min_length=2, max_length=MAX_LEGS)
    weight_mode: WeightMode = "signal"
    rebalance: RebalanceKey = "monthly"
    limit: int = Field(default=400, ge=60, le=640)
    adjustment: HistoryAdjustment = "raw"
    fast: int = Field(default=5, ge=2, le=60)
    slow: int = Field(default=20, ge=3, le=250)
    rsi_period: int = Field(default=14, ge=2, le=120)
    oversold: Decimal = Field(default=Decimal("30"), gt=0, lt=100)
    overbought: Decimal = Field(default=Decimal("70"), gt=0, lt=100)
    fee_rate: Decimal = Field(default=Decimal("0.0003"), ge=0, le=Decimal("0.01"))
    slippage_rate: Decimal = Field(default=Decimal("0.0005"), ge=0, le=Decimal("0.02"))
    initial_cash: Decimal = Field(default=Decimal("100000"), gt=0, le=Decimal("1000000000"))

    @model_validator(mode="after")
    def _legs(self) -> "PortfolioBacktestRequest":
        check_leg_weights(self.symbols)
        return self

    @model_validator(mode="after")
    def _strategy_params(self) -> "PortfolioBacktestRequest":
        # 异构组合下各标的可能用不同策略，而参数只有一套：只校验**实际用到**的策略，
        # 未用到的策略参数是死配置，不该挡住整个请求。
        for strategy in sorted({leg.strategy or self.strategy for leg in self.symbols}):
            if strategy == "ma_cross":
                if self.fast >= self.slow:
                    raise ValueError("快线窗口必须小于慢线窗口")
                if self.slow + 2 > self.limit:
                    raise ValueError("样本上限必须大于慢线窗口 + 2")
                continue
            if self.oversold >= self.overbought:
                raise ValueError("RSI 超卖阈值必须小于超买阈值")
            if self.rsi_period + 2 > self.limit:
                raise ValueError("样本上限必须大于 RSI 周期 + 2")
        return self


class PortfolioMetrics(BaseModel):
    total_return_pct: str
    annualized_return_pct: str | None = None
    max_drawdown_pct: str
    volatility_pct: str | None = None
    sharpe: str | None = None
    turnover_pct: str | None = None
    cash_weight_avg_pct: str
    final_equity: str
    rebalance_count: int
    skipped_rebalances: int


class PortfolioAssetDTO(BaseModel):
    symbol: str
    # 该标的实际生效的策略（已解析请求级默认值），异构组合下各标的可能不同。
    strategy: StrategyKey
    market: Literal["CN", "HK", "US"]
    currency: Literal["CNY", "HKD", "USD"]
    target_weight_pct: str
    bars: int
    trade_count: int
    contribution_pct: str
    final_value: str
    stale_days: int
    max_stale_streak: int
    blocked_entries: int
    blocked_exits: int
    lot_unaffordable: int


class PortfolioBenchmark(BaseModel):
    label: str
    total_return_pct: str
    excess_pct: str


class PortfolioEquityPoint(BaseModel):
    date: date
    nav: str
    cash: str


class PortfolioBacktestResponse(BaseModel):
    # 请求级**默认**策略；每个标的实际生效的策略见 `assets[].strategy`
    # （异构组合下各标的可能不同，不能用这个字段代替逐标的策略）。
    strategy: StrategyKey
    weight_mode: WeightMode
    rebalance: RebalanceKey
    adjustment: HistoryAdjustment
    currency: Literal["CNY", "HKD", "USD"]
    start_date: date
    end_date: date
    trading_days: int
    params: BacktestParamsEcho
    metrics: PortfolioMetrics
    benchmark: PortfolioBenchmark
    assets: list[PortfolioAssetDTO]
    equity: list[PortfolioEquityPoint]
    observation_only: Literal[True] = True
    lookahead_guard: str
    warnings: list[str]
