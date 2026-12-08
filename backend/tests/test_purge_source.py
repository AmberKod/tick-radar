"""按源清除工具的专项：只验证「删什么、不删什么、删完怎么证明」。

不连数据库、不连 Docker：Runner 用假实现注入，断言的是**语句本身**。
这类合规工具最怕的不是删不掉，是删错——所以测试的重点全在边界上。
"""

import json
import re
import sqlite3

import fakeredis
import pytest

from cross_market.operations.purge_source import (
    ADVISORY_TARGETS,
    DB_TARGETS,
    REDIS_PATTERNS,
    REDIS_SCRIPT,
    PurgeError,
    apply,
    count_sql,
    delete_sql,
    inventory,
    main,
    plan,
    source_match,
    transaction_sql,
    validate_source,
)

TABLE_IN_SQL = re.compile(r"^\s*(?:SELECT COUNT\(\*\) FROM|DELETE FROM)\s+(\w+)")


class FakeRunner:
    """记录所有语句；DELETE 之后把对应表的计数清零，用来验证复核逻辑。"""

    def __init__(self, counts=None):
        self.counts = dict(counts or {})
        self.statements = []
        self.redis_calls = []

    def sql(self, statement):
        self.statements.append(statement)
        match = TABLE_IN_SQL.search(statement)
        table = match.group(1) if match else ""
        if statement.startswith("DELETE"):
            self.counts[table] = 0
            return []
        return [[str(self.counts.get(table, 0))]]

    def transaction(self, steps):
        self.steps = list(steps)
        for deletion, verification in steps:
            self.sql(deletion)
            remaining = int(self.sql(verification)[0][0])
            if remaining:
                raise PurgeError(f"清除后仍有匹配记录：{verification} -> {remaining}")

    def redis_eval(self, script, pattern):
        self.redis_calls.append((script, pattern))
        return 7


# --- 源名校验：这是 SQL 注入的结构性防线 -------------------------------------


@pytest.mark.parametrize(
    "source",
    ["finnhub", "tencent_public", "tdx", "alpaca_minute_iex", "a", "f2"],
)
def test_valid_source_names_pass(source):
    assert validate_source(source) == source


@pytest.mark.parametrize(
    "source",
    [
        "",
        "Finnhub",  # 大写：源名一律小写，混用会导致同源两份数据
        "finnhub'",  # 引号闭合
        "x' OR 1=1 --",
        "finnhub_rest;DROP TABLE t_account",
        "finnhub%",
        "finnhub-hk",
        "  finnhub",
        "a" * 65,
    ],
)
def test_dangerous_source_names_are_rejected(source):
    with pytest.raises(PurgeError):
        validate_source(source)


# --- 匹配表达式：不能用 LIKE ------------------------------------------------


def test_source_match_uses_regexp_not_like():
    """`_` 在 LIKE 里是单字符通配符，`finnhub_%` 会误伤 `finnhubX...`；REGEXP 没有歧义。"""
    clause = source_match("data_source", "finnhub")
    assert "LIKE" not in clause
    assert "data_source = 'finnhub'" in clause
    assert "REGEXP '^finnhub_[A-Za-z0-9_]*$'" in clause


def test_source_match_revalidates_for_direct_callers():
    """保护 Python API 调用者；不能只靠 CLI 参数校验防 SQL 注入。"""
    with pytest.raises(PurgeError):
        source_match("data_source", "x' OR 1=1 --")


def test_family_match_covers_measured_suffix_but_not_lookalike():
    """族名匹配要能命中 `finnhub_rest`，但 `finnhubx` 这类同名不同源不能进来。"""
    pattern = re.compile("^finnhub_[A-Za-z0-9_]*$")
    assert pattern.match("finnhub_rest")
    assert pattern.match("finnhub_ws")
    assert not pattern.match("finnhubx")
    assert not pattern.match("finnhub")


# --- 允许清单：语句只能落在清单内的表 ---------------------------------------


def test_delete_statements_only_target_allowlisted_tables():
    allowed = {target.table for target in DB_TARGETS}
    for target in DB_TARGETS:
        assert target.expression or target.scope, f"{target.table} 必须写清来源识别方式"
        assert target.table in delete_sql(target, "finnhub")
        assert TABLE_IN_SQL.search(delete_sql(target, "finnhub")).group(1) in allowed


def test_notification_purge_uses_safe_foreign_key_order():
    tables = [target.table for target in DB_TARGETS]
    assert tables.index("t_alert_delivery") < tables.index("t_alert_outbox")
    assert tables.index("t_notification_inbox") < tables.index("t_alert_outbox")
    assert tables.index("t_alert_outbox") < tables.index("t_alert_log")
    runner = FakeRunner()
    result = plan(runner, "finnhub")
    assert "JSON_EXTRACT(quote, '$.source')" in result["db"][0]["sql"]
    assert "t_alert_delivery" in result["db"][0]["sql"]
    assert "t_notification_inbox" in result["db"][1]["sql"]


