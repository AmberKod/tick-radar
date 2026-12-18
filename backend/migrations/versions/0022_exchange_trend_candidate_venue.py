"""候选池按交易所区分（0022）。

t_exchange_trend_candidate 增加 venue 列（默认 BITGET，兼容既有候选记录），
唯一约束由 symbol 调整为 (venue, symbol)，两个交易所可各自保存同名合约。
"""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

TABLE = "t_exchange_trend_candidate"


def upgrade():
    with op.batch_alter_table(TABLE) as batch_op:
        batch_op.add_column(
            sa.Column("venue", sa.String(16), nullable=False, server_default="BITGET")
        )
        batch_op.drop_constraint("uq_exchange_trend_candidate_symbol", type_="unique")
        batch_op.create_unique_constraint(
            "uq_exchange_trend_candidate_venue_symbol", ["venue", "symbol"]
        )


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("0022 降级须在线执行，以核对是否已有非 Bitget 候选记录")
    bind = op.get_bind()
    count = bind.scalar(sa.text(f"SELECT count(*) FROM {TABLE} WHERE venue <> 'BITGET'"))
    if count:
        raise RuntimeError("存在非 Bitget 候选记录，拒绝降级丢弃候选数据")
    with op.batch_alter_table(TABLE) as batch_op:
        batch_op.drop_constraint("uq_exchange_trend_candidate_venue_symbol", type_="unique")
        batch_op.create_unique_constraint("uq_exchange_trend_candidate_symbol", ["symbol"])
        batch_op.drop_column("venue")
