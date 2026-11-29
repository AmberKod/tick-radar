"""预警限频与分钟桶去重（0017）。

为观察规则补齐「每日上限 / 只提醒一次 / 同分钟去重」三项治理能力：
- `t_alert_rule.max_triggers_per_day`：0 表示不限；>0 为北京时间自然日内最多触发次数；
- `t_alert_rule.once`：只提醒一次，触发后不再重复（需显式重置规则或改版后才恢复）；
- `t_alert_log.trigger_bucket`：北京时间 `YYYYMMDDHHMM`，唯一键阻止同一分钟重复落库；
  历史行为 NULL，MySQL 唯一索引允许多个 NULL，因此无需回填、旧数据不冲突。
"""

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

RULE = "t_alert_rule"
LOG = "t_alert_log"


def upgrade():
    with op.batch_alter_table(RULE) as batch:
        batch.add_column(
            sa.Column(
                "max_triggers_per_day", sa.Integer(), nullable=False, server_default=sa.text("0")
            )
        )
        batch.add_column(
            sa.Column("once", sa.Boolean(), nullable=False, server_default=sa.text("0"))
        )
    with op.batch_alter_table(LOG) as batch:
        batch.add_column(sa.Column("trigger_bucket", sa.String(14), nullable=True))
    # 用唯一索引而不是约束：SQLite 批处理重建表时约束名会丢失，索引名可保留。
    op.create_index(
        "uq_alert_log_rule_bucket",
        LOG,
        ["rule_id", "trigger_bucket"],
        unique=True,
    )


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("0017 降级须在线执行，以核对是否已启用限频或分钟桶去重")
    bind = op.get_bind()
    risky = bind.scalar(
        sa.text(
            "SELECT count(*) FROM t_alert_rule WHERE max_triggers_per_day > 0 OR once = 1"
        )
    )
    if risky:
        raise RuntimeError("存在启用每日上限或只提醒一次的规则，拒绝降级丢弃配置")
    op.drop_index("uq_alert_log_rule_bucket", table_name=LOG)
    with op.batch_alter_table(LOG) as batch:
        batch.drop_column("trigger_bucket")
    with op.batch_alter_table(RULE) as batch:
        batch.drop_column("once")
        batch.drop_column("max_triggers_per_day")