def test_notification_chain_deletes_target_source_only_with_real_foreign_keys():
    """内存 SQLite 开启外键，执行真实生成的 WHERE/DELETE，验证跨源隔离。"""
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys=ON")
    connection.create_function(
        "JSON_EXTRACT", 2, lambda value, path: json.loads(value).get(path.removeprefix("$."))
    )
    connection.create_function("JSON_UNQUOTE", 1, lambda value: value)
    connection.create_function(
        "REGEXP", 2, lambda pattern, value: bool(value is not None and re.search(pattern, value))
    )
    connection.executescript("""
        CREATE TABLE t_alert_log(id TEXT PRIMARY KEY, quote TEXT);
        CREATE TABLE t_strategy_observation(id TEXT PRIMARY KEY, data_source TEXT);
        CREATE TABLE t_alert_outbox(id TEXT PRIMARY KEY, event_id TEXT);
        CREATE TABLE t_notification_inbox(
            id TEXT PRIMARY KEY, event_id TEXT,
            outbox_id TEXT REFERENCES t_alert_outbox(id));
        CREATE TABLE t_alert_delivery(
            id TEXT PRIMARY KEY, outbox_id TEXT REFERENCES t_alert_outbox(id));
    """)
    for prefix, source in (("target", "finnhub_rest"), ("keep", "tencent_public"),
                           ("lookalike", "finnhubx")):
        connection.execute("INSERT INTO t_alert_log VALUES (?, ?)",
                           (prefix, json.dumps({"source": source})))
        connection.execute("INSERT INTO t_strategy_observation VALUES (?, ?)", (prefix, source))
        for channel in ("inapp", "email"):
            outbox = prefix + channel
            connection.execute("INSERT INTO t_alert_outbox VALUES (?, ?)", (outbox, prefix))
            connection.execute("INSERT INTO t_alert_delivery VALUES (?, ?)", (outbox, outbox))
        connection.execute("INSERT INTO t_notification_inbox VALUES (?, ?, ?)",
                           (prefix, prefix, prefix + "inapp"))
    connection.commit()
    try:
        with connection:
            for target in DB_TARGETS:
                connection.execute(delete_sql(target, "finnhub"))
                assert connection.execute(count_sql(target, "finnhub")).fetchone()[0] == 0
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        for target in DB_TARGETS:
            remaining = connection.execute(f"SELECT id FROM {target.table}").fetchall()
            assert remaining
            assert all(not row[0].startswith("target") for row in remaining)
            assert any(row[0].startswith("keep") for row in remaining)
            assert any(row[0].startswith("lookalike") for row in remaining)
    finally:
        connection.close()


def test_transaction_sql_uses_same_session_and_asserts_each_delete():
    steps = [("DELETE FROM child", "SELECT COUNT(*) FROM child"),
             ("DELETE FROM parent", "SELECT COUNT(*) FROM parent")]
    sql = transaction_sql(steps)
    assert sql.index("START TRANSACTION") < sql.index("DELETE FROM child")
    assert sql.index("DELETE FROM child") < sql.index("INSERT INTO purge_assert_zero")
    assert sql.index("DELETE FROM parent") < sql.rindex("INSERT INTO purge_assert_zero")
    assert sql.index("DELETE FROM child") < sql.index("DELETE FROM parent")
    assert "CHECK (remaining = 0)" in sql
    assert sql.index("COMMIT") > sql.rindex("INSERT INTO purge_assert_zero")


def test_ledger_tables_are_never_in_the_purge_list():
    """账本表一旦进清单，一次合规操作就会删掉用户的资产记录。"""
    ledger = {
        "t_account",
        "t_portfolio_position",
        "t_portfolio_transaction",
        "t_portfolio_transfer",
        "t_cash_transaction",
        "t_watchlist",
        "t_watchlist_group",
        "t_alert_rule",
        "t_alert_rule_state",
    }
    assert not ledger & {target.table for target in DB_TARGETS}
    assert not ledger & {target.table for target in ADVISORY_TARGETS}


def test_alert_log_source_comes_from_the_json_payload():
    """预警日志没有来源列，来源在 quote 载荷里；写错路径就会一条也删不掉。"""
    target = next(t for t in DB_TARGETS if t.table == "t_alert_log")
    assert "JSON_EXTRACT(quote, '$.source')" in count_sql(target, "finnhub")


# --- 试运行：只读 -----------------------------------------------------------


