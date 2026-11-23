"""不可变日参考汇率批次，保留原始响应与来源日期。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import DATETIME

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None
TIME = sa.DateTime(timezone=True).with_variant(DATETIME(fsp=6), "mysql")


def upgrade():
    op.create_table(
        "t_fx_rate_batch",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("content_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("source", sa.String(40), nullable=False),
        sa.Column("source_url", sa.String(200), nullable=False),
        sa.Column("reference_date", sa.Date(), nullable=False),
        sa.Column("pivot_currency", sa.String(3), nullable=False),
        sa.Column("eur_rates", sa.JSON(), nullable=False),
        sa.Column("raw_body", sa.Text(), nullable=False),
        sa.Column("raw_sha256", sa.String(64), nullable=False),
        sa.Column("fetched_at", TIME, nullable=False),
    )
    op.create_index("ix_fx_batch_latest", "t_fx_rate_batch", ["reference_date", "fetched_at", "id"])


def downgrade():
    op.drop_index("ix_fx_batch_latest", table_name="t_fx_rate_batch")
    op.drop_table("t_fx_rate_batch")
