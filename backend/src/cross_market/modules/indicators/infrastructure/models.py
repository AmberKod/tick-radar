from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from cross_market.shared.database import Base


class IndicatorProfile(Base):
    __tablename__ = "t_indicator_profile"
    __table_args__ = (
        UniqueConstraint("name_key", name="uq_indicator_profile_name_key"),
        CheckConstraint("version >= 1", name="ck_indicator_profile_version"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    name: Mapped[str] = mapped_column(String(80))
    name_key: Mapped[str] = mapped_column(String(64))
    timeframe: Mapped[str] = mapped_column(String(3))
    price_adjustment: Mapped[str] = mapped_column(String(20))
    market_scope: Mapped[str] = mapped_column(String(3))
    parameters: Mapped[dict] = mapped_column(JSON)
    algorithm_version: Mapped[str] = mapped_column(String(16))
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class IndicatorProfileRevision(Base):
    """无当前配置外键，删除当前配置后历史事实继续存在。"""

    __tablename__ = "t_indicator_profile_revision"
    __table_args__ = (
        UniqueConstraint("profile_id", "version", name="uq_indicator_profile_revision"),
        CheckConstraint("version >= 1", name="ck_indicator_profile_revision_version"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    profile_id: Mapped[str] = mapped_column(String(36), index=True)
    version: Mapped[int] = mapped_column(Integer)
    snapshot: Mapped[dict] = mapped_column(JSON)
    snapshot_sha256: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(8))
    archived_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True).with_variant(DATETIME(fsp=6), "mysql")
    )


class IndicatorProfileDefault(Base):
    """上下文固定行，revision在清除后保留以防旧页面ABA覆盖。"""

    __tablename__ = "t_indicator_profile_default"
    context_key: Mapped[str] = mapped_column(String(40), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer)
    revision_id: Mapped[str | None] = mapped_column(ForeignKey("t_indicator_profile_revision.id"))
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True).with_variant(DATETIME(fsp=6), "mysql")
    )
