"""标的池监控（0025）。

用户自定义混合标的池（交易所合约 / 加密现货 / 股票）与实时阈值规则；
触发状态用于冷却去重，触发历史单独落库供页面查询。
"""

import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "t_symbol_pool",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("description", sa.String(200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "t_symbol_pool_member",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("pool_id", sa.String(36), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("venue", sa.String(16), nullable=True),
        sa.Column("symbol", sa.String(40), nullable=False),
        sa.Column("item_key", sa.String(100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("pool_id", "item_key", name="uq_symbol_pool_member_item"),
    )
    op.create_index("ix_t_symbol_pool_member_pool_id", "t_symbol_pool_member", ["pool_id"])
    op.create_table(
        "t_symbol_pool_rule",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("pool_id", sa.String(36), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("match_mode", sa.String(8), nullable=False),
        sa.Column("conditions", sa.JSON(), nullable=False),
        sa.Column("cooldown_seconds", sa.Integer(), nullable=False),
        sa.Column("quiet_start", sa.String(5), nullable=True),
        sa.Column("quiet_end", sa.String(5), nullable=True),
        sa.Column("channel_ids", sa.JSON(), nullable=False),
        sa.Column("include_in_app", sa.Boolean(), nullable=False),
        sa.Column("last_triggered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_status", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_symbol_pool_rule_pool", "t_symbol_pool_rule", ["pool_id"])
    op.create_table(
        "t_symbol_pool_state",
        sa.Column("rule_id", sa.String(36), primary_key=True),
        sa.Column("item_key", sa.String(100), primary_key=True),
        sa.Column("last_triggered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("trigger_count", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "t_symbol_pool_event",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("pool_id", sa.String(36), nullable=False),
        sa.Column("pool_name", sa.String(80), nullable=False),
        sa.Column("rule_id", sa.String(36), nullable=False),
        sa.Column("rule_name", sa.String(80), nullable=False),
        sa.Column("item_count", sa.Integer(), nullable=False),
        sa.Column("symbols_summary", sa.String(200), nullable=False),
        sa.Column("title", sa.String(160), nullable=False),
        sa.Column("body", sa.String(2000), nullable=False),
        sa.Column("items", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_symbol_pool_event_pool", "t_symbol_pool_event", ["pool_id"])
    op.create_index("ix_symbol_pool_event_rule", "t_symbol_pool_event", ["rule_id"])


def downgrade():
    op.drop_index("ix_symbol_pool_event_rule", table_name="t_symbol_pool_event")
    op.drop_index("ix_symbol_pool_event_pool", table_name="t_symbol_pool_event")
    op.drop_table("t_symbol_pool_event")
    op.drop_table("t_symbol_pool_state")
    op.drop_index("ix_symbol_pool_rule_pool", table_name="t_symbol_pool_rule")
    op.drop_table("t_symbol_pool_rule")
    op.drop_index("ix_t_symbol_pool_member_pool_id", table_name="t_symbol_pool_member")
    op.drop_table("t_symbol_pool_member")
    op.drop_table("t_symbol_pool")
