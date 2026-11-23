"""冻结当前观察估值及外部现金流参考，不生成伪日终数据。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import DATETIME

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None
TIME = sa.DateTime(timezone=True).with_variant(DATETIME(fsp=6), "mysql")


def upgrade():
    op.create_table(
        "t_asset_observation_snapshot",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("request_id", sa.String(36), unique=True, nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("base_currency", sa.String(3), nullable=False),
        sa.Column("generated_at", TIME, nullable=False),
        sa.Column("note", sa.String(300), nullable=False),
        sa.Column("ledger_prefix_sha256", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("payload_sha256", sa.String(64), nullable=False),
    )
    op.create_index(
        "ix_observation_snapshot_history",
        "t_asset_observation_snapshot",
        ["base_currency", "generated_at", "id"],
    )


def downgrade():
    op.drop_index("ix_observation_snapshot_history", table_name="t_asset_observation_snapshot")
    op.drop_table("t_asset_observation_snapshot")
