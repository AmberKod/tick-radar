"""持仓盈亏观察规则：规则可绑定账户，触发事件留存持仓成本摘要。"""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("t_alert_rule") as batch:
        batch.add_column(sa.Column("account_id", sa.String(36)))
        batch.create_foreign_key("fk_alert_rule_account", "t_account", ["account_id"], ["id"])
        batch.create_index("ix_t_alert_rule_account_id", ["account_id"])
    op.add_column("t_alert_log", sa.Column("position", sa.JSON()))


def downgrade():
    # 含持仓盈亏规则或其触发事实时禁止丢弃账户绑定与持仓摘要。
    if op.get_context().as_sql:
        raise RuntimeError("持仓盈亏规则迁移仅允许在线降级，必须先检查是否含相关事实")
    connection = op.get_bind()
    count = connection.scalar(
        sa.text(
            "SELECT (SELECT count(*) FROM t_alert_rule WHERE account_id IS NOT NULL) + "
            "(SELECT count(*) FROM t_alert_log WHERE position IS NOT NULL "
            "OR rule_type LIKE 'POSITION%')"
        )
    )
    if count:
        raise RuntimeError("存在持仓盈亏规则或触发事实，拒绝降级丢弃账户绑定与持仓摘要")
    op.drop_column("t_alert_log", "position")
    with op.batch_alter_table("t_alert_rule") as batch:
        batch.drop_index("ix_t_alert_rule_account_id")
        batch.drop_constraint("fk_alert_rule_account", type_="foreignkey")
        batch.drop_column("account_id")
