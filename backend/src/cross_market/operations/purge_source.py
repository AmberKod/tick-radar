"""按源清除行情数据（合规能力，不是日常运维）。

Finnhub 条款要求「All data must be deleted should your subscription to that data ends」。
这个要求不能靠「到时候再写个 DELETE」来满足，因为真正危险的不是删不掉，是**删错**：
本项目 25 张表里绝大多数是用户账本（账户、持仓、流水、划转、拆并股），一旦按「含价格
就算行情」的思路去清，会把用户的资产记录一起清掉。

所以这里把「删什么」写成**允许清单**，而不是一段 SQL：

- 只操作清单内的表，清单外的表结构性不可能被碰到；
- 每条清单项都写明「用哪个表达式识别来源」，识别不出来的表不进清单，只报数不删；
- 默认只统计（dry-run），`--apply` 才真的执行；
- Redis 只清 `market:quote:*` 行情快照键，SCAN + DEL；保留 `market:refresh:*` 租约与
  `market:upstream:*` 预算计数，避免并发采集绕过互斥或供应商限流被重置；绝不 FLUSHDB。
- 删除后逐表复核；只要仍有一条匹配记录就抛错、以非零状态退出，不返回成功。

已知边界（写在这里而不是留给使用者猜）：
- Redis 行情键名不带来源（`market:quote:<symbol>`），所以按源清除时只能整体清理行情快照前缀。
  租约与调用预算不是行情数据，不清；缓存 TTL 3600 秒，后台可能马上重新采集填回。
- `t_asset_observation_snapshot` / `t_tail_session` 无来源标识，默认只报数；
  显式 `--purge-derived` 才会整体删除这两张表，不能把该选项视为完整合规清除。
- 预警投递箱、站内通知、规则状态等仍可能持有价格派生值，本工具尚未清理它们；
  投递箱被投递记录和站内通知通过外键引用，不能整表盲删。
- 本工具不停止 API、worker 或独立采样器。订阅终止时应先停止目标源采集，
  否则刚删掉的行情可能立刻被重新写入；磁盘采样证据及备份也需单独评估。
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

# 行情快照键没有来源字段，按源清除时只能清整个行情快照前缀。
# 不清 market:refresh:*（短租约，清它会让并发采集绕过互斥）或 market:upstream:*
# （调用预算/限流计数，不是行情数据，清它会破坏同分钟预算）。
REDIS_PATTERNS = ("market:quote:*",)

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
    # 通知副本通过 event_id/outbox_id 回溯事件来源，不要求额外的来源列。
    scope: str = ""


# 允许清单。加表必须同时说清「怎么认出来源」，认不出的表不许进这里。
DB_TARGETS: tuple[DbTarget, ...] = (
    DbTarget("t_alert_delivery", "目标源事件的全部渠道投递记录", "", scope="delivery"),
    DbTarget("t_notification_inbox", "目标源事件的站内通知副本", "", scope="inbox"),
    DbTarget("t_alert_outbox", "目标源事件的全部渠道投递箱", "", scope="outbox"),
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
    source = validate_source(source)
    family = _FAMILY.format(source=source)
    return f"({expression} = '{source}' OR {expression} REGEXP '{family}')"


def target_where(target: DbTarget, source: str) -> str:
    if not target.scope:
        return source_match(target.expression, source)
    event_source = source_match("JSON_UNQUOTE(JSON_EXTRACT(quote, '$.source'))", source)
    events = f"SELECT id FROM t_alert_log WHERE {event_source}"
    outboxes = f"SELECT id FROM t_alert_outbox WHERE event_id IN ({events})"
    if target.scope == "delivery":
        return f"outbox_id IN ({outboxes})"
    if target.scope == "inbox":
        return f"(event_id IN ({events}) OR outbox_id IN ({outboxes}))"
    if target.scope == "outbox":
        return f"event_id IN ({events})"
    raise PurgeError("未知的通知关联范围")


def count_sql(target: DbTarget, source: str) -> str:
    return f"SELECT COUNT(*) FROM {target.table} WHERE {target_where(target, source)}"


def delete_sql(target: DbTarget, source: str) -> str:
    return f"DELETE FROM {target.table} WHERE {target_where(target, source)}"


def transaction_sql(steps: list[tuple[str, str]]) -> str:
    """单连接单事务：每步删除后先断言计数为零，再删除其父级。

    MySQL 8.4 的 CHECK 约束充当失败断言；mysql 不带 --force，SQL 错误会退出，
    断开连接回滚未提交事务。临时表只存在于本次会话，不改业务表结构。
    必须先停止采集与投递；本工具不承担与运行中 worker 并发写入的协调。
    """
    statements = [
        "CREATE TEMPORARY TABLE purge_assert_zero "
        "(remaining BIGINT NOT NULL CHECK (remaining = 0))",
        "START TRANSACTION",
    ]
    for deletion, verification in steps:
        statements.extend([deletion, f"INSERT INTO purge_assert_zero {verification}"])
    statements.extend(["COMMIT", "DROP TABLE purge_assert_zero"])
    return ";\n".join(statements) + ";"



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

    def transaction(self, steps: list[tuple[str, str]]) -> None:
        # 一次 docker exec 只建立一条 mysql 连接；不能逐条 self.sql()，否则事务形同虚设。
        self.sql(transaction_sql(steps))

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
        "unlinked_notifications": {
            "t_alert_outbox": _count(
                runner,
                "SELECT COUNT(*) FROM t_alert_outbox WHERE NOT EXISTS "
                "(SELECT 1 FROM t_alert_log WHERE t_alert_log.id = t_alert_outbox.event_id)",
            ),
            "t_notification_inbox": _count(
                runner,
                "SELECT COUNT(*) FROM t_notification_inbox WHERE NOT EXISTS "
                "(SELECT 1 FROM t_alert_log "
                "WHERE t_alert_log.id = t_notification_inbox.event_id) AND NOT EXISTS "
                "(SELECT 1 FROM t_alert_outbox JOIN t_alert_log "
                "ON t_alert_log.id = t_alert_outbox.event_id "
                "WHERE t_alert_outbox.id = t_notification_inbox.outbox_id)",
            ),
        },
        "applied": False,
    }


def apply(runner, source: str, *, purge_derived: bool = False) -> dict:
    """执行阶段：先删库再清缓存，最后复核为 0。"""
    result = plan(runner, source, purge_derived=purge_derived)
    unlinked = {table: count for table, count in result["unlinked_notifications"].items() if count}
    if unlinked:
        raise PurgeError(f"发现无法按源归属的孤立通知记录，拒绝清理：{unlinked}")
    # 按外键顺序清理通知子表，再清源事件。即使预览是 0 行也执行带 WHERE 的删除，
    # 避免把旧的预览计数当作执行阶段的事实。每步在事务内复核，再删其父级。
    steps = [(delete_sql(target, source), count_sql(target, source)) for target in DB_TARGETS]
    steps.extend(
        (f"DELETE FROM {item['table']}", f"SELECT COUNT(*) FROM {item['table']}")
        for item in result["derived"]
    )
    runner.transaction(steps)
    try:
        result["redis_removed"] = {
            pattern: runner.redis_eval(REDIS_SCRIPT, pattern) for pattern in REDIS_PATTERNS
        }
    except PurgeError:
        message = "数据库事务已提交，但 Redis 清理失败；整体清理未完成，可停采后重试"
        raise PurgeError(message) from None
    # 复核：删完必须为 0。不为 0 说明条件写错或有并发写入，不能报「已完成」。
    result["remaining"] = {
        target.table: _count(runner, count_sql(target, source)) for target in DB_TARGETS
    }
    for item in result["derived"]:
        result["remaining"][item["table"]] = _count(
            runner, f"SELECT COUNT(*) FROM {item['table']}"
        )
    failed = {table: count for table, count in result["remaining"].items() if count}
    if failed:
        raise PurgeError(f"清除后仍有匹配记录：{failed}")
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
    for table, count in result["unlinked_notifications"].items():
        print(f"  {table + ' 未关联':<32} {count:>8} 行  有孤立通知时拒绝执行")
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
        "--confirm-writers-stopped",
        action="store_true",
        help="操作人确认相关 API、采集器、投递 worker 已停止写入；不代表工具自动验证停写",
    )
    parser.add_argument(
        "--purge-derived",
        action="store_true",
        help="连同不带来源标识的派生表一起整体删除（会删掉用户自己的历史记录）",
    )
    parser.add_argument("--json", action="store_true", help="以 JSON 输出，便于留档")
    args = parser.parse_args(argv)
    if args.inventory and (args.apply or args.source or args.purge_derived):
        parser.error("--inventory 不能与 --source、--apply 或 --purge-derived 混用")
    if args.apply and not args.confirm_writers_stopped:
        parser.error("执行删除前必须先停写，并显式传入 --confirm-writers-stopped")
    if args.purge_derived and not args.source:
        parser.error("--purge-derived 必须指定 --source；这是全表删除，不是按源过滤")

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
