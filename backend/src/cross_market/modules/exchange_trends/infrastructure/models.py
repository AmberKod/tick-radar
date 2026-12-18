from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import DateTime, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from cross_market.shared.database import Base


class ExchangeTrendCandidate(Base):
    __tablename__ = "t_exchange_trend_candidate"
    __table_args__ = (
        UniqueConstraint("venue", "symbol", name="uq_exchange_trend_candidate_venue_symbol"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    venue: Mapped[str] = mapped_column(
        String(16), nullable=False, default="BITGET", server_default="BITGET"
    )
    symbol: Mapped[str] = mapped_column(String(40), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
