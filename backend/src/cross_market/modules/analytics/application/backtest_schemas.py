"""历史回测契约。

所有金额与比率都用字符串承载，避免 JSON 浮点丢精度；`lookahead_guard` 把
「信号取自 t 收盘、成交在 t+1 开盘」这条时序约定写进契约本身，便于前端直接展示。
"""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from cross_market.modules.market_data.application.history_schemas import HistoryAdjustment


class BacktestRequest(BaseModel):
    symbol: str = Field(min_length=3, max_length=40)
    limit: int = Field(default=250, ge=60, le=640)
    adjustment: HistoryAdjustment = "raw"
    fast: int = Field(default=5, ge=2, le=60)
    slow: int = Field(default=20, ge=3, le=250)
    fee_rate: Decimal = Field(default=Decimal("0.0003"), ge=0, le=Decimal("0.01"))
    slippage_rate: Decimal = Field(default=Decimal("0.0005"), ge=0, le=Decimal("0.02"))
    initial_cash: Decimal = Field(default=Decimal("100000"), gt=0, le=Decimal("1000000000"))

    @model_validator(mode="after")
    def _ordered_windows(self) -> "BacktestRequest":
        if self.fast >= self.slow:
            raise ValueError("快线窗口必须小于慢线窗口")
        if self.slow + 2 > self.limit:
            raise ValueError("样本上限必须大于慢线窗口 + 2")
        return self


class BacktestParamsEcho(BaseModel):
    fast: int
    slow: int
    fee_rate: str
    slippage_rate: str
    initial_cash: str


class BacktestTradeDTO(BaseModel):
    entry_date: date
    exit_date: date
    entry_price: str
    exit_price: str
    return_pct: str
    holding_bars: int


class BacktestEquityPoint(BaseModel):
    date: date
    equity: str


class BacktestMetrics(BaseModel):
    total_return_pct: str
    annualized_return_pct: str | None = None
    max_drawdown_pct: str
    sharpe: str | None = None
    win_rate_pct: str | None = None
    exposure_pct: str
    trade_count: int
    final_equity: str


class BacktestResponse(BaseModel):
    symbol: str
    market: Literal["CN", "HK", "US"]
    currency: Literal["CNY", "HKD", "USD"]
    adjustment: HistoryAdjustment
    data_source: str
    bars_used: int
    from_date: date
    to_date: date
    params: BacktestParamsEcho
    metrics: BacktestMetrics
    open_position: bool
    trades: list[BacktestTradeDTO]
    equity: list[BacktestEquityPoint]
    observation_only: Literal[True] = True
    lookahead_guard: str
    warnings: list[str]
