"""Bitget 合约候选池（0021）。

候选合约是用户手工维护的观察名单，只保存平台原始符号与加入时间；
不预置目录、不校验挂牌状态（加入时由接口对照当前全量快照校验）。
"""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

TABLE = "t_exchange_trend_candidate"


def upgrade():
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("symbol", sa.String(40), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("symbol", name="uq_exchange_trend_candidate_symbol"),
    )


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("0021 降级须在线执行，以核对是否已有候选合约记录")
    bind = op.get_bind()
    count = bind.scalar(sa.text(f"SELECT count(*) FROM {TABLE}"))
    if count:
        raise RuntimeError("存在候选合约记录，拒绝降级丢弃候选数据")
    op.drop_table(TABLE)