def test_plan_never_writes_anything():
    runner = FakeRunner({"t_strategy_observation": 4, "t_alert_log": 9})
    result = plan(runner, "finnhub")
    assert [item["rows"] for item in result["db"]] == [0, 0, 0, 4, 9]
    assert result["applied"] is False
    assert all(statement.startswith("SELECT") for statement in runner.statements)
    assert runner.redis_calls == []


def test_plan_reports_the_delete_statement_for_review():
    """试运行必须把将要执行的语句原样给人看，不能只说「将删除 4 行」。"""
    runner = FakeRunner({"t_strategy_observation": 4})
    result = plan(runner, "finnhub")
    target = next(item for item in result["db"] if item["table"] == "t_strategy_observation")
    assert target["sql"].startswith("DELETE FROM t_strategy_observation")
    assert "'finnhub'" in target["sql"]


# --- 执行：删、清缓存、复核 -------------------------------------------------


def test_apply_refuses_to_purge_when_orphan_notification_exists():
    runner = FakeRunner({"t_alert_outbox": 2})
    with pytest.raises(PurgeError, match="孤立通知记录"):
        apply(runner, "finnhub")
    assert not hasattr(runner, "steps")
    assert runner.redis_calls == []


def test_apply_deletes_only_non_empty_tables_then_recounts():
    runner = FakeRunner({"t_strategy_observation": 4, "t_alert_log": 0})
    result = apply(runner, "finnhub")
    deletes = [s for s in runner.statements if s.startswith("DELETE")]
    assert len(deletes) == len(DB_TARGETS)
    assert any("t_strategy_observation" in statement for statement in deletes)
    assert result["remaining"]["t_strategy_observation"] == 0
    assert result["remaining"]["t_alert_log"] == 0
    assert result["applied"] is True


def test_apply_purges_only_quote_cache_not_leases_or_budget_counters():
    """租约和预算计数不是行情数据：清它们会让采集绕过互斥或重置供应商限流。"""
    runner = FakeRunner()
    result = apply(runner, "finnhub")
    assert "FLUSHDB" not in REDIS_SCRIPT.upper()
    assert "SCAN" in REDIS_SCRIPT.upper()
    assert [pattern for _, pattern in runner.redis_calls] == ["market:quote:*"]
    assert all(script == REDIS_SCRIPT for script, _ in runner.redis_calls)
    assert result["redis_removed"] == {"market:quote:*": 7}
    assert "market:refresh:*" not in result["redis_removed"]
    assert "market:upstream:*" not in result["redis_removed"]


def test_apply_fails_loudly_when_rows_survive_the_delete():
    """删完还有剩余就必须失败，而不能静默返回 applied=True。"""

    class StubbornRunner(FakeRunner):
        def sql(self, statement):
            self.statements.append(statement)
            if "WHERE NOT EXISTS" in statement:
                return [["0"]]
            return [] if statement.startswith("DELETE") else [["3"]]

    with pytest.raises(PurgeError, match="清除后仍有匹配记录"):
        apply(StubbornRunner(), "finnhub")


# --- 派生数据：默认不删，且只删叶子表 ---------------------------------------


def test_derived_purge_is_off_by_default():
    runner = FakeRunner({"t_asset_observation_snapshot": 12})
    result = plan(runner, "finnhub")
    assert result["derived"] == []


def test_derived_purge_excludes_tables_that_are_referenced():
    """t_alert_outbox 被投递记录及站内通知外键引用，不能整表盲删。"""
    runner = FakeRunner()
    result = plan(runner, "finnhub", purge_derived=True)
    tables = [item["table"] for item in result["derived"]]
    assert "t_asset_observation_snapshot" in tables
    assert "t_tail_session" in tables
    assert "t_alert_outbox" not in tables


# --- 盘点 -------------------------------------------------------------------


def test_inventory_lists_advisory_storage_and_ledger_guard():
    result = inventory(FakeRunner())
    tables = [item["table"] for item in result["advisory"]]
    assert "t_asset_observation_snapshot" in tables
    assert "t_security" in tables
    assert "t_account" in result["never_touched"]
    assert result["redis_patterns"] == list(REDIS_PATTERNS)


# --- 命令行 -----------------------------------------------------------------


def test_cli_requires_source_or_inventory(capsys):
    with pytest.raises(SystemExit):
        main([])


def test_cli_rejects_invalid_source(capsys, monkeypatch):
    monkeypatch.setattr(
        "cross_market.operations.purge_source.DockerRunner", lambda *a, **k: FakeRunner()
    )
    assert main(["--source", "finnhub' OR 1=1 --"]) == 1
    assert "只允许小写字母" in capsys.readouterr().err


