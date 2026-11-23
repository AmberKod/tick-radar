"""指标当前基线归档与固定版本默认上下文；不补造既往版本。"""

import hashlib
import json
from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import DATETIME

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None
TIME = sa.DateTime(timezone=True).with_variant(DATETIME(fsp=6), "mysql")


def upgrade():
    if op.get_context().as_sql:
        raise RuntimeError("指标归档迁移须在线执行，以归档真实当前配置基线")
    op.create_table(
        "t_indicator_profile_revision",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("profile_id", sa.String(36), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("snapshot_sha256", sa.String(64), nullable=False),
        sa.Column("action", sa.String(8), nullable=False),
        sa.Column("archived_at", TIME, nullable=False),
        sa.UniqueConstraint("profile_id", "version", name="uq_indicator_profile_revision"),
        sa.CheckConstraint("version >= 1", name="ck_indicator_profile_revision_version"),
    )
    op.create_index(
        "ix_t_indicator_profile_revision_profile_id", "t_indicator_profile_revision", ["profile_id"]
    )
    op.create_table(
        "t_indicator_profile_default",
        sa.Column("context_key", sa.String(40), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("t_indicator_profile_revision.id")),
        sa.Column("updated_at", TIME),
    )
    defaults = sa.table(
        "t_indicator_profile_default",
        sa.column("context_key", sa.String(40)),
        sa.column("revision", sa.Integer()),
    )
    keys = [
        f"day:{adjustment}:{market}"
        for adjustment in ("raw", "qfq", "hfq")
        for market in ("CN", "HK", "US")
        if not (market == "US" and adjustment == "hfq")
    ]
    keys.append("m15:vendor_unverified:CN")
    op.bulk_insert(defaults, [{"context_key": key, "revision": 0} for key in keys])
    connection = op.get_bind()
    profiles = sa.Table("t_indicator_profile", sa.MetaData(), autoload_with=connection)
    archive = sa.Table("t_indicator_profile_revision", sa.MetaData(), autoload_with=connection)
    now = datetime.now(UTC)
    for row in connection.execute(sa.select(profiles)).mappings():
        snapshot = {key: value for key, value in row.items() if key != "name_key"}
        for key in ("created_at", "updated_at"):
            value = snapshot[key]
            value = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
            snapshot[key] = value.isoformat().replace("+00:00", "Z")
        canonical = json.dumps(snapshot["parameters"], sort_keys=True, separators=(",", ":"))
        snapshot["parameter_hash"] = hashlib.sha256(canonical.encode()).hexdigest()
        digest = hashlib.sha256(
            json.dumps(
                snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
            ).encode()
        ).hexdigest()
        connection.execute(
            archive.insert().values(
                id=str(uuid4()),
                profile_id=row["id"],
                version=row["version"],
                snapshot=snapshot,
                snapshot_sha256=digest,
                action="BASELINE",
                archived_at=now,
            )
        )


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("指标档案仅允许在线降级，须先确认不存在历史审计数据")
    connection = op.get_bind()
    if connection.scalar(
        sa.text("SELECT count(*) FROM t_indicator_profile_revision")
    ) or connection.scalar(
        sa.text("SELECT count(*) FROM t_indicator_profile_default WHERE revision>0")
    ):
        raise RuntimeError("指标版本或默认修改事实已存在，拒绝降级丢弃审计数据")
    op.drop_table("t_indicator_profile_default")
    op.drop_index(
        "ix_t_indicator_profile_revision_profile_id", table_name="t_indicator_profile_revision"
    )
    op.drop_table("t_indicator_profile_revision")
