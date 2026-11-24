"""合成拆并股事实验收：精确数量、不生现金、冲正/历史/升级兼容。"""

import json
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from migration_filters import later_alert_object
from sqlalchemy import create_engine, inspect, text
from test_portfolio import ROOT, TOKEN, URL, accepted, account, post, security
from test_portfolio import client as client  # noqa: F401

from cross_market.modules.portfolio.application.snapshots import LEDGER_FIELDS, _hash, _ledger_hash
from cross_market.modules.portfolio.domain.as_of import FrozenFactEvent, select_records
from cross_market.modules.portfolio.domain.replay import Fact, ReplayError, replay
from cross_market.modules.portfolio.infrastructure.models import Entry
from cross_market.shared.database import Base

D = Decimal


def split(new=2, old=1, step="1"):
    return Fact(
        "SPLIT", "s", split_new_shares=new, split_old_shares=old, split_quantity_step=D(step)
    )


def seed(quantity="100"):
    return [Fact("DEPOSIT", amount=D(10000)), Fact("BUY", "s", D(quantity), D(10), fee=D(5))]


def test_split_consolidation_and_sale_preserve_cost_cash_and_income():
    before = replay(seed())
    after = replay(seed() + [split()])
    assert after.positions["s"].quantity == 200
    assert after.positions["s"].average_cost == D("5.025")
    for key in (
        "cash_balance",
        "total_cost",
        "realized_pnl",
        "dividend_income",
        "external_net_flow",
        "internal_net_flow",
        "standalone_fees",
    ):
        assert getattr(before, key) == getattr(after, key)
    sale = replay(seed() + [split(), Fact("SELL", "s", D(50), D(8))])
    assert sale.positions["s"].total_cost == D("753.75")
    assert sale.realized_pnl == D("148.75")
    back = replay(seed() + [split(), split(1, 2)])
    assert back == before


@pytest.mark.parametrize(
    "action",
    [
        split(1, 3),
        split(0, 1),
        split(1, 1),
        split(1000000000, 1),
        split(True, 1),
        split(2, 1, "0.1"),
        replace(split(), security_id=None),
        replace(split(), amount=D(1)),
        replace(split(), fee=D(1)),
        replace(split(), tax=D(1)),
        replace(split(), quantity=D(1)),
        replace(split(), price=D(1)),
    ],
)
def test_reject_invalid_or_inexact_split(action):
    with pytest.raises(ReplayError):
        replay(seed("1") + [action])


def test_empty_position_fractional_precision_and_quantity_range():
    with pytest.raises(ReplayError, match="有效持仓"):
        replay([split()])
    with pytest.raises(ReplayError, match="零股"):
        replay(seed("1") + [split(1, 2)])
    assert replay(seed("1") + [split(1, 2, "0.00000001")]).positions["s"].quantity == D("0.5")
    with pytest.raises(ReplayError, match="零股"):
        replay(seed("0.00000001") + [split(1, 2, "0.00000001")])
    with pytest.raises(ReplayError, match="累计持仓数量"):
        replay(
            [
                Fact("DEPOSIT", amount=D(1000000000)),
                Fact("BUY", "s", D("9999999999999999"), D("0.00000001")),
                split(),
            ]
        )


def summary(client, owner):
    return client.get(f"{URL}/{owner}/summary", headers=TOKEN).json()


def create_seed(client, currency="CNY", symbol="CN:600519", exchange="SSE", quantity="100"):
    owner = account(client, currency)["id"]
    sid = security(client, symbol, exchange)
    accepted(post(client, owner, "DEPOSIT", amount="10000"))
    accepted(post(client, owner, "BUY", security_id=sid, quantity=quantity, price="10", fee="5"))
    return owner, sid


def action(client, owner, sid, new="2", old="1", **extra):
    return post(
        client,
        owner,
        "SPLIT",
        security_id=sid,
        split_new_shares=new,
        split_old_shares=old,
        note="SYNTHETIC 券商股份变更单",
        **extra,
    )


def reverse(client, owner, row):
    return client.post(
        f"{URL}/{owner}/entries/{row['id']}/reverse",
        headers=TOKEN,
        json={"request_id": str(uuid4()), "reason": "合成验收纠错"},
    )


def database(client):
    with sqlite3.connect(client.app.state.engine.url.database) as c:
        return {
            name: c.execute(f"SELECT * FROM {name} ORDER BY 1").fetchall()
            for name in (
                "t_account",
                "t_portfolio_transaction",
                "t_cash_transaction",
                "t_portfolio_position",
            )
        }


