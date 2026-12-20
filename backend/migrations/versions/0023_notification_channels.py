"""独立通知渠道实例表与规则渠道绑定（0023）。

1. 新增 `t_notification_channel`：支持同类型多实例命名渠道（飞书群机器人、飞书应用机器人、
   SMTP 邮箱、Telegram、Bark），敏感字段沿用服务端 AES-GCM 密文存储；
2. `t_alert_rule` 与 `t_alert_schedule` 新增可空 `channel_ids`（JSON 列表）：
   NULL 表示沿用启用中的默认渠道，空列表表示仅站内通知，非空列表定向推送到所选渠道；
3. `t_alert_outbox` 新增可空 `channel_id`/`channel_name` 与 `target_key`，唯一约束调整为
   `(event_id, target_key)`，允许同一事件同时向多个同类型渠道（如两个飞书群）投递。
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import DATETIME

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

TIMESTAMP = sa.DateTime(timezone=True).with_variant(DATETIME(fsp=6), "mysql")


def upgrade():
    op.create_table(
        "t_notification_channel",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("channel_type", sa.String(16), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("created_at", TIMESTAMP, nullable=False),
        sa.Column("updated_at", TIMESTAMP, nullable=False),
    )
    op.create_index(
        "ix_notification_channel_type_enabled",
        "t_notification_channel",
        ["channel_type", "enabled"],
    )

    op.add_column("t_alert_rule", sa.Column("channel_ids", sa.JSON(), nullable=True))
    op.add_column("t_alert_schedule", sa.Column("channel_ids", sa.JSON(), nullable=True))

    with op.batch_alter_table("t_alert_outbox") as batch_op:
        batch_op.add_column(sa.Column("channel_id", sa.String(36), nullable=True))
        batch_op.add_column(sa.Column("channel_name", sa.String(80), nullable=True))
        batch_op.add_column(
            sa.Column("target_key", sa.String(56), nullable=False, server_default="")
        )

    op.execute(sa.text("UPDATE t_alert_outbox SET target_key = channel WHERE target_key = ''"))

    with op.batch_alter_table("t_alert_outbox") as batch_op:
        batch_op.drop_constraint("uq_alert_outbox_event_channel", type_="unique")
        batch_op.create_unique_constraint(
            "uq_alert_outbox_event_target", ["event_id", "target_key"]
        )
        batch_op.create_index("ix_alert_outbox_channel_id", ["channel_id"])


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("0023 降级须在线执行，以核对同类型多渠道发件箱事实")
    bind = op.get_bind()
    dup = bind.scalar(
        sa.text(
            "SELECT count(*) FROM ("
            "SELECT event_id, channel FROM t_alert_outbox "
            "GROUP BY event_id, channel HAVING count(*) > 1"
            ") AS dups"
        )
    )
    if dup:
        raise RuntimeError("存在同一事件向同类型多渠道投递的记录，拒绝降级丢弃唯一性")

    with op.batch_alter_table("t_alert_outbox") as batch_op:
        batch_op.drop_index("ix_alert_outbox_channel_id")
        batch_op.drop_constraint("uq_alert_outbox_event_target", type_="unique")
        batch_op.create_unique_constraint(
            "uq_alert_outbox_event_channel", ["event_id", "channel"]
        )
        batch_op.drop_column("target_key")
        batch_op.drop_column("channel_name")
        batch_op.drop_column("channel_id")

    op.drop_column("t_alert_schedule", "channel_ids")
    op.drop_column("t_alert_rule", "channel_ids")
    op.drop_index("ix_notification_channel_type_enabled", table_name="t_notification_channel")
    op.drop_table("t_notification_channel")
