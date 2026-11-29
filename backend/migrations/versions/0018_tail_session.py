"""A 股尾盘工作流：每个交易日一条记录（0018）。

设计取舍：尾盘的候选/复核/执行/复盘字段会随使用习惯演进，因此用单个 JSON `payload`
承载明细，只把需要检索与并发控制的字段（交易日、阶段、版本）独立成列，避免频繁加列。
"""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

TABLE = "t_tail_session"


def upgrade():
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("trade_date", sa.Date(), nullable=False),
        sa.Column("stage", sa.String(16), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("trade_date", name="uq_tail_session_trade_date"),
    )


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("0018 降级须在线执行，以核对是否已有尾盘复盘记录")
    bind = op.get_bind()
    count = bind.scalar(sa.text(f"SELECT count(*) FROM {TABLE}"))
    if count:
        raise RuntimeError("存在尾盘工作流记录，拒绝降级丢弃复盘数据")
    op.drop_table(TABLE)
