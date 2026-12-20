"""标的池监控：池、成员、规则、触发状态与触发历史。

池成员支持三类混合标的：
- EXCHANGE_CONTRACT：Bitget / 币安 USDT 永续合约（venue + symbol）
- CRYPTO_SPOT：币安 / Bitget 加密现货（venue + symbol）
- SECURITY：证券主数据中的 A 股 / 港股 / 美股（symbol 形如 CN:600519 / HK:00700 / US:AAPL）
"""

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Index, Integer, String, UniqueConstraint
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from cross_market.shared.clock import utcnow
from cross_market.shared.database import Base
from cross_market.shared.identifiers import new_id

TIMESTAMP = DateTime(timezone=True).with_variant(DATETIME(fsp=6), "mysql")


class SymbolPool(Base):
    __tablename__ = "t_symbol_pool"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str | None] = mapped_column(String(200), default=None)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMP, default=utcnow)


class SymbolPoolMember(Base):
    __tablename__ = "t_symbol_pool_member"
    __table_args__ = (
        UniqueConstraint("pool_id", "item_key", name="uq_symbol_pool_member_item"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    pool_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(24))
    venue: Mapped[str | None] = mapped_column(String(16), default=None)
    symbol: Mapped[str] = mapped_column(String(40))
    # 统一标识：KIND:VENUE:SYMBOL 或 KIND:SYMBOL（证券）。
    item_key: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP, default=utcnow)


class SymbolPoolRule(Base):
    __tablename__ = "t_symbol_pool_rule"
    __table_args__ = (Index("ix_symbol_pool_rule_pool", "pool_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    pool_id: Mapped[str] = mapped_column(String(36))
    name: Mapped[str] = mapped_column(String(80))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    match_mode: Mapped[str] = mapped_column(String(8), default="ANY")
    conditions: Mapped[list] = mapped_column(JSON)
    cooldown_seconds: Mapped[int] = mapped_column(Integer, default=1800)
    quiet_start: Mapped[str | None] = mapped_column(String(5), default=None)
    quiet_end: Mapped[str | None] = mapped_column(String(5), default=None)
    channel_ids: Mapped[list] = mapped_column(JSON, default=list)
    include_in_app: Mapped[bool] = mapped_column(Boolean, default=False)
    last_triggered_at: Mapped[datetime | None] = mapped_column(TIMESTAMP, default=None)
    last_status: Mapped[str | None] = mapped_column(String(32), default=None)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMP, default=utcnow)


class SymbolPoolState(Base):
    __tablename__ = "t_symbol_pool_state"

    rule_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    item_key: Mapped[str] = mapped_column(String(100), primary_key=True)
    last_triggered_at: Mapped[datetime | None] = mapped_column(TIMESTAMP, default=None)
    trigger_count: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMP, default=utcnow)


class SymbolPoolEvent(Base):
    __tablename__ = "t_symbol_pool_event"
    __table_args__ = (
        Index("ix_symbol_pool_event_pool", "pool_id"),
        Index("ix_symbol_pool_event_rule", "rule_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    pool_id: Mapped[str] = mapped_column(String(36))
    pool_name: Mapped[str] = mapped_column(String(80))
    rule_id: Mapped[str] = mapped_column(String(36))
    rule_name: Mapped[str] = mapped_column(String(80))
    item_count: Mapped[int] = mapped_column(Integer, default=0)
    symbols_summary: Mapped[str] = mapped_column(String(200))
    title: Mapped[str] = mapped_column(String(160))
    body: Mapped[str] = mapped_column(String(2000))
    items: Mapped[list] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP, default=utcnow)