def test_cli_inventory_is_read_only(capsys, monkeypatch):
    runner = FakeRunner()
    monkeypatch.setattr(
        "cross_market.operations.purge_source.DockerRunner", lambda *a, **k: runner
    )
    assert main(["--inventory"]) == 0
    assert all(statement.startswith("SELECT") for statement in runner.statements)
    assert "永不触碰" in capsys.readouterr().out


def test_cli_returns_nonzero_when_verification_fails(capsys, monkeypatch):
    class StubbornRunner(FakeRunner):
        def sql(self, statement):
            if "WHERE NOT EXISTS" in statement:
                return [["0"]]
            return [] if statement.startswith("DELETE") else [["3"]]

    monkeypatch.setattr(
        "cross_market.operations.purge_source.DockerRunner", StubbornRunner
    )
    assert main(["--source", "finnhub", "--apply", "--confirm-writers-stopped"]) == 1
    captured = capsys.readouterr()
    assert "清除后仍有匹配记录" in captured.err
    assert "已执行" not in captured.out


def test_apply_verifies_derived_tables_too():
    class DerivedSurvives(FakeRunner):
        def sql(self, statement):
            if "t_tail_session" in statement:
                return [] if statement.startswith("DELETE") else [["2"]]
            return super().sql(statement)

    with pytest.raises(PurgeError, match="t_tail_session"):
        apply(DerivedSurvives(), "finnhub", purge_derived=True)


def test_apply_derived_success_includes_derived_verification():
    runner = FakeRunner({"t_tail_session": 2, "t_asset_observation_snapshot": 1})
    result = apply(runner, "finnhub", purge_derived=True)
    assert result["remaining"]["t_tail_session"] == 0
    assert result["remaining"]["t_asset_observation_snapshot"] == 0


@pytest.mark.parametrize("arguments", [
    ["--source", "finnhub", "--apply"],
    ["--inventory", "--apply", "--confirm-writers-stopped"],
    ["--inventory", "--source", "finnhub"],
    ["--purge-derived"],
])
def test_unsafe_cli_combinations_fail_before_opening_connections(arguments, monkeypatch):
    def forbidden_runner():
        pytest.fail("参数拒绝之前不应创建数据库连接入口")

    monkeypatch.setattr("cross_market.operations.purge_source.DockerRunner", forbidden_runner)
    with pytest.raises(SystemExit) as error:
        main(arguments)
    assert error.value.code == 2


def test_database_transaction_failure_never_clears_redis():
    class FailingRunner(FakeRunner):
        def transaction(self, steps):
            raise PurgeError("模拟事务失败，连接关闭回滚")

    runner = FailingRunner()
    with pytest.raises(PurgeError, match="事务失败"):
        apply(runner, "finnhub")
    assert runner.redis_calls == []


def test_transaction_assertion_rolls_back_earlier_deletes_in_isolated_database():
    """SQLite内存库执行同一语句生成器的事务及CHECK断言；只适配临时表声明语法。"""
    connection = sqlite3.connect(":memory:")
    connection.execute("CREATE TABLE child(id INTEGER PRIMARY KEY)")
    connection.execute("INSERT INTO child VALUES(1)")
    connection.commit()
    script = transaction_sql([("DELETE FROM child", "SELECT 1")])
    script = script.replace("CREATE TEMPORARY TABLE", "CREATE TEMP TABLE")
    script = script.replace("START TRANSACTION", "BEGIN TRANSACTION")
    try:
        with pytest.raises(sqlite3.IntegrityError):
            connection.executescript(script)
        assert connection.in_transaction
        connection.rollback()
        assert connection.execute("SELECT COUNT(*) FROM child").fetchone()[0] == 1
    finally:
        connection.close()


def test_lua_deletes_quotes_and_preserves_operational_keys():
    """真正执行 Lua，而不是仅断言脚本文字或假 Runner 的固定返回值。"""
    cache = fakeredis.FakeRedis()
    protected = {
        "market:refresh:US:AAPL": "lease-owner",
        "market:upstream:finnhub:budget:123": "50",
        "market:upstream:budget:123": "30",
        "lock:worker": "worker-owner",
        "health:worker": "healthy",
    }
    cache.mset(protected)
    cache.set("market:quote:US:AAPL", '{"source":"finnhub_rest"}')
    cache.set("market:quote:CN:600519", '{"source":"tencent_public"}')
    removed = sum(cache.eval(REDIS_SCRIPT, 0, pattern) for pattern in REDIS_PATTERNS)
    assert removed == 2
    assert not list(cache.scan_iter(match="market:quote:*"))
    for key, value in protected.items():
        assert cache.get(key) == value.encode()
    assert sum(cache.eval(REDIS_SCRIPT, 0, pattern) for pattern in REDIS_PATTERNS) == 0
    cache.close()
