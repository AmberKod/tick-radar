"""加密平台股票类标的：为证券主数据登记资产类别与场所信息（0015）。

只新增列，不改动 0002 以来的任何列宽或已有列语义：
- currency 仍是价格单位（CNY/HKD/USD）；CX 标的的 USDT 是保证金/结算资产，
  单独存 settle_asset，避免把稳定币混进三法币口径。
- 现有真实股票行全部回填 asset_class='EQUITY'。
CX 标的的报价、日历、账本与告警语义见 ADR-023。
"""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

TABLE = "t_security"
EXTRA_COLUMNS = ("asset_class", "venue_symbol", "underlying_symbol", "settle_asset")


def upgrade():
    with op.batch_alter_table(TABLE) as batch:
        batch.add_column(
            sa.Column("asset_class", sa.String(24), nullable=False, server_default="EQUITY")
        )
        batch.add_column(sa.Column("venue_symbol", sa.String(64), nullable=True))
        batch.add_column(sa.Column("underlying_symbol", sa.String(64), nullable=True))
        # 仅 CX 标的登记，USDT 等结算资产；EQUITY 保持 NULL。
        batch.add_column(sa.Column("settle_asset", sa.String(8), nullable=True))
    # 不依赖 server_default 的历史解释，显式回填已有真实股票记录。
    op.execute(sa.text(f"UPDATE {TABLE} SET asset_class='EQUITY' WHERE asset_class IS NULL"))


def downgrade():
    # 非 EQUITY 记录携带场所与结算资产事实，直接删列会丢数据。
    if op.get_context().as_sql:
        raise RuntimeError("0015 降级须在线执行，以核对是否含非 EQUITY 证券记录")
    bind = op.get_bind()
    count = bind.scalar(sa.text(f"SELECT count(*) FROM {TABLE} WHERE asset_class <> 'EQUITY'"))
    if count:
        raise RuntimeError("存在非 EQUITY 资产类别记录，拒绝降级丢弃资产类别事实")
    with op.batch_alter_table(TABLE) as batch:
        for column in reversed(EXTRA_COLUMNS):
            batch.drop_column(column)
