import json
from datetime import datetime
from io import StringIO
from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from migration_filters import later_alert_object
from sqlalchemy import create_engine, inspect, text

from cross_market.shared.database import Base

ROOT = Path(__file__).resolve().parents[1]


def test_snapshot_migration_preserves_fx_and_exact_payload(tmp_path):
    path = tmp_path / "observation-migration.db"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = f"sqlite+aiosqlite:///{path}"
    command.upgrade(config, "0009")
    engine = create_engine(f"sqlite:///{path}")
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO t_fx_rate_batch "
                    "(id,content_hash,source,source_url,reference_date,pivot_currency,"
                    "eur_rates,raw_body,raw_sha256,fetched_at) "
                    "VALUES ('old-fx',:hash,'FRANKFURTER_ECB_REFERENCE',:url,"
                    "'2026-11-20','EUR',:rates,:raw,:hash,:at)"
                ),
                {
                    "hash": "a" * 64,
                    "url": "https://api.frankfurter.dev/v1/latest",
                    "rates": json.dumps({"CNY": "7.1", "HKD": "8", "USD": "1"}),
                    "raw": "audit",
                    "at": datetime(2026, 11, 21, 1, 2, 3, 456789),
                },
            )
            original = dict(
                connection.execute(text("SELECT * FROM t_fx_rate_batch")).mappings().one()
            )
        command.upgrade(config, "0010")
        with engine.begin() as connection:
            assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "0010"
            assert (
                compare_metadata(
                    MigrationContext.configure(
                        connection,
                        opts={
                            "compare_type": True,
                            "include_object": lambda obj, name, kind, reflected, compare_to: (
                                (
                                    kind != "table"
                                    or name
                                    not in {
                                        "t_indicator_profile_revision",
                                        "t_indicator_profile_default",
                                    }
                                )
                                and not (kind == "column" and name.startswith("split_"))
                                and not later_alert_object(obj, name, kind)
                            ),
                        },
                    ),
                    Base.metadata,
                )
                == []
            )
            payload = {"amount": "123456789012345678901234567890.12345678", "note": "审计"}
            connection.execute(
                text(
                    "INSERT INTO t_asset_observation_snapshot "
                    "(id,request_id,request_hash,base_currency,generated_at,note,"
                    "ledger_prefix_sha256,payload,payload_sha256) "
                    "VALUES ('s','req',:hash,'CNY',:at,'memo',:hash,:payload,:hash)"
                ),
                {
                    "hash": "b" * 64,
                    "at": datetime(2026, 11, 22, 1, 2, 3, 987654),
                    "payload": json.dumps(payload),
                },
            )
        command.upgrade(config, "0010")
        with engine.connect() as connection:
            row = (
                connection.execute(text("SELECT * FROM t_asset_observation_snapshot"))
                .mappings()
                .one()
            )
            assert json.loads(row["payload"]) == payload
            assert row["generated_at"].endswith("987654")
            assert (
                dict(connection.execute(text("SELECT * FROM t_fx_rate_batch")).mappings().one())
                == original
            )
        command.downgrade(config, "0009")
        assert "t_asset_observation_snapshot" not in inspect(engine).get_table_names()
        with engine.connect() as connection:
            assert (
                dict(connection.execute(text("SELECT * FROM t_fx_rate_batch")).mappings().one())
                == original
            )
        command.upgrade(config, "0010")
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT count(*) FROM t_asset_observation_snapshot")) == 0
    finally:
        engine.dispose()


def test_snapshot_mysql_ddl_has_unique_request_and_microseconds():
    output = StringIO()
    config = Config(str(ROOT / "alembic.ini"), output_buffer=output)
    config.attributes["connection_url"] = "mysql+asyncmy://unused:unused@localhost/unused"
    command.upgrade(config, "0009:0010", sql=True)
    sql = output.getvalue()
    for expected in (
        "UNIQUE (request_id)",
        "generated_at DATETIME(6) NOT NULL",
        "payload JSON NOT NULL",
        "ledger_prefix_sha256 VARCHAR(64) NOT NULL",
        "payload_sha256 VARCHAR(64) NOT NULL",
        "CREATE INDEX ix_observation_snapshot_history ON t_asset_observation_snapshot "
        "(base_currency, generated_at, id)",
    ):
        assert expected in sql
