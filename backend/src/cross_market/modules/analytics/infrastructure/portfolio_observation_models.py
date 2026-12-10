"""组合回测观察台账的持久化模型。

与单票观察（`t_strategy_observation`）的关键差别：一个组合有多个标的，
所以标的与权重、逐标的贡献不能再拆成单值列，而是整体存进 `legs` / `assets` JSON。
只有需要过滤、排序与幂等的字段（策略、权重模式、再平衡频率、区间、请求 ID）独立成列。
"""

from datetime import date, datetime

from sqlalchemy import JSON, Date, DateTime, Index, Integer, String, UniqueConstraint
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from cross_market.shared.clock import utcnow
from cross_market.shared.database import Base
from cross_market.shared.identifiers import new_id

TIMESTAMP = DateTime(timezone=True).with_variant(DATETIME(fsp=6), "mysql")


class PortfolioBacktestObservation(Base):
    __tablename__ = "t_portfolio_backtest_observation"
    __table_args__ = (
        UniqueConstraint("request_id", name="uq_portfolio_observation_request"),
        Index("ix_portfolio_observation_created", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    request_id: Mapped[str] = mapped_column(String(36), nullable=False)
    label: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    note: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    strategy: Mapped[str] = mapped_column(String(32), nullable=False)
    weight_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    rebalance: Mapped[str] = mapped_column(String(16), nullable=False)
    adjustment: Mapped[str] = mapped_column(String(8), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    # [{"symbol": "CN:600519", "weight": "0.4"}, ...]：保存的是当时的**目标权重**，
    # 不是期末实际权重——后者是漂移结果，不能拿来复现配置。
    legs: Mapped[list] = mapped_column(JSON, nullable=False)
    params: Mapped[dict] = mapped_column(JSON, nullable=False)
    metrics: Mapped[dict] = mapped_column(JSON, nullable=False)
    benchmark: Mapped[dict] = mapped_column(JSON, nullable=False)
    assets: Mapped[list] = mapped_column(JSON, nullable=False)
    from_date: Mapped[date] = mapped_column(Date, nullable=False)
    to_date: Mapped[date] = mapped_column(Date, nullable=False)
    trading_days: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP, default=utcnow, nullable=False)
