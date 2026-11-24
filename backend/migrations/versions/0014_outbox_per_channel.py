"""通知发件箱按渠道分行：唯一约束由 event_id 改为 (event_id, channel)。"""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

TABLE = "t_alert_outbox"
NEW = "uq_alert_outbox_event_channel"
# SQLite 中 0006 建立的 event_id 唯一约束没有名字，批量重建时按此约定命名后才能删除。
CONVENTION = {"uq": "uq_%(table_name)s_%(column_0_name)s"}
LEGACY = "uq_t_alert_outbox_event_id"


def _mysql_event_unique(bind) -> str:
    names = [
        index["name"]
        for index in sa.inspect(bind).get_indexes(TABLE)
        if index.get("unique") and index["column_names"] == ["event_id"]
    ]
    if len(names) != 1:
        raise RuntimeError("未找到发件箱 event_id 的唯一索引，拒绝继续迁移")
    return names[0]


def upgrade():
    if op.get_context().as_sql:
        raise RuntimeError("发件箱渠道迁移须在线执行，以核对现有唯一索引")
    bind = op.get_bind()
    if bind.dialect.name == "mysql":
        # 先建新约束再删旧索引，过程中唯一性不出现空窗。
        op.create_unique_constraint(NEW, TABLE, ["event_id", "channel"])
        op.drop_index(_mysql_event_unique(bind), table_name=TABLE)
        return
    with op.batch_alter_table(TABLE, naming_convention=CONVENTION) as batch:
        batch.drop_constraint(LEGACY, type_="unique")
        batch.create_unique_constraint(NEW, ["event_id", "channel"])


def downgrade():
    # 外部渠道行与站内行共用 event_id；存在时恢复旧约束会失败并丢失投递事实。
    if op.get_context().as_sql:
        raise RuntimeError("发件箱渠道迁移仅允许在线降级，必须先检查是否含外部渠道记录")
    bind = op.get_bind()
    count = bind.scalar(sa.text(f"SELECT count(*) FROM {TABLE} WHERE channel <> 'IN_APP'"))
    if count:
        raise RuntimeError("存在外部渠道投递记录，拒绝降级丢弃按渠道投递事实")
    if bind.dialect.name == "mysql":
        op.create_index("event_id", TABLE, ["event_id"], unique=True)
        op.drop_constraint(NEW, TABLE, type_="unique")
        return
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_constraint(NEW, type_="unique")
        batch.create_unique_constraint(LEGACY, ["event_id"])
