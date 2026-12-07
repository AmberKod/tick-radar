"""按源清除行情数据（合规能力，不是日常运维）。

Finnhub 条款要求「All data must be deleted should your subscription to that data ends」。
这个要求不能靠「到时候再写个 DELETE」来满足，因为真正危险的不是删不掉，是**删错**：
本项目 25 张表里绝大多数是用户账本（账户、持仓、流水、划转、拆并股），一旦按「含价格
就算行情」的思路去清，会把用户的资产记录一起清掉。

所以这里把「删什么」写成**允许清单**，而不是一段 SQL：

- 只操作清单内的表，清单外的表结构性不可能被碰到；
- 每条清单项都写明「用哪个表达式识别来源」，识别不出来的表不进清单，只报数不删；
- 默认只统计（dry-run），`--apply` 才真的执行；
- Redis 一律 SCAN + DEL，**禁止 FLUSHDB**——那会连 `lock:worker` 与健康状态一起清掉，
  等于为了合规制造一次故障。

已知边界（写在这里而不是留给使用者猜）：
- Redis 键名不带来源（`market:quote:<symbol>`），所以按源清除时只能按前缀整体清。
  这些键 TTL 3600 秒，几秒内会被重新采集填回，代价可忽略。
- `t_asset_observation_snapshot` / `t_tail_session` / `t_indicator_profile_revision`
  存的是价格派生结果但**不带来源标识**，无法按源区分。要清它们必须整体删除用户历史，
  故只在 `--inventory` 里报数，需显式 `--purge-derived` 才会动手，且默认不删。
- `t_security.source` 是证券**主数据**来源（如 `TENCENT_LOOKUP`），不是行情序列；
  删掉它会破坏自选与持仓的外键，故只报数、永不删除。
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass

# 源名只允许小写字母、数字与下划线。这个约束是 SQL 注入的结构性防线：
# 语句里的源名来自参数，若不限制字符集，`--source "x' OR 1=1 --"` 就是一条全表删除。
SOURCE_PATTERN = re.compile(r"[a-z][a-z0-9_]{0,63}")

# 行情缓存前缀。键名不含来源，故只能整体清；三者都是短 TTL 或瞬时计数。
REDIS_PATTERNS = ("market:quote:*", "market:refresh:*", "market:upstream:*")

# 只删「名字恰好等于源名，或以 `源名_` 开头」的记录。
# 用 REGEXP 而不是 LIKE：`_` 在 LIKE 里是单字符通配符，`finnhub_%` 会误伤 `finnhubX...`，
# 转义反斜杠又依赖 sql_mode（NO_BACKSLASH_ESCAPES 下失效）。REGEXP 没有这个歧义。
_FAMILY = "^{source}_[A-Za-z0-9_]*$"


@dataclass(frozen=True)
class DbTarget:
    """允许清单里的一项：哪张表、用哪个表达式认出来源、给人看的名字。"""

    table: str
    label: str
    expression: str
    # 叶子表：没有别的表通过外键引用它，整表删除不会撞约束。
    # 非叶子表即使带价格也不许整体删——删它会把引用方一起弄成孤儿行。
    leaf: bool = False


# 允许清单。加表必须同时说清「怎么认出来源」，认不出的表不许进这里。
DB_TARGETS: tuple[DbTarget, ...] = (
    DbTarget(
        "t_strategy_observation",
        "策略观察台账（回测结论，带 data_source 列）",
        "data_source",
    ),
    DbTarget(
        "t_alert_log",
        "预警触发日志（quote 载荷内含 source 字段）",
        "JSON_UNQUOTE(JSON_EXTRACT(quote, '$.source'))",
    ),
)

# 只报数、不删除的存储：含行情派生结果但认不出来源，或属于用户账本。
ADVISORY_TARGETS: tuple[DbTarget, ...] = (
    DbTarget("t_asset_observation_snapshot", "组合估值快照（含价格，无来源列）", "", leaf=True),
    DbTarget("t_tail_session", "A 股尾盘工作流（含价格，无来源列）", "", leaf=True),
    DbTarget("t_alert_outbox", "预警投递载荷（含触发值，被 t_alert_log 引用，不可整表删）", ""),
    DbTarget("t_security", "证券主数据（source 为主数据来源，非行情）", "source"),
)

# SCAN + DEL，单次调用完成；绝不使用 FLUSHDB。
REDIS_SCRIPT = """local cursor = '0'
local removed = 0
repeat
  local reply = redis.call('SCAN', cursor, 'MATCH', ARGV[1], 'COUNT', 500)
  cursor = reply[1]
  local keys = reply[2]
  if #keys > 0 then
    removed = removed + redis.call('DEL', unpack(keys))
  end
