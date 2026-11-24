import hashlib
import json
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from migration_filters import later_alert_object
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateTable

from cross_market.modules.indicators.infrastructure.models import (
    IndicatorProfileDefault,
    IndicatorProfileRevision,
)
from cross_market.shared.database import Base

ROOT = Path(__file__).resolve().parents[1]
PROFILE_ID = "legacy-profile"
PARAMETERS = {
    "ma_period": 10,
    "macd_fast": 6,
    "macd_slow": 13,
    "macd_signal": 5,
    "kdj_lookback": 13,
    "kdj_k": 5,
    "kdj_d": 5,
    "atr_period": 14,
}
DEFAULT_CONTEXTS = {
    f"day:{adjustment}:{market}"
    for adjustment in ("raw", "qfq", "hfq")
    for market in ("CN", "HK", "US")
    if not (market == "US" and adjustment == "hfq")
} | {"m15:vendor_unverified:CN"}


def migration_config(path):
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = f"sqlite+aiosqlite:///{path}"
    return config


def test_upgrade_archives_only_current_legacy_profile_and_matches_metadata(tmp_path):
    path = tmp_path / "profile-archive-legacy.db"
    config = migration_config(path)
    command.upgrade(config, "0011")
    engine = create_engine(f"sqlite:///{path}")
    created_at = datetime(2026, 1, 2, 3, 4, 5, 123456, tzinfo=UTC)
    updated_at = datetime(2026, 11, 20, 9, 8, 7, 654321, tzinfo=UTC)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO t_indicator_profile "
                "(id,name,name_key,timeframe,price_adjustment,market_scope,parameters,"
                "algorithm_version,version,created_at,updated_at) VALUES "
                "(:id,:name,:name_key,:timeframe,:adjustment,:scope,:parameters,:algorithm,"
                ":version,:created_at,:updated_at)"
            ),
            {
                "id": PROFILE_ID,
                "name": "旧指标配置",
                "name_key": "a" * 64,
                "timeframe": "day",
                "adjustment": "raw",
                "scope": "ALL",
                "parameters": json.dumps(PARAMETERS),
                "algorithm": "daily-v1",
                "version": 7,
                "created_at": created_at,
                "updated_at": updated_at,
            },
        )
        old_row = dict(
            connection.execute(
                text("SELECT * FROM t_indicator_profile WHERE id=:id"), {"id": PROFILE_ID}
            )
            .mappings()
            .one()
        )

    command.upgrade(config, "0012")
    with engine.begin() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "0012"
        revision = (
            connection.execute(
                text("SELECT * FROM t_indicator_profile_revision WHERE profile_id=:id"),
                {"id": PROFILE_ID},
            )
            .mappings()
            .one()
        )
        snapshot = {
            "id": PROFILE_ID,
            "name": "旧指标配置",
            "timeframe": "day",
            "price_adjustment": "raw",
            "market_scope": "ALL",
            "parameters": PARAMETERS,
            "algorithm_version": "daily-v1",
            "version": 7,
            "created_at": created_at.isoformat().replace("+00:00", "Z"),
            "updated_at": updated_at.isoformat().replace("+00:00", "Z"),
            "parameter_hash": hashlib.sha256(
                json.dumps(PARAMETERS, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
        }
        expected_hash = hashlib.sha256(
            json.dumps(
                snapshot,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            ).encode()
        ).hexdigest()
        assert revision["version"] == 7
        assert revision["action"] == "BASELINE"
        assert json.loads(revision["snapshot"]) == snapshot
        assert revision["snapshot_sha256"] == expected_hash
        assert revision["archived_at"] is not None
        assert (
            connection.scalar(
                text("SELECT count(*) FROM t_indicator_profile_revision WHERE profile_id=:id"),
                {"id": PROFILE_ID},
            )
            == 1
        )
        defaults = (
            connection.execute(
                text(
                    "SELECT context_key,revision,revision_id,updated_at "
                    "FROM t_indicator_profile_default"
                )
            )
            .mappings()
            .all()
        )
        assert {row["context_key"] for row in defaults} == DEFAULT_CONTEXTS
        assert len(defaults) == 9
        assert all(
            row["revision"] == 0 and row["revision_id"] is None and row["updated_at"] is None
            for row in defaults
        )
        assert (
            compare_metadata(
                MigrationContext.configure(
                    connection,
                    opts={
                        "compare_type": True,
                        # 此测试固定验收0012；后续批次的模型不属于该版本。
                        "include_object": lambda obj, name, kind, reflected, compare_to: (
                            not later_alert_object(obj, name, kind)
                        ),
                    },
                ),
                Base.metadata,
            )
            == []
        )
        assert (
            dict(
                connection.execute(
                    text("SELECT * FROM t_indicator_profile WHERE id=:id"), {"id": PROFILE_ID}
                )
                .mappings()
                .one()
            )
            == old_row
        )
    with pytest.raises(RuntimeError, match="拒绝降级"):
        command.downgrade(config, "0011")
    engine.dispose()


def test_empty_upgrade_downgrade_and_reupgrade_preserve_nine_defaults(tmp_path):
    path = tmp_path / "profile-archive-empty.db"
    config = migration_config(path)
    command.upgrade(config, "0012")
    command.upgrade(config, "0012")
    engine = create_engine(f"sqlite:///{path}")
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM t_indicator_profile_revision")) == 0
        assert connection.scalar(text("SELECT count(*) FROM t_indicator_profile_default")) == 9
    command.downgrade(config, "0011")
    assert not {
        "t_indicator_profile_revision",
        "t_indicator_profile_default",
    }.intersection(inspect(engine).get_table_names())
    command.upgrade(config, "0012")
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM t_indicator_profile_revision")) == 0
        assert connection.scalar(text("SELECT count(*) FROM t_indicator_profile_default")) == 9
    engine.dispose()


def test_default_revision_change_blocks_downgrade(tmp_path):
    path = tmp_path / "profile-archive-default-change.db"
    config = migration_config(path)
    command.upgrade(config, "0012")
    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE t_indicator_profile_default SET revision=1 WHERE context_key='day:raw:CN'")
        )
    with pytest.raises(RuntimeError, match="拒绝降级"):
        command.downgrade(config, "0011")
    with engine.connect() as connection:
        assert (
            connection.scalar(
                text(
                    "SELECT revision FROM t_indicator_profile_default "
                    "WHERE context_key='day:raw:CN'"
                )
            )
            == 1
        )
    engine.dispose()


def test_offline_upgrade_and_downgrade_are_rejected():
    config = Config(str(ROOT / "alembic.ini"), output_buffer=StringIO())
    config.attributes["connection_url"] = "mysql+asyncmy://unused:unused@localhost/unused"
    with pytest.raises(RuntimeError, match="在线执行"):
        command.upgrade(config, "0011:0012", sql=True)
    with pytest.raises(RuntimeError, match="在线降级"):
        command.downgrade(config, "0012:0011", sql=True)


def test_mysql_archive_and_default_model_ddl_types():
    dialect = mysql.dialect()
    revision_ddl = str(CreateTable(IndicatorProfileRevision.__table__).compile(dialect=dialect))
    default_ddl = str(CreateTable(IndicatorProfileDefault.__table__).compile(dialect=dialect))
    for expected in (
        "version INTEGER NOT NULL",
        "snapshot JSON NOT NULL",
        "snapshot_sha256 VARCHAR(64) NOT NULL",
        "archived_at DATETIME(6) NOT NULL",
        "UNIQUE (profile_id, version)",
        "CHECK (version >= 1)",
    ):
        assert expected in revision_ddl
    for expected in (
        "context_key VARCHAR(40) NOT NULL",
        "revision INTEGER NOT NULL",
        "revision_id VARCHAR(36)",
        "updated_at DATETIME(6)",
        "FOREIGN KEY(revision_id) REFERENCES t_indicator_profile_revision (id)",
    ):
        assert expected in default_ddl
