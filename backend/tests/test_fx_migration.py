import json
from datetime import datetime
from hashlib import sha256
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


def test_fx_upgrade_downgrade_preserves_existing_account(tmp_path):
    path = tmp_path / "fx-migration.db"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = f"sqlite+aiosqlite:///{path}"
    command.upgrade(config, "0008")
    engine = create_engine(f"sqlite:///{path}")
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO t_account "
                    "(id,name,name_key,currency,is_active,next_sequence,version,"
                    "created_at,updated_at) "
                    "VALUES ('legacy','旧账户',:key,'USD',0,1,1,:at,:at)"
                ),
                {"key": "a" * 64, "at": datetime(2026, 1, 1, 1, 2, 3, 456789)},
            )
            original = dict(connection.execute(text("SELECT * FROM t_account")).mappings().one())
        command.upgrade(config, "0009")
        with engine.begin() as connection:
            assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "0009"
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
                                        "t_asset_observation_snapshot",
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
            connection.execute(
                text(
                    "INSERT INTO t_fx_rate_batch "
                    "(id,content_hash,source,source_url,reference_date,pivot_currency,"
                    "eur_rates,raw_body,raw_sha256,fetched_at) "
                    "VALUES ('batch',:hash,'FRANKFURTER_ECB_REFERENCE',:url,"
                    "'2026-01-01','EUR',:rates,:raw,:sha,:at)"
                ),
                {
                    "hash": "b" * 64,
                    "url": "https://api.frankfurter.dev/v1/latest",
                    "rates": json.dumps({"CNY": "7.123456789012345678", "HKD": "8", "USD": "1"}),
                    "raw": '{"raw":"audit"}',
                    "sha": sha256(b'{"raw":"audit"}').hexdigest(),
                    "at": datetime(2026, 1, 2, 3, 4, 5, 123456),
                },
            )
        command.upgrade(config, "0009")
        with engine.connect() as connection:
            batch = connection.execute(text("SELECT * FROM t_fx_rate_batch")).mappings().one()
            assert json.loads(batch["eur_rates"])["CNY"] == "7.123456789012345678"
            assert batch["fetched_at"].endswith("123456")
            assert (
                dict(connection.execute(text("SELECT * FROM t_account")).mappings().one())
                == original
            )
        command.downgrade(config, "0008")
        assert "t_fx_rate_batch" not in inspect(engine).get_table_names()
        with engine.connect() as connection:
            assert (
                dict(connection.execute(text("SELECT * FROM t_account")).mappings().one())
                == original
            )
        command.upgrade(config, "0009")
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT count(*) FROM t_fx_rate_batch")) == 0
    finally:
        engine.dispose()


def test_fx_mysql_ddl_retains_date_json_microseconds_and_unique_hash():
    output = StringIO()
    config = Config(str(ROOT / "alembic.ini"), output_buffer=output)
    config.attributes["connection_url"] = "mysql+asyncmy://unused:unused@localhost/unused"
    command.upgrade(config, "0008:0009", sql=True)
    sql = output.getvalue()
    for expected in (
        "reference_date DATE NOT NULL",
        "eur_rates JSON NOT NULL",
        "raw_body TEXT NOT NULL",
        "fetched_at DATETIME(6) NOT NULL",
        "UNIQUE (content_hash)",
        "CREATE INDEX ix_fx_batch_latest ON t_fx_rate_batch (reference_date, fetched_at, id)",
    ):
        assert expected in sql
