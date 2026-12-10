"""组合回测观察台账（0020）。

只把需要过滤/排序/幂等的字段独立成列；组合的标的、逐标的贡献、基准明细都进 JSON，
因为它们随策略与口径演进会增删字段，做成列会反复迁移。

记录写入即冻结：重跑生成新记录，不原地更新，便于对照同一组配置在不同时间窗口下的漂移。
"""

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

TABLE = "t_portfolio_backtest_observation"


def upgrade():
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("request_id", sa.String(36), nullable=False),
        sa.Column("label", sa.String(80), nullable=False, server_default=sa.text("''")),
        sa.Column("note", sa.String(500), nullable=False, server_default=sa.text("''")),
        sa.Column("strategy", sa.String(32), nullable=False),
        sa.Column("weight_mode", sa.String(16), nullable=False),
        sa.Column("rebalance", sa.String(16), nullable=False),
        sa.Column("adjustment", sa.String(8), nullable=False),
        sa.Column("currency", sa.String(8), nullable=False),
        sa.Column("legs", sa.JSON(), nullable=False),
        sa.Column("params", sa.JSON(), nullable=False),
        sa.Column("metrics", sa.JSON(), nullable=False),
        sa.Column("benchmark", sa.JSON(), nullable=False),
        sa.Column("assets", sa.JSON(), nullable=False),
        sa.Column("from_date", sa.Date(), nullable=False),
        sa.Column("to_date", sa.Date(), nullable=False),
        sa.Column("trading_days", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("request_id", name="uq_portfolio_observation_request"),
    )
    op.create_index("ix_portfolio_observation_created", TABLE, ["created_at"])


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("0020 降级须在线执行，以核对是否已有组合观察记录")
    bind = op.get_bind()
    count = bind.scalar(sa.text(f"SELECT count(*) FROM {TABLE}"))
    if count:
        raise RuntimeError("存在组合观察记录，拒绝降级丢弃历史观察数据")
    op.drop_index("ix_portfolio_observation_created", table_name=TABLE)
    op.drop_table(TABLE)
