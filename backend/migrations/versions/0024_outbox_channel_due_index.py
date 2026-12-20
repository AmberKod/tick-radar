"""发件箱待投递索引改为渠道前缀（0024）。

旧索引 (status, next_attempt_at) 下，MySQL 的 FOR UPDATE SKIP LOCKED 会先范围扫描并锁定所有渠道的
到期行，再由服务层回表过滤 channel：EMAIL / IN_APP 的扫描事务会锁住同轮 FEISHU_APP 的待发行，
使飞书任务每轮 SKIP LOCKED 跳过该行而长期滞留。改为 (channel, status, next_attempt_at) 后，
各渠道查询以 channel 相等条件为索引前缀，只扫描并锁定本渠道的待发行。
"""

from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None

TABLE = "t_alert_outbox"
OLD = "ix_alert_outbox_due"
NEW = "ix_alert_outbox_channel_due"


def upgrade():
    # 先建新索引再删旧索引，迁移过程中待投递查询始终有可用索引。
    op.create_index(NEW, TABLE, ["channel", "status", "next_attempt_at"])
    op.drop_index(OLD, table_name=TABLE)


def downgrade():
    op.create_index(OLD, TABLE, ["status", "next_attempt_at"])
    op.drop_index(NEW, table_name=TABLE)
