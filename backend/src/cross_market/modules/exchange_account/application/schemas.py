"""Bitget 合约账户只读持仓快照的契约。

只暴露只读观察所需字段：数值一律保留平台原文，缺失为 None；不计算保证金率、
不换算盈亏口径、不推断未声明字段语义，也不包含任何交易能力。
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

DISCLOSURE = (
    "Bitget USDT 永续合约账户只读持仓快照，非真实股票；数值为平台原文，"
    "未做保证金/盈亏口径换算。永续合约含杠杆与强制平仓风险，价格可能剧烈波动，"
    "仅供观察，不构成投资建议。"
)
WARNING = "私有接口只读快照，非实时推送；账户模式与字段口径未逐一验收"
STALE_WARNING = "接收龄超过阈值，持仓快照已降级为 STALE"


class ExchangeAccountError(BaseModel):
    code: str
    message: str


class ExchangePositionDTO(BaseModel):
    symbol: str
    hold_side: Literal["long", "short"]
    margin_coin: str
    total: str
    available: str | None = None
    locked: str | None = None
    open_price_avg: str
    mark_price: str
    unrealized_pl: str
    leverage: str
    margin_size: str | None = None
    position_balance: str | None = None
    achieved_profits: str | None = None
    liquidation_price: str | None = None
    margin_mode: str | None = None
    pos_mode: str | None = None
    margin_ratio: str | None = None
    profit_rate: str | None = None
    mmr: str | None = None
    break_even_price: str | None = None
    position_status: str | None = None
    # 平台原文 13 位毫秒时间戳；语义（开仓时间等）未在系统内二次推断。
    c_time_raw: str | None = None
    open_time_utc: datetime | None = None
    u_time_raw: str | None = None


class ExchangeAccountSummaryDTO(BaseModel):
    margin_coin: str
    account_equity: str
    available: str | None = None
    unrealized_pl: str | None = None
    crossed_risk_rate: str | None = None
    usdt_equity: str | None = None
    max_transfer_out: str | None = None
    margin_ratio: str | None = None
    position_value: str | None = None
    mmr: str | None = None
    effective_equity: str | None = None


class ExchangePositionsResponse(BaseModel):
    venue: Literal["BITGET"] = "BITGET"
    product_type: Literal["USDT-FUTURES"] = "USDT-FUTURES"
    account_mode: Literal["CLASSIC", "UTA"] = "CLASSIC"
    source: Literal["bitget_usdt_futures_private"] = "bitget_usdt_futures_private"
    configured: bool = False
    account: ExchangeAccountSummaryDTO | None = None
    positions: list[ExchangePositionDTO] = Field(default_factory=list)
    received_at: datetime | None = None
    attempted_at: datetime | None = None
    cache_age_seconds: float | None = None
    quality_status: Literal["UNKNOWN", "STALE", "UNAVAILABLE", "INVALID"] = "UNAVAILABLE"
    observation_only: Literal[True] = True
    disclosure: str = DISCLOSURE
    error: ExchangeAccountError | None = None
    warnings: list[str] = Field(
        default_factory=lambda: [WARNING, "只读展示，不含交易能力", "不构成投资建议"]
    )
    checked_at: datetime
