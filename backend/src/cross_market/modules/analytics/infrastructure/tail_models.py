from datetime import UTC, date, datetime
from uuid import uuid4

from sqlalchemy import JSON, Date, DateTime, Integer, String, UniqueConstraint
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from cross_market.shared.database import Base

TIMESTAMP = DateTime(timezone=True).with_variant(DATETIME(fsp=6), "mysql")


def new_id():
    return str(uuid4())


def utcnow():
    return datetime.now(UTC)


class TailSession(Base):
    """A 股尾盘工作流：每个交易日唯一一条，明细放 JSON。"""

    __tablename__ = "t_tail_session"
    __table_args__ = (UniqueConstraint("trade_date", name="uq_tail_session_trade_date"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    trade_date: Mapped[date] = mapped_column(Date, nullable=False)
    stage: Mapped[str] = mapped_column(String(16), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMP, default=utcnow, nullable=False)
