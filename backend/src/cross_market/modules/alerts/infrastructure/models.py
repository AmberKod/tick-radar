from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from cross_market.shared.clock import utcnow
from cross_market.shared.database import Base
from cross_market.shared.identifiers import new_id

TIMESTAMP = DateTime(timezone=True).with_variant(DATETIME(fsp=6), "mysql")


class AlertRule(Base):
    __tablename__ = "t_alert_rule"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(80))
    security_id: Mapped[str] = mapped_column(ForeignKey("t_security.id"), index=True)
    # 仅持仓盈亏规则使用；其余规则保持空值。
    account_id: Mapped[str | None] = mapped_column(ForeignKey("t_account.id"), index=True)
    rule_type: Mapped[str] = mapped_column(String(24))
    mode: Mapped[str] = mapped_column(String(16))
    threshold: Mapped[str] = mapped_column(String(34))
    reset_threshold: Mapped[str] = mapped_column(String(34))
    cooldown_seconds: Mapped[int] = mapped_column(Integer, default=300)
    # 0 表示不限；>0 为北京时间自然日内最多触发次数。
    max_triggers_per_day: Mapped[int] = mapped_column(Integer, default=0)
    # 只提醒一次：触发过后不再重复，需显式重置规则才恢复布防。
    once: Mapped[bool] = mapped_column(Boolean, default=False)
    # 可选北京时间静默时段（HH:MM），支持跨夜如 23:00–08:30。
    quiet_start: Mapped[str | None] = mapped_column(String(5), default=None)
    quiet_end: Mapped[str | None] = mapped_column(String(5), default=None)
    # 供 INDICATOR_SIGNAL / COMPOSITE 使用的结构化规则配置；基础规则保持 NULL。
    rule_config: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), default=None)
    # 绑定的通知渠道实例 ID 列表；NULL 沿用默认渠道，空列表表示仅站内通知。
    channel_ids: Mapped[list | None] = mapped_column(JSON(none_as_null=True), default=None)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMP, default=utcnow)


class AlertRuleState(Base):
    __tablename__ = "t_alert_rule_state"

    rule_id: Mapped[str] = mapped_column(ForeignKey("t_alert_rule.id"), primary_key=True)
    phase: Mapped[str] = mapped_column(String(16))
    last_value: Mapped[str | None] = mapped_column(String(128))
    last_sample_key: Mapped[str | None] = mapped_column(String(64))
    last_received_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    last_triggered_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    last_reset_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    evaluation_status: Mapped[str] = mapped_column(String(32))
    evaluation_reason: Mapped[str] = mapped_column(Text)
    checked_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    trigger_count: Mapped[int] = mapped_column(Integer, default=0)


class AlertEvent(Base):
    __tablename__ = "t_alert_log"
    __table_args__ = (
        UniqueConstraint(
            "rule_id", "trigger_number", name="uq_alert_log_rule_trigger"
        ),
        # 同一规则同一秒只允许一条事件；NULL（历史行）不参与唯一性。
        Index("uq_alert_log_rule_bucket", "rule_id", "trigger_bucket", unique=True),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    rule_id: Mapped[str] = mapped_column(ForeignKey("t_alert_rule.id"), index=True)
    rule_version: Mapped[int] = mapped_column(Integer)
    trigger_number: Mapped[int] = mapped_column(Integer)
    rule_name: Mapped[str] = mapped_column(String(80))
    security_id: Mapped[str] = mapped_column(String(36))
    symbol: Mapped[str] = mapped_column(String(40))
    rule_type: Mapped[str] = mapped_column(String(24))
    mode: Mapped[str] = mapped_column(String(16))
    value: Mapped[str] = mapped_column(String(128))
    threshold: Mapped[str] = mapped_column(String(34))
    reason: Mapped[str] = mapped_column(Text)
    sample_key: Mapped[str] = mapped_column(String(64))
    # 北京时间 YYYYMMDDHHMMSS：同一规则同一秒只允许一条事件，拦截并发重复落库。
    trigger_bucket: Mapped[str | None] = mapped_column(String(14), default=None)
    rule_snapshot: Mapped[dict] = mapped_column(JSON)
    quote: Mapped[dict] = mapped_column(JSON)
    # none_as_null：无持仓快照时写数据库 NULL，而不是 JSON null。
    position: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP, default=utcnow)
    outbox_id: Mapped[str | None] = mapped_column(String(36))
