from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from cross_market.shared.database import Base


class Security(Base):
    __tablename__ = "t_security"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    symbol: Mapped[str] = mapped_column(String(40), unique=True)
    market: Mapped[str] = mapped_column(String(2))
    exchange: Mapped[str] = mapped_column(String(10))
    security_type: Mapped[str] = mapped_column(String(10))
    name: Mapped[str] = mapped_column(String(120))
    currency: Mapped[str] = mapped_column(String(3))
    status: Mapped[str] = mapped_column(String(10), default="ACTIVE")
    source: Mapped[str] = mapped_column(String(24), default="MANUAL")
    # EQUITY / EXCHANGE_DERIVATIVE / TOKENIZED_EQUITY；现有真实股票恒为 EQUITY。
    asset_class: Mapped[str] = mapped_column(String(24), default="EQUITY")
    # 平台原始符号与对应正股，仅 CX 标的登记，保留原文不加工。
    venue_symbol: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    underlying_symbol: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    # 保证金/结算资产（如 USDT），与价格单位 currency 分开，EQUITY 恒为 None。
    settle_asset: Mapped[str | None] = mapped_column(String(8), nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )
