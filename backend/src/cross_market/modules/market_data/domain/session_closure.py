"""按交易所常规交易时段收敛分钟 Bar（纯函数，无 IO、无日历依赖）。

上游分钟线的时间标签是**区间结束时刻**——实证依据：沪深 11:30/15:00、港股 12:00/16:00
都精确落在会话边界，而 15 分钟周期下不存在 0 长度 Bar。

因此这里用「结束点是否落在某个交易时段内」判定，而不是「Bar 区间与时段求交集」：
后者需要知道标签是起始还是结束，而上游从未给出该契约，猜错会整体误杀一根。
"""

from collections.abc import Callable, Sequence
from datetime import datetime

Segment = tuple[datetime, datetime]


def in_session(moment: datetime, segments: Sequence[Segment]) -> bool:
    """结束时刻是否落在任一时段内；段起点不包含、段终点包含。

    不包括起点是必要的：美股 09:30 若出现标签，说明该 Bar 覆盖 09:15–09:30（盘前），
    应被剔除；而 09:45（09:30–09:45）才属于常规时段。
    """
    return any(start < moment <= end for start, end in segments)


def select_session_bars(
    bars: Sequence,
    segments_of: Callable[[object], tuple[Segment, ...] | None],
) -> tuple[list, int]:
    """按交易时段筛选 Bar，返回 ``(保留列表, 剔除数量)``。

    ``segments_of(bar)`` 的返回值约定：
    - ``None``：日历不可用或超出覆盖范围 → **保留**（不因日历故障丢行情）；
    - ``()``：明确为非交易日 → 剔除；
    - 非空元组：按时段判定。
    """
    kept: list = []
    dropped = 0
    for bar in bars:
        segments = segments_of(bar)
        if segments is None:
            kept.append(bar)
        elif segments and in_session(bar.timestamp, segments):
            kept.append(bar)
        else:
            dropped += 1
    return kept, dropped
