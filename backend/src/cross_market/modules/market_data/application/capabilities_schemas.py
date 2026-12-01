"""数据能力只读契约的响应模型。

三层结构：`providers`（源配置与熔断健康）→ `datasets`（数据集 × 市场可用性）→
`priorities`（各场景当前实际会尝试的源顺序）。所有状态只从配置与进程内熔断快照推导，
不触发外部请求，也不包含密钥或代理明文。
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

# ok：有成功证据且当前可消费；degraded：前置优先源不可用但后续源可消费；
# unknown：从未被调用，缺少运行态证据；unconfigured：缺必要配置；
# unavailable：该场景当前没有任何可消费的源。
CapabilityStatus = Literal["ok", "degraded", "unknown", "unconfigured", "unavailable"]


class ProviderCapability(BaseModel):
    name: str
    label: str
    transport: Literal["REST", "WS", "REST+WS"]
    enabled: bool
    configured: bool
    proxy_configured: bool = False
    status: CapabilityStatus
    circuit_status: Literal["closed", "open", "half_open", "n/a"] = "n/a"
    consecutive_failures: int = 0
    cooldown_remaining_seconds: float = 0.0
    last_error_code: str | None = None
    last_success_seconds_ago: float | None = None
    # 聚合索引，仅供展示；具体「哪个市场由哪个源提供」只看 dataset_markets。
    datasets: list[str] = Field(default_factory=list)
    dataset_markets: dict[str, list[str]] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class DatasetMarketCapability(BaseModel):
    market: str
    status: CapabilityStatus
    source: str | None = None
    fallback_from: list[str] = Field(default_factory=list)
    note: str = ""


class DatasetCapability(BaseModel):
    name: str
    label: str
    status: CapabilityStatus
    markets: list[DatasetMarketCapability]
    warnings: list[str] = Field(default_factory=list)


class PriorityCapability(BaseModel):
    name: str
    order: list[str]


class CapabilitiesResponse(BaseModel):
    checked_at: datetime
    providers: list[ProviderCapability]
    datasets: list[DatasetCapability]
    priorities: list[PriorityCapability]
