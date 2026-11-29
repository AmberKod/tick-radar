"""智能观察预警纯领域求值引擎（跨夜静默窗、技术指标信号、AND/OR 复合条件）。

严格不依赖数据库、HTTP、FastAPI 或其它业务模块，可直接在单测与 Worker/Preview 复用。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

BEIJING_TZ = ZoneInfo("Asia/Shanghai")
HHMM_PATTERN = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")

INDICATOR_SIGNALS = frozenset(
    {
        "MACD_GOLDEN_CROSS",
        "MACD_DEATH_CROSS",
        "KDJ_OVERSOLD",
        "KDJ_OVERBOUGHT",
        "RSI_OVERSOLD",
        "RSI_OVERBOUGHT",
        "MA_BREAK_UP",
        "MA_BREAK_DOWN",
        "BOLL_BREAK_UPPER",
        "BOLL_BREAK_LOWER",
    }
)

COMPOSITE_CONDITIONS = frozenset(
    {
        "PRICE_ABOVE",
        "PRICE_BELOW",
        "DAY_CHANGE_ABOVE",
        "DAY_CHANGE_BELOW",
        *INDICATOR_SIGNALS,
    }
)


def _hhmm_to_minutes(value: str) -> int:
    if not HHMM_PATTERN.fullmatch(value):
        raise ValueError("静默时间须为 HH:MM（00:00–23:59）")
    hour, minute = value.split(":")
    return int(hour) * 60 + int(minute)


def in_quiet_window(
    now: datetime, quiet_start: str | None, quiet_end: str | None
) -> bool:
    """判断当前北京时间是否落在静默窗内；支持跨夜窗口（如 23:00 → 08:30）。"""
    if not quiet_start or not quiet_end:
        return False
    start_min = _hhmm_to_minutes(quiet_start)
    end_min = _hhmm_to_minutes(quiet_end)
    if start_min == end_min:
        return False
    local = now.astimezone(BEIJING_TZ)
    current_min = local.hour * 60 + local.minute
    if start_min < end_min:
        return start_min <= current_min < end_min
    # 跨夜窗口：例如 23:00–08:30 → current >= 23:00 或 current < 08:30
    return current_min >= start_min or current_min < end_min


@dataclass(frozen=True, slots=True)
class IndicatorSnapshot:
    """从最近两根已完成 K 线提取的指标快照，供纯函数信号求值使用。"""

    bar_key: str
    prev_close: Decimal | None
    close: Decimal | None
    prev_ma: Decimal | None
    ma: Decimal | None
    prev_dif: Decimal | None
    dif: Decimal | None
    prev_dea: Decimal | None
    dea: Decimal | None
    kdj_k: Decimal | None
    kdj_d: Decimal | None
    kdj_j: Decimal | None
    rsi: Decimal | None
    boll_upper: Decimal | None
    boll_lower: Decimal | None


def _dec(raw: str | int | float | Decimal | None) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, Decimal):
        return raw if raw.is_finite() else None
    try:
        val = Decimal(str(raw))
        return val if val.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def eval_indicator_signal(
    signal: str,
    snap: IndicatorSnapshot | None,
    *,
    level: Decimal | None = None,
) -> tuple[bool | None, str, str]:
    """求值单条技术指标信号，返回 (是否满足|None表示输入不足, 展示读数, 原因)。"""
    if signal not in INDICATOR_SIGNALS:
        return None, "", f"不支持的指标信号：{signal}"
    if snap is None:
        return None, "", "缺少指标快照"

    if signal == "MACD_GOLDEN_CROSS":
        if None in (snap.prev_dif, snap.prev_dea, snap.dif, snap.dea):
            return None, "", "MACD 预热不足"
        hit = snap.prev_dif <= snap.prev_dea and snap.dif > snap.dea  # type: ignore[operator]
        reading = f"DIF={format(snap.dif, 'f')} DEA={format(snap.dea, 'f')}"  # type: ignore[arg-type]
        return hit, reading, "MACD 金叉成立" if hit else "MACD 未金叉"

    if signal == "MACD_DEATH_CROSS":
        if None in (snap.prev_dif, snap.prev_dea, snap.dif, snap.dea):
            return None, "", "MACD 预热不足"
        hit = snap.prev_dif >= snap.prev_dea and snap.dif < snap.dea  # type: ignore[operator]
        reading = f"DIF={format(snap.dif, 'f')} DEA={format(snap.dea, 'f')}"  # type: ignore[arg-type]
        return hit, reading, "MACD 死叉成立" if hit else "MACD 未死叉"

    if signal == "KDJ_OVERSOLD":
        if snap.kdj_j is None:
            return None, "", "KDJ 预热不足"
        bound = level if level is not None else Decimal("20")
        hit = snap.kdj_j <= bound
        reading = f"J={format(snap.kdj_j, 'f')}"
        return hit, reading, f"KDJ J≤{bound}" if hit else f"KDJ J>{bound}"

    if signal == "KDJ_OVERBOUGHT":
        if snap.kdj_j is None:
            return None, "", "KDJ 预热不足"
        bound = level if level is not None else Decimal("80")
        hit = snap.kdj_j >= bound
        reading = f"J={format(snap.kdj_j, 'f')}"
        return hit, reading, f"KDJ J≥{bound}" if hit else f"KDJ J<{bound}"

    if signal == "RSI_OVERSOLD":
        if snap.rsi is None:
            return None, "", "RSI 预热不足"
        bound = level if level is not None else Decimal("30")
        hit = snap.rsi <= bound
        reading = f"RSI={format(snap.rsi, 'f')}"
        return hit, reading, f"RSI≤{bound}" if hit else f"RSI>{bound}"

    if signal == "RSI_OVERBOUGHT":
        if snap.rsi is None:
            return None, "", "RSI 预热不足"
        bound = level if level is not None else Decimal("70")
        hit = snap.rsi >= bound
        reading = f"RSI={format(snap.rsi, 'f')}"
        return hit, reading, f"RSI≥{bound}" if hit else f"RSI<{bound}"

    if signal == "MA_BREAK_UP":
        if None in (snap.prev_close, snap.prev_ma, snap.close, snap.ma):
            return None, "", "MA 预热不足"
        hit = snap.prev_close <= snap.prev_ma and snap.close > snap.ma  # type: ignore[operator]
        reading = f"C={format(snap.close, 'f')} MA={format(snap.ma, 'f')}"  # type: ignore[arg-type]
        return hit, reading, "收盘站上均线" if hit else "未上穿均线"

    if signal == "MA_BREAK_DOWN":
        if None in (snap.prev_close, snap.prev_ma, snap.close, snap.ma):
            return None, "", "MA 预热不足"
        hit = snap.prev_close >= snap.prev_ma and snap.close < snap.ma  # type: ignore[operator]
        reading = f"C={format(snap.close, 'f')} MA={format(snap.ma, 'f')}"  # type: ignore[arg-type]
        return hit, reading, "收盘跌破均线" if hit else "未跌破均线"

    if signal == "BOLL_BREAK_UPPER":
        if None in (snap.close, snap.boll_upper):
            return None, "", "BOLL 预热不足"
        hit = snap.close >= snap.boll_upper  # type: ignore[operator]
        reading = f"C={format(snap.close, 'f')} UP={format(snap.boll_upper, 'f')}"  # type: ignore[arg-type]
        return hit, reading, "触及/突破布林上轨" if hit else "位于布林上轨下方"

    # BOLL_BREAK_LOWER
    if None in (snap.close, snap.boll_lower):
        return None, "", "BOLL 预热不足"
    hit = snap.close <= snap.boll_lower  # type: ignore[operator]
    reading = f"C={format(snap.close, 'f')} LOW={format(snap.boll_lower, 'f')}"  # type: ignore[arg-type]
    return hit, reading, "触及/跌破布林下轨" if hit else "位于布林下轨上方"


def eval_composite(
    operator: str,
    conditions: list[dict],
    *,
    price: Decimal | None,
    day_change_pct: Decimal | None,
    indicator_snap: IndicatorSnapshot | None,
) -> tuple[bool | None, str, str]:
    """求值 AND/OR 复合条件，返回 (满足|None表示输入不足, 摘要读数, 详情原因)。"""
    if operator not in {"AND", "OR"} or not conditions:
        return None, "", "复合条件配置无效"

    results: list[bool | None] = []
    readings: list[str] = []
    reasons: list[str] = []

    for cond in conditions:
        kind = str(cond.get("kind") or "")
        level = _dec(cond.get("value"))
        if kind == "PRICE_ABOVE":
            if price is None or level is None:
                results.append(None)
                reasons.append("缺少现价")
            else:
                ok = price >= level
                results.append(ok)
                readings.append(f"P={format(price, 'f')}")
                reasons.append(f"价≥{level}" if ok else f"价<{level}")
        elif kind == "PRICE_BELOW":
            if price is None or level is None:
                results.append(None)
                reasons.append("缺少现价")
            else:
                ok = price <= level
                results.append(ok)
                readings.append(f"P={format(price, 'f')}")
                reasons.append(f"价≤{level}" if ok else f"价>{level}")
        elif kind == "DAY_CHANGE_ABOVE":
            if day_change_pct is None or level is None:
                results.append(None)
                reasons.append("缺少日涨跌幅")
            else:
                ok = day_change_pct >= level
                results.append(ok)
                readings.append(f"CHG={format(day_change_pct, 'f')}%")
                reasons.append(f"涨跌幅≥{level}%" if ok else f"涨跌幅<{level}%")
        elif kind == "DAY_CHANGE_BELOW":
            if day_change_pct is None or level is None:
                results.append(None)
                reasons.append("缺少日涨跌幅")
            else:
                ok = day_change_pct <= level
                results.append(ok)
                readings.append(f"CHG={format(day_change_pct, 'f')}%")
                reasons.append(f"涨跌幅≤{level}%" if ok else f"涨跌幅>{level}%")
        elif kind in INDICATOR_SIGNALS:
            ok, reading, reason = eval_indicator_signal(kind, indicator_snap, level=level)
            results.append(ok)
            if reading:
                readings.append(reading)
            reasons.append(reason)
        else:
            return None, "", f"未知子条件：{kind}"

    summary = "; ".join(readings[:4])[:120]
    detail = f"({operator}) " + " / ".join(reasons)
    if operator == "AND":
        if any(item is False for item in results):
            return False, summary, detail
        if any(item is None for item in results):
            return None, summary, detail
        return True, summary, detail
    # OR
    if any(item is True for item in results):
        return True, summary, detail
    if any(item is None for item in results):
        return None, summary, detail
    return False, summary, detail
