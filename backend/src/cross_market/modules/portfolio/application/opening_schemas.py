"""期初存量建仓契约：把已有持仓按用户填写的成本价一次性搬进账本。

与 CSV 导入的区别不是「能不能批量」，而是**入金总额由系统反推**：用户只填每个标的的
股数与成本价，入金金额 = 成本合计 + 费用合计 + 期初现金。这样搬存量持仓时不用自己
算一遍总额，也不会出现「入金和买入对不上」的悬空现金。
"""

from datetime import UTC, datetime
from decimal import Decimal

from pydantic import AwareDatetime, Field, field_validator, model_validator

from cross_market.modules.portfolio.application.schemas import (
    Number,
    PortfolioEntry,
    StrictModel,
    Timestamp,
)
from cross_market.shared.identifiers import EntityId

MAX_OPENING_POSITIONS = 50
MAX_OPENING_NOTE = 500


class OpeningPosition(StrictModel):
    security_id: EntityId
    # 数量按「股/份」而非手数，与逐笔录入口径一致；沪深京与港股必须是整数。
    quantity: Number
    price: Number
    fee: Number = "0.00000000"
    tax: Number = "0.00000000"

    @model_validator(mode="after")
    def positive(self):
        if Decimal(self.quantity) <= 0 or Decimal(self.price) <= 0:
            raise ValueError("建仓数量与成本价必须大于0")
        return self


class PortfolioOpeningCreate(StrictModel):
    request_id: EntityId
    # 入参用 AwareDatetime：Timestamp 的 BeforeValidator 只接受 datetime，JSON 里的字符串会炸。
    occurred_at: AwareDatetime
    cash: Number = "0.00000000"
    note: str = Field(default="", strict=True, max_length=MAX_OPENING_NOTE)
    positions: list[OpeningPosition] = Field(
        min_length=1, max_length=MAX_OPENING_POSITIONS, strict=False
    )

    @field_validator("occurred_at")
    @classmethod
    def past(cls, value):
        if value > datetime.now(UTC):
            raise ValueError("不允许未来流水")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def distinct(self):
        seen = {item.security_id for item in self.positions}
        if len(seen) != len(self.positions):
            raise ValueError("同一标的不能在建仓清单中出现两次，请合并为一行")
        if not self.note.strip():
            self.note = ""
        else:
            self.note = self.note.strip()
        return self


class OpeningPositionResult(StrictModel):
    security_id: str
    symbol: str | None
    security_name: str | None
    entry_id: str
    quantity: str
    price: str
    fee: str
    tax: str
    # 该标的占用的资金 = 数量×成本价 + 手续费 + 税费。
    cost: str


class PortfolioOpeningResult(StrictModel):
    account_id: str
    currency: str
    replayed: bool
    occurred_at: Timestamp
    position_count: int
    cost_total: str
    fee_total: str
    cash: str
    deposit_total: str
    deposit: PortfolioEntry
    positions: list[OpeningPositionResult]
