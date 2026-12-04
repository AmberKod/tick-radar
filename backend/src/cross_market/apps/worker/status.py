"""Worker 任务状态上报：Lua 脚本、payload 结构与接收时刻判定。

**为什么要单独一个模块**：原来 `WRITE_STATUS` 这个 Lua 脚本定义在
`quote_collector.py` 里，然后被 alert_tasks / exchange_quote_collector /
exchange_ws_collector / finnhub_ws_collector 四个任务 `import`——一个业务采集任务
被迫充当公共库，谁改采集逻辑都得小心别碰坏别人的状态上报。

同时四个任务各自抄了一份 payload 构造 + `redis.eval` 调用，唯一差异是
`task_name` 与 TTL。收敛到这里之后，新增一个采集任务只需要 `write_status(...)`。

Lua 脚本本身负责两件事，不能简化成普通 `SET`：

1. **所有权校验**：`KEYS[1]` 的锁持有者必须还是自己，否则返回 0，调用方据此停止；
2. **保留上次成功时间**：本次不是 `success` 时，把上一次的 `last_success_at`
   继承过来，否则「最后一次成功」会被一次失败覆盖成 null，健康面板就看不到
   到底多久没成功了。
"""

import json
from datetime import UTC, datetime
from math import isfinite
from time import monotonic

WRITE_STATUS = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
local payload = cjson.decode(ARGV[2])
if payload.state ~= 'success' then
    local previous = redis.call('GET', KEYS[2])
    if previous then
        local ok, decoded = pcall(cjson.decode, previous)
        if ok then payload.last_success_at = decoded.last_success_at or cjson.null end
    end
end
redis.call('SET', KEYS[2], cjson.encode(payload), 'EX', ARGV[3])
return 1
"""


def task_key(task_name: str) -> str:
    """任务状态在 Redis 里的键；任务名与键名保持一一对应，避免手写字符串漂移。"""
    return f"health:worker:task:{task_name}"


async def write_status(
    runtime,
    *,
    task_name: str,
    state: str,
    symbol_count: int,
    error_count: int,
    detail: str,
    started_monotonic: float,
    ttl_seconds: int,
) -> bool:
    """写一次任务状态，返回锁是否仍归自己。

    这里**不抛异常**：不同任务的失锁处理不一样（采集任务直接 `RuntimeError` 退出，
    预警任务抛 `OwnerLost` 让上层决定是否重试），把策略留给调用方。
    """
    checked_at = datetime.now(UTC).isoformat()
    payload = {
        "task_name": task_name,
        "state": state,
        "last_success_at": checked_at if state == "success" else None,
        "checked_at": checked_at,
        "error_count": error_count,
        "symbol_count": symbol_count,
        "duration_ms": round((monotonic() - started_monotonic) * 1000),
        "last_error": detail if state in {"error", "partial"} else None,
        "detail": detail,
    }
    written = await runtime.redis.eval(
        WRITE_STATUS,
        2,
        runtime.settings.worker_lock_key,
        task_key(task_name),
        runtime.owner,
        json.dumps(payload),
        ttl_seconds,
    )
    return bool(written)


def round_received(quote, started_at, finished_at) -> bool:
    """本轮请求是否真的收到了「这一轮」的新行情。

    只看 `quote.error is None` 是不够的：缓存命中、上游迟到、供应商回放旧数据
    都会让整轮看起来成功，但实际没有新行情。因此要求接收时刻带时区、
    不早于本轮开始、且不能比结束时刻超前 5 秒（容忍时钟抖动）。
    """
    received_at = getattr(quote, "received_at", None)
    if not isinstance(received_at, datetime) or received_at.utcoffset() is None:
        return False
    age = (finished_at - received_at).total_seconds()
    return isfinite(age) and received_at >= started_at and age >= -5
