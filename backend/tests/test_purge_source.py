"""按源清除工具的专项：只验证「删什么、不删什么、删完怎么证明」。

不连数据库、不连 Docker：Runner 用假实现注入，断言的是**语句本身**。
这类合规工具最怕的不是删不掉，是删错——所以测试的重点全在边界上。
"""

import re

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
    validate_source,
)

TABLE_IN_SQL = re.compile(r"FROM (\w+)")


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
        assert target.expression, f"{target.table} 必须写清怎么认出来源"
        assert TABLE_IN_SQL.search(delete_sql(target, "finnhub")).group(1) in allowed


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
    assert [item["rows"] for item in result["db"]] == [4, 9]
    assert result["applied"] is False
    assert all(statement.startswith("SELECT") for statement in runner.statements)
    assert runner.redis_calls == []


def test_plan_reports_the_delete_statement_for_review():
    """试运行必须把将要执行的语句原样给人看，不能只说「将删除 4 行」。"""
    runner = FakeRunner({"t_strategy_observation": 4})
    result = plan(runner, "finnhub")
    first = result["db"][0]
    assert first["sql"].startswith("DELETE FROM t_strategy_observation")
    assert "'finnhub'" in first["sql"]


# --- 执行：删、清缓存、复核 -------------------------------------------------


def test_apply_deletes_only_non_empty_tables_then_recounts():
    runner = FakeRunner({"t_strategy_observation": 4, "t_alert_log": 0})
    result = apply(runner, "finnhub")
    deletes = [s for s in runner.statements if s.startswith("DELETE")]
    assert len(deletes) == 1
    assert "t_strategy_observation" in deletes[0]
    assert result["remaining"] == {"t_strategy_observation": 0, "t_alert_log": 0}
    assert result["applied"] is True


def test_apply_purges_redis_with_scan_not_flushdb():
    """FLUSHDB 会连 lock:worker 与健康状态一起清掉，等于为了合规制造一次故障。"""
    runner = FakeRunner()
    result = apply(runner, "finnhub")
    assert "FLUSHDB" not in REDIS_SCRIPT.upper()
    assert "SCAN" in REDIS_SCRIPT.upper()
    assert [pattern for _, pattern in runner.redis_calls] == list(REDIS_PATTERNS)
    assert all(script == REDIS_SCRIPT for script, _ in runner.redis_calls)
    assert result["redis_removed"] == dict.fromkeys(REDIS_PATTERNS, 7)


def test_apply_fails_loudly_when_rows_survive_the_delete():
    """删完还有剩余就必须暴露出来，不能静默报「已完成」。"""

    class StubbornRunner(FakeRunner):
        def sql(self, statement):
            self.statements.append(statement)
            return [] if statement.startswith("DELETE") else [["3"]]

    result = apply(StubbornRunner(), "finnhub")
    assert set(result["remaining"].values()) == {3}


# --- 派生数据：默认不删，且只删叶子表 ---------------------------------------


def test_derived_purge_is_off_by_default():
    runner = FakeRunner({"t_asset_observation_snapshot": 12})
    result = plan(runner, "finnhub")
    assert result["derived"] == []


def test_derived_purge_excludes_tables_that_are_referenced():
    """t_alert_outbox 被 t_alert_log 引用，整表删会留下孤儿行。"""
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
