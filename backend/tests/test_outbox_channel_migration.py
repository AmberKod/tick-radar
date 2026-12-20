"""0014 发件箱按渠道分行：唯一约束由 event_id 改为 (event_id, channel)。"""

from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from migration_filters import later_alert_object
from sqlalchemy import create_engine, text

from cross_market.shared.database import SCHEMA_REVISION, Base

ROOT = Path(__file__).resolve().parents[1]


def config_for(path):
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = f"sqlite+aiosqlite:///{path}"
    return config


def engine_for(path):
    return create_engine(f"sqlite:///{path}")


def unique_indexes(connection, table="t_alert_outbox"):
    """返回唯一约束/唯一索引覆盖的列组合，兼容 SQLite 与 MySQL 的不同暴露方式。"""
    inspector = sa.inspect(connection)
    indexes = [
        tuple(index["column_names"])
        for index in inspector.get_indexes(table)
        if index.get("unique")
    ]
    constraints = [tuple(item["column_names"]) for item in inspector.get_unique_constraints(table)]
    return indexes + constraints


def insert_outbox(connection, event_id, channel, status="PENDING"):
    cols = {col["name"] for col in sa.inspect(connection).get_columns("t_alert_outbox")}
    if "target_key" in cols:
        connection.execute(
            text(
                "INSERT INTO t_alert_outbox "
                "(id, event_id, channel, target_key, title, body, payload, status, attempts, "
                "max_attempts, next_attempt_at, created_at) VALUES "
                "(:id, :event_id, :channel, :channel, '标题', '正文', '{}', :status, 0, 5, "
                "'2026-11-24 00:00:00', '2026-11-24 00:00:00')"
            ),
            {
                "id": f"{event_id}-{channel}",
                "event_id": event_id,
                "channel": channel,
                "status": status,
            },
        )
    else:
        connection.execute(
            text(
                "INSERT INTO t_alert_outbox "
                "(id, event_id, channel, title, body, payload, status, attempts, max_attempts, "
                "next_attempt_at, created_at) VALUES "
                "(:id, :event_id, :channel, '标题', '正文', '{}', :status, 0, 5, "
                "'2026-11-24 00:00:00', '2026-11-24 00:00:00')"
            ),
            {
                "id": f"{event_id}-{channel}",
                "event_id": event_id,
                "channel": channel,
                "status": status,
            },
        )


def test_upgrade_keeps_legacy_rows_and_allows_multi_channel(tmp_path):
    path = tmp_path / "channel.db"
    config = config_for(path)
    # 0013 结构：event_id 单列唯一，已有站内通知事实。
    command.upgrade(config, "0013")
    engine = engine_for(path)
    with engine.begin() as connection:
        insert_outbox(connection, "event-1", "IN_APP", "SENT")
        assert ("event_id",) in unique_indexes(connection)
        assert connection.scalar(text("SELECT count(*) FROM t_alert_outbox")) == 1
    command.upgrade(config, "0014")
    with engine.begin() as connection:
        # 升级到 0014 后元数据与模型一致；0015 才加入的证券资产类别列应排除。
        assert (
            compare_metadata(
                MigrationContext.configure(
                    connection,
                    opts={
                        "compare_type": True,
                        "include_object": lambda obj, name, kind, reflected, compare_to: (
                            not later_alert_object(obj, name, kind)
                        ),
                    },
                ),
                Base.metadata,
            )
            == []
        )
        row = connection.execute(
            text("SELECT event_id, channel, status, title, body FROM t_alert_outbox")
        ).one()
        assert tuple(row) == ("event-1", "IN_APP", "SENT", "标题", "正文")
        insert_outbox(connection, "event-1", "FEISHU")
        insert_outbox(connection, "event-1", "BARK")
        assert connection.scalar(text("SELECT count(*) FROM t_alert_outbox")) == 3
        assert ("event_id", "channel") in unique_indexes(connection)
        with pytest.raises(sa.exc.IntegrityError):
            insert_outbox(connection, "event-1", "FEISHU")
    # 二次升级是幂等的，不破坏已有数据。
    command.upgrade(config, "head")
    with engine.begin() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == SCHEMA_REVISION
        assert connection.scalar(text("SELECT count(*) FROM t_alert_outbox")) == 3
    engine.dispose()


def test_downgrade_refuses_external_channel_facts(tmp_path):
    path = tmp_path / "channel_downgrade.db"
    config = config_for(path)
    command.upgrade(config, "head")
    engine = engine_for(path)
    with engine.begin() as connection:
        insert_outbox(connection, "event-1", "IN_APP", "SENT")
        insert_outbox(connection, "event-1", "FEISHU", "SENT")
    with pytest.raises(RuntimeError, match="拒绝降级"):
        command.downgrade(config, "0013")
    with engine.begin() as connection:
        # 删除外部渠道投递事实后才允许恢复单列唯一。
        connection.execute(text("DELETE FROM t_alert_outbox WHERE channel <> 'IN_APP'"))
    command.downgrade(config, "0013")
    with engine.begin() as connection:
        assert ("event_id",) in unique_indexes(connection)
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "0013"
        assert connection.scalar(text("SELECT count(*) FROM t_alert_outbox")) == 1
        with pytest.raises(sa.exc.IntegrityError):
            insert_outbox(connection, "event-1", "FEISHU")
    command.upgrade(config, "head")
    engine.dispose()


def test_offline_sql_migration_is_rejected(tmp_path):
    path = tmp_path / "offline.db"
    config = config_for(path)
    command.upgrade(config, "0013")
    config.attributes["connection_url"] = "sqlite+aiosqlite:///"
    for direction in ("upgrade", "downgrade"):
        target = "0013:0014" if direction == "upgrade" else "0014:0013"
        with pytest.raises(RuntimeError, match="在线"):
            getattr(command, direction)(config, target, sql=True)


def test_empty_database_upgrade_and_downgrade_roundtrip(tmp_path):
    path = tmp_path / "empty.db"
    config = config_for(path)
    command.upgrade(config, "head")
    engine = engine_for(path)
    with engine.begin() as connection:
        assert ("event_id", "target_key") in unique_indexes(connection)
        assert connection.scalar(text("SELECT count(*) FROM t_alert_outbox")) == 0
    command.downgrade(config, "0013")
    with engine.begin() as connection:
        assert ("event_id",) in unique_indexes(connection)
    command.upgrade(config, "head")
    with engine.begin() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == SCHEMA_REVISION
    engine.dispose()