def test_http_split_no_cash_reversal_and_backdated_dependency(client):
    owner, sid = create_seed(client)
    previous = summary(client, owner)
    row = accepted(action(client, owner, sid))
    assert row["split_quantity_step"] == "1.00000000"
    assert row["split_new_shares"] == "2" and row["split_old_shares"] == "1"
    assert row["gross_amount"] == row["cash_delta"] == "0.00000000"
    after = summary(client, owner)
    assert after["cash_balance"] == previous["cash_balance"]
    assert after["total_cost"] == previous["total_cost"]
    assert after["positions"][0]["quantity"] == "200.00000000"
    assert len(database(client)["t_cash_transaction"]) == 2
    sale = accepted(post(client, owner, "SELL", security_id=sid, quantity="150", price="8"))
    stable = database(client)
    assert reverse(client, owner, row).json()["code"] == "LEDGER_REPLAY_INVALID"
    assert database(client) == stable
    accepted(reverse(client, owner, sale))
    undo = accepted(reverse(client, owner, row))
    assert undo["split_new_shares"] == "2"
    assert undo["split_quantity_step"] == "1.00000000"
    assert len(database(client)["t_cash_transaction"]) == 4
    assert summary(client, owner)["positions"] == previous["positions"]
    assert summary(client, owner)["cash_balance"] == previous["cash_balance"]


@pytest.mark.parametrize(
    "new,old",
    [
        ("0", "1"),
        ("1", "1"),
        ("01", "2"),
        ("1.0", "2"),
        ("1e2", "1"),
        (2, "1"),
        (True, "1"),
        ("1000000000", "1"),
        (None, "1"),
    ],
)
def test_strict_ratio_strings(client, new, old):
    owner, sid = create_seed(client)
    before = database(client)
    assert action(client, owner, sid, new, old).status_code == 422
    assert database(client) == before


def test_shape_source_and_market_precision(client):
    owner, sid = create_seed(client, quantity="1")
    before = database(client)
    assert action(client, owner, sid, "1", "2").json()["code"] == "LEDGER_REPLAY_INVALID"
    for extra in ({"fee": "1"}, {"amount": "1"}, {"price": "1"}, {"quantity": "1"}):
        assert action(client, owner, sid, **extra).status_code == 422
    assert (
        post(
            client,
            owner,
            "SPLIT",
            security_id=sid,
            split_new_shares="2",
            split_old_shares="1",
            note="  ",
        ).status_code
        == 422
    )
    assert post(client, owner, "DEPOSIT", amount="1", split_new_shares="2").status_code == 422
    assert database(client) == before
    usd, usid = create_seed(client, "USD", "US:AAPL", "NASDAQ", "1")
    row = accepted(action(client, usd, usid, "1", "2"))
    assert row["split_quantity_step"] == "0.00000001"
    assert summary(client, usd)["positions"][0]["quantity"] == "0.50000000"
    hkd, hsid = create_seed(client, "HKD", "HK:00700", "HKEX", "1")
    assert action(client, hkd, hsid, "1", "2").status_code == 409


def test_extreme_consolidation_average_cost_overflow_rolls_back(client):
    owner = account(client, "USD")["id"]
    sid = security(client, "US:AAPL", "NASDAQ")
    for _ in range(2):
        accepted(post(client, owner, "DEPOSIT", amount="9999999999999999"))
    accepted(post(client, owner, "BUY", security_id=sid, quantity="2", price="9999999999999999"))
    before = database(client)
    assert action(client, owner, sid, "1", "200000000").json()["code"] == "LEDGER_REPLAY_INVALID"
    assert database(client) == before
    assert summary(client, owner)["positions"][0]["quantity"] == "2.00000000"


def test_valid_split_correction_recomputes_dependent_sale_cost(client):
    owner, sid = create_seed(client)
    row = accepted(action(client, owner, sid))
    accepted(post(client, owner, "SELL", security_id=sid, quantity="50", price="8"))
    assert summary(client, owner)["realized_pnl"] == "148.75000000"
    accepted(reverse(client, owner, row))
    corrected = summary(client, owner)
    assert corrected["realized_pnl"] == "-102.50000000"
    assert corrected["positions"][0]["quantity"] == "50.00000000"
    assert corrected["total_cost"] == "502.50000000"


def test_split_offline_downgrade_refuses_unchecked_data_loss():
    from io import StringIO

    config = Config(str(ROOT / "alembic.ini"), output_buffer=StringIO())
    config.attributes["connection_url"] = "mysql+asyncmy://unused:unused@localhost/unused"
    with pytest.raises(RuntimeError, match="仅允许在线降级"):
        command.downgrade(config, "0011:0010", sql=True)