until cursor == '0'
return removed"""


class PurgeError(RuntimeError):
    pass


def validate_source(source: str) -> str:
    if not SOURCE_PATTERN.fullmatch(source):
        raise PurgeError(f"源名只允许小写字母/数字/下划线：{source!r}")
    return source


def source_match(expression: str, source: str) -> str:
    """精确匹配 + 族名匹配（`finnhub` 命中 `finnhub` 与 `finnhub_rest`）。"""
    family = _FAMILY.format(source=source)
    return f"({expression} = '{source}' OR {expression} REGEXP '{family}')"


def count_sql(target: DbTarget, source: str) -> str:
    return (
        f"SELECT COUNT(*) FROM {target.table} "
        f"WHERE {source_match(target.expression, source)}"
    )


def delete_sql(target: DbTarget, source: str) -> str:
    return (
        f"DELETE FROM {target.table} "
        f"WHERE {source_match(target.expression, source)}"
    )


def total_sql(target: DbTarget) -> str:
    return f"SELECT COUNT(*) FROM {target.table}"


class DockerRunner:
    """按 compose 标签定位容器后执行，不依赖容器名（重建后名字会变）。"""

    def __init__(self, executable: str = "docker", timeout: float = 60):
        self.executable = executable
        self.timeout = timeout
        self._mysql: str | None = None
        self._redis: str | None = None

    def _run(self, args: Sequence[str], *, stdin: str | None = None) -> str:
        try:
            completed = subprocess.run(
                [self.executable, *args],
                input=stdin,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise PurgeError(f"Docker 命令失败：{error}") from None
        if completed.returncode != 0:
            detail = (completed.stderr or "").strip().splitlines()
            raise PurgeError(detail[0] if detail else "Docker 命令返回非零")
        return completed.stdout

    def _container(self, service: str) -> str:
        ids = self._run(
            [
                "ps",
                "--filter",
                "label=com.docker.compose.project=tick-radar",
                "--filter",
                f"label=com.docker.compose.service={service}",
                "--format",
                "{{.ID}}",
            ]
        ).split()
        if len(ids) != 1 or not re.fullmatch(r"[a-f0-9]{12,64}", ids[0]):
            raise PurgeError(f"必须恰有一个运行中的 tick-radar {service} 容器")
        return ids[0]

    def sql(self, statement: str) -> list[list[str]]:
        if self._mysql is None:
            self._mysql = self._container("mysql")
        # SQL 走 stdin，避免语句里的引号被 shell 二次解释。
        script = 'MYSQL_PWD=$MYSQL_PASSWORD exec mysql -u$MYSQL_USER -D "$MYSQL_DATABASE" -N -B'
        output = self._run(["exec", "-i", self._mysql, "sh", "-c", script], stdin=statement)
        return [line.split("\t") for line in output.splitlines() if line]

    def redis_eval(self, script: str, pattern: str) -> int:
        if self._redis is None:
            self._redis = self._container("redis")
        command = ["exec", self._redis, "redis-cli", "--raw", "EVAL", script, "0", pattern]
        output = self._run(command)
        try:
            return int(output.strip() or 0)
        except ValueError:
            raise PurgeError(f"redis-cli 返回非整数：{output.strip()[:80]!r}") from None


def _count(runner, statement: str) -> int:
    rows = runner.sql(statement)
    if not rows or not rows[0]:
        raise PurgeError("计数查询没有返回结果")
    try:
        return int(rows[0][0])
    except (TypeError, ValueError):
        raise PurgeError(f"计数结果不是整数：{rows[0][0]!r}") from None


def inventory(runner) -> dict:
    """完整盘点：允许清单 + 只报数清单 + Redis 前缀。这是给人核对的凭据。"""
    return {
        "purgeable": [
            {"table": t.table, "label": t.label, "rows": _count(runner, total_sql(t))}
            for t in DB_TARGETS
        ],
        "advisory": [
            {"table": t.table, "label": t.label, "rows": _count(runner, total_sql(t))}
            for t in ADVISORY_TARGETS
        ],
        "redis_patterns": list(REDIS_PATTERNS),
        "never_touched": [
            "t_account",
            "t_portfolio_position",
            "t_portfolio_transaction",
            "t_portfolio_transfer",
            "t_cash_transaction",
            "t_watchlist",
            "t_watchlist_group",
            "t_alert_rule",
            "t_alert_rule_state",
        ],
    }


def plan(runner, source: str, *, purge_derived: bool = False) -> dict:
    """统计阶段：只读，不改变任何状态。"""
    source = validate_source(source)
    db = [
        {
            "table": target.table,
            "label": target.label,
            "rows": _count(runner, count_sql(target, source)),
            "sql": delete_sql(target, source),
        }
        for target in DB_TARGETS
    ]
    derived = []
    if purge_derived:
        derived = [
            {"table": target.table, "rows": _count(runner, total_sql(target))}
            for target in ADVISORY_TARGETS
            if target.leaf
        ]
    return {
        "source": source,
        "db": db,
        "derived": derived,
        "redis_patterns": list(REDIS_PATTERNS),
        "applied": False,
    }


def apply(runner, source: str, *, purge_derived: bool = False) -> dict:
    """执行阶段：先删库再清缓存，最后复核为 0。"""
    result = plan(runner, source, purge_derived=purge_derived)
    for item in result["db"]:
        if item["rows"]:
            runner.sql(item["sql"])
    for item in result["derived"]:
        runner.sql(f"DELETE FROM {item['table']}")
    result["redis_removed"] = {
        pattern: runner.redis_eval(REDIS_SCRIPT, pattern) for pattern in REDIS_PATTERNS
    }
    # 复核：删完必须为 0。不为 0 说明条件写错或有并发写入，不能报「已完成」。
    result["remaining"] = {
        target.table: _count(runner, count_sql(target, source)) for target in DB_TARGETS
    }
    result["applied"] = True
    return result


def _print_human(result: dict) -> None:
    if "purgeable" in result:
        print("按源可清除：")
        for item in result["purgeable"]:
            print(f"  {item['table']:<32} {item['rows']:>8} 行  {item['label']}")
        print("\n只报数、不删除（认不出来源或属用户账本）：")
        for item in result["advisory"]:
            print(f"  {item['table']:<32} {item['rows']:>8} 行  {item['label']}")
        print("\nRedis 前缀：" + "、".join(result["redis_patterns"]))
        print("永不触碰：" + "、".join(result["never_touched"]))
        return
    mode = "已执行" if result["applied"] else "试运行（未改动）"
    print(f"源 = {result['source']}，{mode}")
    for item in result["db"]:
        print(f"  {item['table']:<32} {item['rows']:>8} 行  {item['label']}")
    for item in result["derived"]:
        print(f"  {item['table']:<32} {item['rows']:>8} 行  （派生数据，整体删除）")
    if result["applied"]:
        print("Redis：" + "、".join(f"{k} → {v} 个键" for k, v in result["redis_removed"].items()))
        print("复核剩余：" + "、".join(f"{k}={v}" for k, v in result["remaining"].items()))
    else:
        print("Redis 前缀：" + "、".join(result["redis_patterns"]) + "（试运行不统计）")
        print("加 --apply 才会真正删除。")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", help="要清除的源名，如 finnhub、tencent_public")
    parser.add_argument("--inventory", action="store_true", help="只盘点全部存储，不删任何东西")
    parser.add_argument("--apply", action="store_true", help="真正执行删除（默认只试运行）")
    parser.add_argument(
        "--purge-derived",
        action="store_true",
        help="连同不带来源标识的派生表一起整体删除（会删掉用户自己的历史记录）",
    )
    parser.add_argument("--json", action="store_true", help="以 JSON 输出，便于留档")
    args = parser.parse_args(argv)

    runner = DockerRunner()
    try:
        if args.inventory:
            result = inventory(runner)
        elif args.source:
            result = (
                apply(runner, args.source, purge_derived=args.purge_derived)
                if args.apply
                else plan(runner, args.source, purge_derived=args.purge_derived)
            )
        else:
            parser.error("需要 --source 或 --inventory")
            return 2
    except PurgeError as error:
        print(f"失败：{error}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_human(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
