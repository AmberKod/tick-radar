"""冻结无现金拆并股比例及股份精度；不改写旧流水和观察快照。"""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("t_portfolio_transaction", sa.Column("split_new_shares", sa.String(9)))
    op.add_column("t_portfolio_transaction", sa.Column("split_old_shares", sa.String(9)))
    step_type = sa.String(34).with_variant(sa.Numeric(32, 8), "mysql")
    op.add_column("t_portfolio_transaction", sa.Column("split_quantity_step", step_type))


def downgrade():
    # 含公司行为时禁止丢弃比例事实；须先另行导出并迁移数据。
    if op.get_context().as_sql:
        raise RuntimeError("拆并股迁移仅允许在线降级，必须先检查是否含比例审计数据")
    connection = op.get_bind()
    count = connection.scalar(
        sa.text(
            "SELECT count(*) FROM t_portfolio_transaction "
            "WHERE kind='SPLIT' OR split_new_shares IS NOT NULL "
            "OR split_old_shares IS NOT NULL OR split_quantity_step IS NOT NULL"
        )
    )
    if count:
        raise RuntimeError("账本含拆并股事实，拒绝降级丢弃比例审计数据")
    op.drop_column("t_portfolio_transaction", "split_quantity_step")
    op.drop_column("t_portfolio_transaction", "split_old_shares")
    op.drop_column("t_portfolio_transaction", "split_new_shares")