def test_split_idempotency_and_legacy_request_digest(client):
    owner, sid = create_seed(client)
    req = str(uuid4())
    row = accepted(action(client, owner, sid, request_id=req))
    assert accepted(action(client, owner, sid, request_id=req)) == row
    assert action(client, owner, sid, "3", request_id=req).json()["code"] == "IDEMPOTENCY_CONFLICT"
    with sqlite3.connect(client.app.state.engine.url.database) as c:
        payload, digest = c.execute(
            "SELECT request_payload,request_hash FROM t_portfolio_transaction "
            "WHERE account_id=? AND kind='DEPOSIT'",
            (owner,),
        ).fetchone()
        original = json.loads(payload)
    assert "split_new_shares" not in original
    assert (
        sha256(json.dumps(original, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        == digest
    )
    retry = accepted(client.post(f"{URL}/{owner}/entries", headers=TOKEN, json=original))
    assert retry["request_id"] == original["request_id"]


def test_asof_replays_split_and_freezes_ratio_in_audit():
    at = datetime(2026, 1, 1, tzinfo=UTC)
    facts = seed() + [split()]
    records = [
        FrozenFactEvent(str(i), "a", i, f.kind, at, at, "ACTIVE", None, None, f)
        for i, f in enumerate(facts, 1)
    ]
    query = dict(account_id="a", cutoff=at, known_at=at, view="RECORDED")
    initial = select_records(records, **query)
    assert initial.result.positions["s"].quantity == 200
    records[-1] = replace(records[-1], fact=split(3, 1))
    changed = select_records(records, **query)
    assert changed.result.positions["s"].quantity == 300
    assert changed.audit_sha256 != initial.audit_sha256


@pytest.mark.parametrize(
    "changed",
    [
        {"split_new_shares": 3},
        {"split_old_shares": 3},
        {"split_quantity_step": D("0.00000001")},
    ],
)
def test_all_split_fields_are_historical_audit_inputs(changed):
    at = datetime(2026, 1, 1, tzinfo=UTC)
    records = [
        FrozenFactEvent(str(i), "a", i, f.kind, at, at, "ACTIVE", None, None, f)
        for i, f in enumerate(seed("300") + [split()], 1)
    ]
    query = dict(account_id="a", cutoff=at, known_at=at, view="RECORDED")
    before = select_records(records, **query)
    records[-1] = replace(records[-1], fact=replace(records[-1].fact, **changed))
    assert select_records(records, **query).audit_sha256 != before.audit_sha256


def test_split_recorded_known_window_survives_later_correction(client):
    from datetime import timedelta

    owner, sid = create_seed(client)
    row = accepted(action(client, owner, sid))
    recorded_at = datetime.now(UTC)
    path = f"{URL}/{owner}/as-of"
    query = {"cutoff": recorded_at.isoformat(), "known_at": recorded_at.isoformat()}
    initial = client.post(path, headers=TOKEN, json=query).json()
    assert initial["summary"]["positions"][0]["quantity"] == "200.00000000"
    correction = accepted(reverse(client, owner, row))
    # 精确设置合成纠错录入在知悉窗口之后，避免依赖墙上时钟分辨率。
    later = (recorded_at + timedelta(microseconds=1)).replace(tzinfo=None).isoformat(" ")
    with sqlite3.connect(client.app.state.engine.url.database) as c:
        c.execute(
            "UPDATE t_portfolio_transaction SET created_at=?,occurred_at=? WHERE id=?",
            (later, later, correction["id"]),
        )
    again = client.post(path, headers=TOKEN, json=query).json()
    assert again["audit_sha256"] == initial["audit_sha256"]
    assert again["summary"]["positions"] == initial["summary"]["positions"]
    restated = client.post(
        path, headers=TOKEN, json={"cutoff": recorded_at.isoformat(), "view": "RESTATED"}
    ).json()
    assert restated["summary"]["positions"][0]["quantity"] == "100.00000000"
    assert restated["audit_sha256"] != initial["audit_sha256"]


def test_real_0010_facts_and_snapshot_keep_idempotency_and_prefix_after_upgrade(client):
    owner = account(client)["id"]
    row = accepted(post(client, owner, "DEPOSIT", amount="123.12345678"))
    frozen = client.post(
        "/api/v1/portfolio/snapshots",
        headers=TOKEN,
        json={"request_id": str(uuid4()), "base_currency": "CNY"},
    )
    assert frozen.status_code == 201, frozen.text
    path = client.app.state.engine.url.database
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = f"sqlite+aiosqlite:///{path}"
    command.downgrade(config, "0010")
    with sqlite3.connect(path) as c:
        old = c.execute("SELECT * FROM t_portfolio_transaction").fetchone()
        snapshot_before = c.execute("SELECT * FROM t_asset_observation_snapshot").fetchone()
        payload = json.loads(
            c.execute("SELECT request_payload FROM t_portfolio_transaction").fetchone()[0]
        )
        assert "split_new_shares" not in payload
    command.upgrade(config, "head")
    with sqlite3.connect(path) as c:
        current = c.execute("SELECT * FROM t_portfolio_transaction").fetchone()
        assert current[:-3] == old and current[-3:] == (None, None, None)
        assert c.execute("SELECT * FROM t_asset_observation_snapshot").fetchone() == snapshot_before
    retried = accepted(client.post(f"{URL}/{owner}/entries", headers=TOKEN, json=payload))
    assert retried == row
    read = client.get("/api/v1/portfolio/snapshots/" + frozen.json()["id"], headers=TOKEN)
    assert read.status_code == 200 and read.json() == frozen.json()
    # 新快照与旧前缀仍可比较，不因新增空比例列误判为账本修订。
    next_snapshot = client.post(
        "/api/v1/portfolio/snapshots",
        headers=TOKEN,
        json={"request_id": str(uuid4()), "base_currency": "CNY"},
    )
    assert next_snapshot.status_code == 201, next_snapshot.text
    assert next_snapshot.json()["comparison"]["status"] == "COMPARABLE"
    assert next_snapshot.json()["comparison"]["interval_pnl"] == "0.00000000"


def test_snapshot_legacy_prefix_unchanged_and_split_ratio_hashed():
    at = datetime(2026, 1, 1, tzinfo=UTC)
    values = dict.fromkeys(LEDGER_FIELDS)
    values.update(id="a", occurred_at=at)
    row = Entry(**values)
    old = _hash(
        [{**{key: getattr(row, key) for key in LEDGER_FIELDS}, "occurred_at": at.isoformat()}]
    )
    assert _ledger_hash([row], at) == old
    row.split_new_shares, row.split_old_shares, row.split_quantity_step = "2", "1", "1.00000000"
    changed = _ledger_hash([row], at)
    assert changed != old
    for field, value in (
        ("split_new_shares", "3"),
        ("split_old_shares", "2"),
        ("split_quantity_step", "0.00000001"),
    ):
        original = getattr(row, field)
        setattr(row, field, value)
        assert _ledger_hash([row], at) != changed
        setattr(row, field, original)


def test_split_migration_preserves_legacy_and_blocks_lossy_downgrade(tmp_path):
    path = tmp_path / "split-migration.db"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = f"sqlite+aiosqlite:///{path}"
    command.upgrade(config, "0010")
    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as c:
        c.execute(
            text("INSERT INTO t_account VALUES ('a','legacy','key','CNY',1,1,1,:at,:at)"),
            {"at": datetime(2026, 1, 1)},
        )
        original = dict(c.execute(text("SELECT * FROM t_account")).mappings().one())
    command.upgrade(config, "0011")
    with engine.begin() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "0011"
        assert (
            compare_metadata(
                MigrationContext.configure(
                    c,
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
                            and not later_alert_object(obj, name, kind)
                        ),
                    },
                ),
                Base.metadata,
            )
            == []
        )
        assert dict(c.execute(text("SELECT * FROM t_account")).mappings().one()) == original
    command.downgrade(config, "0010")
    assert not any(
        col["name"].startswith("split_")
        for col in inspect(engine).get_columns("t_portfolio_transaction")
    )
    command.upgrade(config, "head")
    with engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO t_portfolio_transaction "
                "(id,account_id,sequence,request_id,request_hash,request_payload,kind,occurred_at,"
                "currency,quantity,price,amount,fee,tax,gross_amount,cash_delta,status,note,created_at,"
                "split_new_shares,split_old_shares,split_quantity_step) VALUES "
                "('s','a',1,'r','h','{}','SPLIT',:at,'CNY','0','0','0','0','0','0','0',"
                "'ACTIVE','synthetic',:at,'2','1','1.00000000')"
            ),
            {"at": datetime(2026, 1, 1)},
        )
    with pytest.raises(RuntimeError, match="拒绝降级"):
        command.downgrade(config, "0010")
    with engine.connect() as c:
        assert c.scalar(text("SELECT split_new_shares FROM t_portfolio_transaction")) == "2"
    engine.dispose()
