from datetime import UTC, date, datetime

from sqlalchemy import JSON, Date, DateTime, Index, String, Text
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from cross_market.modules.portfolio.infrastructure.models import identifier
from cross_market.shared.database import Base


class _UtcTime(TypeDecorator):
    impl = DateTime(timezone=True)
    cache_ok = True

    def load_dialect_impl(self, dialect):
        return dialect.type_descriptor(DATETIME(fsp=6) if dialect.name == "mysql" else self.impl)

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.utcoffset() is None:
            raise ValueError("fetched_at 必须包含时区")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class FxRateBatch(Base):
    __tablename__ = "t_fx_rate_batch"
    __table_args__ = (Index("ix_fx_batch_latest", "reference_date", "fetched_at", "id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=identifier)
    content_hash: Mapped[str] = mapped_column(String(64), unique=True)
    source: Mapped[str] = mapped_column(String(40))
    source_url: Mapped[str] = mapped_column(String(200))
    reference_date: Mapped[date] = mapped_column(Date)
    pivot_currency: Mapped[str] = mapped_column(String(3))
    eur_rates: Mapped[dict[str, str]] = mapped_column(JSON)
    raw_body: Mapped[str] = mapped_column(Text)
    raw_sha256: Mapped[str] = mapped_column(String(64))
    fetched_at: Mapped[datetime] = mapped_column(_UtcTime())
