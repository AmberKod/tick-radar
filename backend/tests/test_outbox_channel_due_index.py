"""0024 发件箱待投递索引以 channel 为前缀：保证 FOR UPDATE SKIP LOCKED 只锁本渠道行。"""

from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from cross_market.modules.notifications.infrastructure.models import NotificationOutbox
from cross_market.shared.database import SCHEMA_REVISION

ROOT = Path(__file__).resolve().parents[1]


def _indexes(connection):
    return {
        index["name"]: tuple(index["column_names"])
        for index in sa.inspect(connection).get_indexes("t_alert_outbox")
    }


def test_migration_0024_replaces_due_index_with_channel_prefix(tmp_path):
    path = tmp_path / "m0024.db"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = f"sqlite+aiosqlite:///{path}"
    command.upgrade(config, "0023")
    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as connection:
        indexes = _indexes(connection)
        assert indexes["ix_alert_outbox_due"] == ("status", "next_attempt_at")
        assert "ix_alert_outbox_channel_due" not in indexes
    command.upgrade(config, "head")
    with engine.begin() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == SCHEMA_REVISION
        indexes = _indexes(connection)
        assert indexes["ix_alert_outbox_channel_due"] == ("channel", "status", "next_attempt_at")
        assert "ix_alert_outbox_due" not in indexes
    command.downgrade(config, "0023")
    with engine.begin() as connection:
        indexes = _indexes(connection)
        assert indexes["ix_alert_outbox_due"] == ("status", "next_attempt_at")
        assert "ix_alert_outbox_channel_due" not in indexes
    command.upgrade(config, "head")
    engine.dispose()


def test_outbox_model_declares_channel_prefixed_due_index():
    indexes = {
        index.name: tuple(column.name for column in index.columns)
        for index in NotificationOutbox.__table__.indexes
    }
    assert indexes["ix_alert_outbox_channel_due"] == ("channel", "status", "next_attempt_at")
    assert "ix_alert_outbox_due" not in indexes
