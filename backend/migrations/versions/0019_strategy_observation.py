"""策略观察台账：把一次回测的关键结果冻结成可回溯的观察记录（0019）。

设计取舍：参数与指标会随策略演进增删字段，因此用 JSON 承载明细，只把需要过滤、
排序与幂等的字段（标的、策略、数据区间、请求 ID）独立成列。记录一旦写入即视为
「当时的结论」，不做原地更新——数据源修订后重跑会生成新记录，历史记录保留原样。
"""

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

TABLE = "t_strategy_observation"


def upgrade():
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("request_id", sa.String(36), nullable=False),
        sa.Column("symbol", sa.String(40), nullable=False),
        sa.Column("market", sa.String(8), nullable=False),
        sa.Column("currency", sa.String(8), nullable=False),
        sa.Column("strategy", sa.String(32), nullable=False),
        sa.Column("label", sa.String(80), nullable=False, server_default=sa.text("''")),
        sa.Column("note", sa.String(500), nullable=False, server_default=sa.text("''")),
        sa.Column("params", sa.JSON(), nullable=False),
        sa.Column("metrics", sa.JSON(), nullable=False),
        sa.Column("data_source", sa.String(64), nullable=False),
        sa.Column("bars_used", sa.Integer(), nullable=False),
        sa.Column("from_date", sa.Date(), nullable=False),
        sa.Column("to_date", sa.Date(), nullable=False),
        sa.Column("open_position", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("request_id", name="uq_strategy_observation_request"),
    )
    op.create_index(
        "ix_strategy_observation_symbol_created",
        TABLE,
        ["symbol", "created_at"],
    )


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("0019 降级须在线执行，以核对是否已有策略观察记录")
    bind = op.get_bind()
    count = bind.scalar(sa.text(f"SELECT count(*) FROM {TABLE}"))
    if count:
        raise RuntimeError("存在策略观察记录，拒绝降级丢弃历史观察数据")
    op.drop_index("ix_strategy_observation_symbol_created", table_name=TABLE)
    op.drop_table(TABLE)
