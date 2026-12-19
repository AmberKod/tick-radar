"""智能预警扩展：为观察规则新增跨夜静默窗与结构化指标/复合条件配置（0016）。

仅新增 3 个可空列，完全向下兼容既有价格/涨跌幅/持仓规则：
- `quiet_start` / `quiet_end`：北京时间 HH:MM 格式，支持跨夜（如 23:00 → 08:30）；
- `rule_config`：JSON 结构，用于 `INDICATOR_SIGNAL`（技术指标信号）
  或 `COMPOSITE`（AND/OR 复合规则）。
"""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

TABLE = "t_alert_rule"


def upgrade():
    with op.batch_alter_table(TABLE) as batch:
        batch.add_column(sa.Column("quiet_start", sa.String(5), nullable=True))
        batch.add_column(sa.Column("quiet_end", sa.String(5), nullable=True))
        batch.add_column(sa.Column("rule_config", sa.JSON(), nullable=True))


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("0016 降级须在线执行，以核对是否含智能指标/复合规则或静默窗配置")
    bind = op.get_bind()
    count = bind.scalar(
        sa.text(
            "SELECT count(*) FROM t_alert_rule WHERE "
            "rule_type IN ('INDICATOR_SIGNAL', 'COMPOSITE') "
            "OR quiet_start IS NOT NULL OR rule_config IS NOT NULL"
        )
    )
    if count:
        raise RuntimeError("存在智能预警规则或静默窗配置，拒绝降级丢弃数据")
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column("rule_config")
        batch.drop_column("quiet_end")
        batch.drop_column("quiet_start")
