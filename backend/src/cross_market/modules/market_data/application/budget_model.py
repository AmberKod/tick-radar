"""上游调用量测算：把「标的数 N」换算成每分钟/每日请求量，并给出预算门限判定。

**两条计费口径必须分开算，混在一起会得出错误结论：**

1. 腾讯 / 新浪是**批量**接口——一轮采集把所有代码拼进一个请求（单请求上限 50 个代码），
   所以请求数与标的数无关，只与轮次和降级次数有关；主源与备用源共用同一个
   `BATCH_BUDGET_PER_MINUTE` 预算桶。N 在这个口径里只影响响应体大小与解析耗时。
2. Finnhub REST 是**按标的计费**——一次调用 `cost = 本轮美股标的数`，预算是独立的
   `finnhub_budget_per_minute`。于是美股的 N 直接决定每分钟消耗：`60/间隔 × N`。

**额度是每分钟固定窗口**（Redis 按日历分钟分桶），不是令牌桶，因此同一分钟内多出来的
轮次无法向相邻分钟借额度——这就是「最坏情况」必须按每轮都降级来算的原因。

测算只描述调用量与预算的关系，**不含授权、实时性或限流达标结论**。
"""

from dataclasses import dataclass
from math import floor

from cross_market.modules.market_data.infrastructure.cache import BATCH_BUDGET_PER_MINUTE

# 与 Settings.quote_max_symbols 上限一致：单请求最多拼 50 个代码。
MAX_SYMBOLS_PER_REQUEST = 50
DEFAULT_SESSION_MINUTES = 240


@dataclass(frozen=True)
class LoadEstimate:
    """一次测算的结论；所有数值都是「每分钟/每日请求数」，不是金额或授权。"""

    symbols: int
    us_symbols: int
    interval_seconds: int
    session_minutes: int
    rounds_per_minute: float
    # 批量口径（腾讯/新浪）：正常只打主源，降级时主备各打一次。
    batch_requests_normal: float
    batch_requests_worst: float
    batch_budget_per_minute: int
    batch_headroom_worst: float
    batch_ok: bool
    batch_daily_requests: int
    # Finnhub 口径：按标的计费。
    finnhub_units_per_minute: float
    finnhub_budget_per_minute: int
    finnhub_headroom: float
    finnhub_ok: bool
    finnhub_max_us_symbols: int
    finnhub_daily_units: int
    notes: tuple[str, ...]


def estimate_load(
    symbols: int,
    interval_seconds: int,
    *,
    us_symbols: int = 0,
    session_minutes: int = DEFAULT_SESSION_MINUTES,
    batch_budget_per_minute: int = BATCH_BUDGET_PER_MINUTE,
    finnhub_budget_per_minute: int = 50,
) -> LoadEstimate:
    """按标的数与刷新间隔测算每分钟/每日上游调用量。

    `us_symbols` 是其中走 Finnhub 的美股标的数（0 表示未配置 Finnhub），
    `session_minutes` 是单个市场一个交易日的有效采集时长（A 股 240、港股 330、美股 390）。
    """
    if not 1 <= symbols <= MAX_SYMBOLS_PER_REQUEST:
        raise ValueError("标的数必须在 1 至 50 之间")
    if not 10 <= interval_seconds <= 300:
        raise ValueError("刷新间隔必须在 10 至 300 秒之间")
    if not 0 <= us_symbols <= symbols:
        raise ValueError("美股标的数必须在 0 至总标的数之间")
    if not 1 <= session_minutes <= 1440:
        raise ValueError("单日有效采集时长必须在 1 至 1440 分钟之间")
    if batch_budget_per_minute < 1 or finnhub_budget_per_minute < 1:
        raise ValueError("预算必须为正整数")

    rounds = 60 / interval_seconds
    rounds_per_session = session_minutes * 60 / interval_seconds

    batch_normal = rounds
    # 最坏情况：每一轮主源都失败，主备各发一次请求。
    batch_worst = rounds * 2
    batch_headroom = batch_budget_per_minute / batch_worst

    finnhub_units = rounds * us_symbols
    finnhub_headroom = (
        finnhub_budget_per_minute / finnhub_units if finnhub_units else float("inf")
    )
    # 该间隔下美股标的数上限：每分钟消耗 60/间隔 × N 不得超过预算。
    finnhub_max_us = floor(finnhub_budget_per_minute * interval_seconds / 60)

    notes: list[str] = [
        f"批量源每轮一个请求（单请求最多 {MAX_SYMBOLS_PER_REQUEST} 个代码），"
        f"请求数只与轮次和降级次数有关，与标的数无关："
        f"正常 {batch_normal:.0f} 次/分钟、最坏 {batch_worst:.0f} 次/分钟。",
        f"批量预算 {batch_budget_per_minute} 次/分钟按最坏情况算余量 {batch_headroom:.1f} 倍；"
        "该余量还要吸收 SSE 重连、详情页手动刷新与多进程实例的额外请求。",
    ]
    if us_symbols:
        notes.append(
            f"Finnhub 按标的计费：{us_symbols} 个美股标的 × {rounds:.0f} 轮/分钟 = "
            f"{finnhub_units:.0f} 次/分钟，预算 {finnhub_budget_per_minute} 次/分钟。"
        )
        if finnhub_units > finnhub_budget_per_minute:
            notes.append(
                f"超出 Finnhub 预算，超出部分每轮直接 UPSTREAM_BUDGET_EXCEEDED 并降级到腾讯。"
                f"该间隔下美股标的数上限为 {finnhub_max_us} 个；"
                f"若必须覆盖 {us_symbols} 个，刷新间隔需放宽到至少 "
                f"{_ceil(60 * us_symbols / finnhub_budget_per_minute)} 秒。"
            )
    else:
        notes.append("未配置 Finnhub，美股按批量口径走腾讯→新浪降级链。")

    return LoadEstimate(
        symbols=symbols,
        us_symbols=us_symbols,
        interval_seconds=interval_seconds,
        session_minutes=session_minutes,
        rounds_per_minute=rounds,
        batch_requests_normal=batch_normal,
        batch_requests_worst=batch_worst,
        batch_budget_per_minute=batch_budget_per_minute,
        batch_headroom_worst=batch_headroom,
        batch_ok=batch_worst <= batch_budget_per_minute,
        batch_daily_requests=round(rounds_per_session * 2),
        finnhub_units_per_minute=finnhub_units,
        finnhub_budget_per_minute=finnhub_budget_per_minute,
        finnhub_headroom=finnhub_headroom,
        finnhub_ok=finnhub_units <= finnhub_budget_per_minute,
        finnhub_max_us_symbols=finnhub_max_us,
        finnhub_daily_units=round(rounds_per_session * us_symbols),
        notes=tuple(notes),
    )


def _ceil(value: float) -> int:
    """向上取整；间隔是整数秒，且必须留够预算，不能用 floor。"""
    whole = int(value)
    return whole if whole == value else whole + 1
