"""轻量级行情源熔断器（进程内无状态依赖，借鉴 daily_stock_analysis / PanWatch）。

设计目标：
- 当某上游源连续失败（超时、429、5xx、连接中断）达到阈值时自动打开熔断，
  在冷却期内直接跳过该源并快速降级到备用源，避免反复卡死在 6~8 秒超时上。
- 冷却期过后进入半开探测（允许放行一次试探请求）：成功则彻底复位，失败则重新进入冷却。
- 各数据源实例独立维护状态，互不干扰。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic

# 默认连续 3 次技术失败即触发 60 秒熔断冷却。
DEFAULT_FAILURE_THRESHOLD = 3
DEFAULT_COOLDOWN_SECONDS = 60.0


@dataclass(slots=True)
class SourceCircuitState:
    consecutive_failures: int = 0
    opened_until: float = 0.0
    half_open_in_flight: bool = False
    last_error_code: str | None = None
    successes: int = 0
    failures: int = 0
    # 单调时钟下的最近成功时刻；0 表示本进程内从未成功过（用于区分「未探测」与「已确认可用」）。
    last_success_at: float = 0.0


class SourceCircuitBreaker:
    """按数据源名称隔离的轻量熔断器。"""

    def __init__(
        self,
        *,
        failure_threshold: int = DEFAULT_FAILURE_THRESHOLD,
        cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
        clock: Callable[[], float] = monotonic,
    ):
        if failure_threshold < 1:
            raise ValueError("failure_threshold 必须 >= 1")
        if cooldown_seconds <= 0:
            raise ValueError("cooldown_seconds 必须 > 0")
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock
        self._states: dict[str, SourceCircuitState] = {}

    def _state(self, source_name: str) -> SourceCircuitState:
        state = self._states.get(source_name)
        if state is None:
            state = SourceCircuitState()
            self._states[source_name] = state
        return state

    def allow(self, source_name: str) -> bool:
        """检查是否允许向该数据源发起请求。"""
        state = self._state(source_name)
        if state.opened_until <= 0:
            return True
        now = self._clock()
        if now < state.opened_until:
            return False
        if state.half_open_in_flight:
            return False
        state.half_open_in_flight = True
        return True

    def record_success(self, source_name: str) -> None:
        state = self._state(source_name)
        state.consecutive_failures = 0
        state.opened_until = 0.0
        state.half_open_in_flight = False
        state.last_error_code = None
        state.successes += 1
        state.last_success_at = self._clock()

    def release_half_open(self, source_name: str) -> None:
        """半开试探因预算不足、取消或未完成请求而未记录成败时归还试探名额，防止永久死锁。"""
        state = self._states.get(source_name)
        if state is not None:
            state.half_open_in_flight = False

    def record_failure(self, source_name: str, error_code: str) -> bool:
        """记录一次源级失败；若本次触发或延续熔断返回 True。"""
        state = self._state(source_name)
        state.last_error_code = error_code
        state.failures += 1
        was_half_open = state.half_open_in_flight
        state.half_open_in_flight = False
        state.consecutive_failures += 1
        if was_half_open or state.consecutive_failures >= self.failure_threshold:
            state.opened_until = self._clock() + self.cooldown_seconds
            return True
        return False

    def snapshot(self) -> dict[str, dict[str, object]]:
        """返回只读诊断快照，不含敏感信息。"""
        now = self._clock()
        result: dict[str, dict[str, object]] = {}
        for name, state in self._states.items():
            remaining = max(0.0, state.opened_until - now) if state.opened_until > 0 else 0.0
            status = (
                "open"
                if remaining > 0
                else ("half_open" if state.half_open_in_flight else "closed")
            )
            result[name] = {
                "status": status,
                "consecutive_failures": state.consecutive_failures,
                "cooldown_remaining_seconds": round(remaining, 1),
                "last_error_code": state.last_error_code,
                "successes": state.successes,
                "failures": state.failures,
                "last_success_seconds_ago": (
                    round(now - state.last_success_at, 1) if state.last_success_at > 0 else None
                ),
            }
        return result
