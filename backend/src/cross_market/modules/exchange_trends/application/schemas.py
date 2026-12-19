"""Bitget / 币安全量 USDT 永续合约趋势观察的契约。

数值保留平台原文；1 小时/7 天涨跌幅由锚点价与最新价确定换算为百分比字符串，
锚点缺失时为 None（不补 0）。仅观察，不含交易能力。
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

DISCLOSURE = (
    "Bitget USDT 永续合约公开行情趋势观察，非真实股票；"
    "价格、成交量与资金费率为平台公开接口原文，涨跌幅按原文价格确定换算，"
    "1 小时/7 天变化基于公开 K 线锚点与最新价计算；"
    "7×24 交易无收盘概念，数据时效与展示授权未核验，含杠杆与强制平仓风险，"
    "仅供观察，不构成投资建议。"
)
DISCLOSURE_BINANCE = (
    "币安 USDⓈ-M USDT 永续合约公开行情趋势观察，覆盖加密合约与股票/商品类永续（TRADIFI），"
    "非真实股票、无股权与投票权；价格、成交量与资金费率为平台公开接口原文，"
    "1 小时/7 天变化基于公开 K 线锚点与最新价计算；"
    "7×24 交易无收盘概念，数据时效与展示授权未核验，含杠杆与强制平仓风险，"
    "仅供观察，不构成投资建议。"
)
WARNING = "公开接口观察快照，实时时效与展示授权尚未验收"
STALE_WARNING = "接收龄超过阈值，合约趋势快照已降级为 STALE"
BINANCE_EXTRA_WARNINGS = [
    "币安公开接口不提供全量持仓量（OI），该列留空不补数",
]


def disclosure_for_venue(venue: str) -> str:
    return DISCLOSURE_BINANCE if venue == "BINANCE" else DISCLOSURE


def warnings_for_venue(venue: str) -> list[str]:
    base = [
        WARNING,
        "1 小时/7 天变化基于锚点价计算，锚点缺失时显示为空，不补数",
        "不构成投资建议",
    ]
    if venue == "BINANCE":
        return [base[0], *BINANCE_EXTRA_WARNINGS, base[1], base[2]]
    return base


class ExchangeTrendsError(BaseModel):
    code: str
    message: str


class ExchangeTrendContractDTO(BaseModel):
    symbol: str
    last_price: str
    mark_price: str | None = None
    index_price: str | None = None
    change_5m_pct: str | None = None
    change_1h_pct: str | None = None
    change_24h_pct: str | None = None
    change_7d_pct: str | None = None
    high_24h: str | None = None
    low_24h: str | None = None
    open_24h: str | None = None
    usdt_volume_24h: str | None = None
    base_volume_24h: str | None = None
    funding_rate: str | None = None
    open_interest: str | None = None
    source_time_raw: str
    symbol_status: str | None = None
    contract_type: str | None = None


class ExchangeTrendsResponse(BaseModel):
    venue: Literal["BITGET", "BINANCE"] = "BITGET"
    product_type: Literal["USDT-FUTURES"] = "USDT-FUTURES"
    source: Literal["bitget_usdt_futures_public", "binance_usdm_futures_public"] = (
        "bitget_usdt_futures_public"
    )
    contracts: list[ExchangeTrendContractDTO] = Field(default_factory=list)
    anchors_5m_ready: int = 0
    anchors_1h_ready: int = 0
    anchors_7d_ready: int = 0
    received_at: datetime | None = None
    attempted_at: datetime | None = None
    cache_age_seconds: float | None = None
    quality_status: Literal["UNKNOWN", "STALE", "UNAVAILABLE", "INVALID"] = "UNAVAILABLE"
    observation_only: Literal[True] = True
    disclosure: str = DISCLOSURE
    error: ExchangeTrendsError | None = None
    warnings: list[str] = Field(
        default_factory=lambda: [
            WARNING,
            "1 小时/7 天变化基于锚点价计算，锚点缺失时显示为空，不补数",
            "不构成投资建议",
        ]
    )
    checked_at: datetime


class ExchangeTrendCandidateDTO(BaseModel):
    symbol: str
    created_at: datetime


class ExchangeTrendCandidatesResponse(BaseModel):
    venue: Literal["BITGET", "BINANCE"] = "BITGET"
    product_type: Literal["USDT-FUTURES"] = "USDT-FUTURES"
    candidates: list[ExchangeTrendCandidateDTO] = Field(default_factory=list)
    count: int = 0
    checked_at: datetime


class ExchangeTrendCandidateCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=2, max_length=40)
