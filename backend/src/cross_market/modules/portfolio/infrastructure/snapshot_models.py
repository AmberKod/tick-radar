from datetime import datetime

from sqlalchemy import JSON, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from cross_market.modules.portfolio.infrastructure.fx_models import _UtcTime
from cross_market.modules.portfolio.infrastructure.models import identifier
from cross_market.shared.database import Base


class ObservationSnapshotRow(Base):
    __tablename__ = "t_asset_observation_snapshot"
    __table_args__ = (
        Index("ix_observation_snapshot_history", "base_currency", "generated_at", "id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=identifier)
    request_id: Mapped[str] = mapped_column(String(36), unique=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    base_currency: Mapped[str] = mapped_column(String(3))
    generated_at: Mapped[datetime] = mapped_column(_UtcTime())
    note: Mapped[str] = mapped_column(String(300), default="")
    ledger_prefix_sha256: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON)
    payload_sha256: Mapped[str] = mapped_column(String(64))
