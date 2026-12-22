"""K 线技术指标与形态分析（纯函数，无 IO）。

输入统一为时间正序的 OHLCV bars（date/open/high/low/close/volume，数值为 float），
输出确定性的结构化指标与中文摘要，供飞书交互机器人把「形态分析」建立在可复核的
计算结果上，避免小模型自行编造指标数值。所有结论仅描述历史统计，不构成投资建议。
"""

from __future__ import annotations

from typing import Any

MIN_BARS = 12


def _sma(values: list[float], period: int) -> list[float | None]:
    result: list[float | None] = [None] * len(values)
    running = 0.0
    for idx, value in enumerate(values):
        running += value
        if idx >= period:
            running -= values[idx - period]
        if idx >= period - 1:
            result[idx] = running / period
    return result


def _ema(values: list[float], period: int) -> list[float | None]:
    result: list[float | None] = [None] * len(values)
    if len(values) < period:
        return result
    current = sum(values[:period]) / period
    result[period - 1] = current
    alpha = 2 / (period + 1)
    for idx in range(period, len(values)):
        current = alpha * values[idx] + (1 - alpha) * current
        result[idx] = current
    return result


def _macd(closes: list[float]) -> dict[str, Any]:
    fast = _ema(closes, 12)
    slow = _ema(closes, 26)
    difs: list[float | None] = [
        f - s if f is not None and s is not None else None for f, s in zip(fast, slow, strict=True)
    ]
    valid = [(idx, value) for idx, value in enumerate(difs) if value is not None]
    deas = _ema([value for _, value in valid], 9) if valid else []
    dif_by_idx: dict[int, float] = {}
    dea_by_idx: dict[int, float] = {}
    for (idx, dif), dea in zip(valid, deas, strict=True):
        if dea is None:
            continue
        dif_by_idx[idx] = dif
        dea_by_idx[idx] = dea
    if not dif_by_idx:
        return {"dif": None, "dea": None, "hist": None, "state": None, "cross": None}
    last_idx = max(dif_by_idx)
    dif = dif_by_idx[last_idx]
    dea = dea_by_idx[last_idx]
    hist = 2 * (dif - dea)
    state = "DIF 位于 DEA 上方（多头）" if dif > dea else "DIF 位于 DEA 下方（空头）"
    if dif > dea and dif > 0 and dea > 0:
        state = "零轴上方多头"
    elif dif < dea and dif < 0 and dea < 0:
        state = "零轴下方空头"
    cross = None
    indices = sorted(dif_by_idx)
    for pos in range(len(indices) - 1, 0, -1):
        if last_idx - indices[pos] >= 3:
            break
        prev_idx, cur_idx = indices[pos - 1], indices[pos]
        if cur_idx - prev_idx > 2:
            continue
        prev_dif, cur_dif = dif_by_idx[prev_idx], dif_by_idx[cur_idx]
        prev_dea, cur_dea = dea_by_idx[prev_idx], dea_by_idx[cur_idx]
        if prev_dif <= prev_dea and cur_dif > cur_dea:
            cross = f"近{last_idx - cur_idx + 1}根内 DIF 上穿 DEA（金叉）"
            break
        if prev_dif >= prev_dea and cur_dif < cur_dea:
            cross = f"近{last_idx - cur_idx + 1}根内 DIF 下穿 DEA（死叉）"
            break
    return {"dif": dif, "dea": dea, "hist": hist, "state": state, "cross": cross}


def _rsi(closes: list[float], period: int = 14) -> float | None:
    if len(closes) <= period:
        return None
    gains: list[float] = []
    losses: list[float] = []
    for idx in range(1, len(closes)):
        change = closes[idx] - closes[idx - 1]
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for idx in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[idx]) / period
        avg_loss = (avg_loss * (period - 1) + losses[idx]) / period
    total = avg_gain + avg_loss
    if total == 0:
        return 50.0
    return 100 * avg_gain / total


def _kdj(bars: list[dict], lookback: int = 9, k_period: int = 3, d_period: int = 3) -> dict | None:
    if len(bars) < lookback:
        return None
    k = d = 50.0
    j = 50.0
    for idx in range(lookback - 1, len(bars)):
        window = bars[idx + 1 - lookback : idx + 1]
        high = max(bar["high"] for bar in window)
        low = min(bar["low"] for bar in window)
        close = bars[idx]["close"]
        rsv = 50.0 if high == low else (close - low) / (high - low) * 100
        k = ((k_period - 1) * k + rsv) / k_period
        d = ((d_period - 1) * d + k) / d_period
        j = 3 * k - 2 * d
    return {"k": k, "d": d, "j": j}


def _boll(closes: list[float], period: int = 20, multiplier: float = 2.0) -> dict | None:
    if len(closes) < period:
        return None
    window = closes[-period:]
    mid = sum(window) / period
    variance = sum((value - mid) ** 2 for value in window) / period
    band = multiplier * (variance**0.5)
    return {"mid": mid, "upper": mid + band, "lower": mid - band}


def _atr(bars: list[dict], period: int = 14) -> float | None:
    if len(bars) <= period:
        return None
    trs: list[float] = []
    for idx, bar in enumerate(bars):
        tr = bar["high"] - bar["low"]
        if idx:
            prev_close = bars[idx - 1]["close"]
            tr = max(tr, abs(bar["high"] - prev_close), abs(bar["low"] - prev_close))
        trs.append(tr)
    atr = sum(trs[:period]) / period
    for idx in range(period, len(trs)):
        atr = (atr * (period - 1) + trs[idx]) / period
    return atr


def _price(value: float | None) -> str:
    if value is None:
        return "—"
    if abs(value) >= 1:
        text = f"{value:.4f}".rstrip("0").rstrip(".")
        return text or "0"
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def _pct(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:+.2f}%"


def _change_pct(closes: list[float], days: int) -> float | None:
    if len(closes) <= days:
        return None
    base = closes[-1 - days]
    if not base:
        return None
    return (closes[-1] - base) / base * 100


def _rsi_state(value: float | None) -> str | None:
    if value is None:
        return None
    if value >= 70:
        return "超买区"
    if value <= 30:
        return "超卖区"
    if value >= 55:
        return "偏强"
    if value <= 45:
        return "偏弱"
    return "中性"


def _kdj_state(kdj: dict | None) -> str | None:
    if kdj is None:
        return None
    if kdj["j"] >= 100 or kdj["k"] >= 85:
        return "高位超买"
    if kdj["j"] <= 0 or kdj["k"] <= 15:
        return "低位超卖"
    if kdj["k"] > kdj["d"]:
        return "偏多"
    if kdj["k"] < kdj["d"]:
        return "偏空"
    return "中性"


def _boll_position(close: float, boll: dict | None) -> str | None:
    if boll is None:
        return None
    if close > boll["upper"]:
        return "上轨上方（超买区）"
    if close >= boll["mid"]:
        return "中轨上方"
    if close >= boll["lower"]:
        return "中轨下方"
    return "下轨下方（超卖区）"


def _candle_patterns(bars: list[dict]) -> list[str]:
    last = bars[-1]
    opening, high, low, close = last["open"], last["high"], last["low"], last["close"]
    price_range = high - low
    body = abs(close - opening)
    upper = high - max(opening, close)
    lower = min(opening, close) - low
    patterns: list[str] = []
    if price_range > 0:
        if body <= price_range * 0.1:
            patterns.append("十字星")
        elif body >= price_range * 0.7:
            patterns.append("大阳线" if close > opening else "大阴线")
        if upper >= body * 2 and upper >= price_range * 0.45:
            patterns.append("长上影线")
        if lower >= body * 2 and lower >= price_range * 0.45:
            patterns.append("长下影线")
    if len(bars) >= 2:
        prev = bars[-2]
        prev_body = abs(prev["close"] - prev["open"])
        if (
            prev["close"] < prev["open"]
            and close > opening
            and close >= prev["open"]
            and opening <= prev["close"]
            and body > prev_body
        ):
            patterns.append("看涨吞没")
        if (
            prev["close"] > prev["open"]
            and close < opening
            and close <= prev["open"]
            and opening >= prev["close"]
            and body > prev_body
        ):
            patterns.append("看跌吞没")
        if low > prev["high"]:
            patterns.append("向上跳空")
        if high < prev["low"]:
            patterns.append("向下跳空")
    return patterns


def analyze_bars(bars: list[dict]) -> dict[str, Any]:
    """对时间正序的 OHLCV bars 计算趋势、均线、动量、波动、量能与 K 线形态。"""
    clean: list[dict] = []
    for bar in bars or []:
        try:
            entry = {
                "open": float(bar["open"]),
                "high": float(bar["high"]),
                "low": float(bar["low"]),
                "close": float(bar["close"]),
                "volume": float(bar.get("volume") or 0.0),
            }
        except (KeyError, TypeError, ValueError):
            continue
        clean.append(entry)
    if len(clean) < MIN_BARS:
        insufficient = f"K 线样本不足（{len(clean)} 根，至少需要 {MIN_BARS} 根），无法做形态分析。"
        return {
            "bar_count": len(clean),
            "sufficient": False,
            "summary": [insufficient],
            "summary_text": insufficient,
        }

    closes = [bar["close"] for bar in clean]
    close = closes[-1]
    ma5_series = _sma(closes, 5)
    ma10_series = _sma(closes, 10)
    ma20_series = _sma(closes, 20)
    ma60_series = _sma(closes, 60)
    ma5, ma10 = ma5_series[-1], ma10_series[-1]
    ma20, ma60 = ma20_series[-1], ma60_series[-1]

    alignment = None
    if None not in (ma5, ma10, ma20, ma60):
        if ma5 > ma10 > ma20 > ma60:
            alignment = "多头排列"
        elif ma5 < ma10 < ma20 < ma60:
            alignment = "空头排列"
        else:
            alignment = "均线交织"
    elif None not in (ma5, ma10, ma20):
        if ma5 > ma10 > ma20:
            alignment = "短期均线多头排列"
        elif ma5 < ma10 < ma20:
            alignment = "短期均线空头排列"
        else:
            alignment = "短期均线交织"

    ma_cross = None
    for pos in range(len(closes) - 1, max(len(closes) - 4, 0), -1):
        prev5, prev10 = ma5_series[pos - 1], ma10_series[pos - 1]
        cur5, cur10 = ma5_series[pos], ma10_series[pos]
        if None in (prev5, prev10, cur5, cur10):
            continue
        if prev5 <= prev10 and cur5 > cur10:
            ma_cross = f"近{len(closes) - pos}根内 MA5 上穿 MA10（金叉）"
            break
        if prev5 >= prev10 and cur5 < cur10:
            ma_cross = f"近{len(closes) - pos}根内 MA5 下穿 MA10（死叉）"
            break

    if ma20 is not None and ma60 is not None:
        if close > ma20 > ma60:
            trend = "上升趋势"
        elif close < ma20 < ma60:
            trend = "下降趋势"
        elif close >= ma20:
            trend = "震荡偏强"
        else:
            trend = "震荡偏弱"
    elif ma20 is not None:
        trend = "偏强" if close >= ma20 else "偏弱"
    else:
        trend = "数据不足"

    macd = _macd(closes)
    rsi14 = _rsi(closes, 14)
    kdj = _kdj(clean, 9, 3, 3)
    boll = _boll(closes, 20, 2.0)
    atr14 = _atr(clean, 14)
    patterns = _candle_patterns(clean)

    volume_ratio = None
    volume_state = None
    if len(clean) >= 6:
        prev_avg = sum(bar["volume"] for bar in clean[-6:-1]) / 5
        if prev_avg > 0:
            volume_ratio = clean[-1]["volume"] / prev_avg
            if volume_ratio >= 1.5:
                volume_state = "明显放量"
            elif volume_ratio >= 1.15:
                volume_state = "温和放量"
            elif volume_ratio <= 0.7:
                volume_state = "明显缩量"
            elif volume_ratio <= 0.85:
                volume_state = "温和缩量"
            else:
                volume_state = "量能平稳"

    recent = clean[-20:]
    support = min(bar["low"] for bar in recent)
    resistance = max(bar["high"] for bar in recent)
    range_pos = None
    if resistance > support:
        range_pos = (close - support) / (resistance - support) * 100
    pct5 = _change_pct(closes, 5)
    pct20 = _change_pct(closes, 20)
    last_change_pct = None
    if len(closes) >= 2 and closes[-2]:
        last_change_pct = (close - closes[-2]) / closes[-2] * 100
    up_days = sum(1 for bar in clean[-5:] if bar["close"] >= bar["open"])
    down_days = len(clean[-5:]) - up_days

    summary: list[str] = []
    rel = "—" if ma20 is None else ("上方" if close >= ma20 else "下方")
    summary.append(
        f"趋势：{trend}；收盘 {_price(close)} 位于 MA20（{_price(ma20)}）{rel}，"
        f"近5日 {_pct(pct5)}、近20日 {_pct(pct20)}。"
    )
    ma_parts = [
        f"MA5 {_price(ma5)}",
        f"MA10 {_price(ma10)}",
        f"MA20 {_price(ma20)}",
        f"MA60 {_price(ma60)}",
    ]
    ma_line = "均线：" + " / ".join(ma_parts)
    if alignment:
        ma_line += f"，{alignment}"
    if ma_cross:
        ma_line += f"，{ma_cross}"
    summary.append(ma_line + "。")
    if macd["dif"] is not None:
        macd_line = (
            f"MACD(12,26,9)：DIF {_price(macd['dif'])} / DEA {_price(macd['dea'])} / "
            f"柱 {_price(macd['hist'])}，{macd['state']}"
        )
        if macd["cross"]:
            macd_line += f"，{macd['cross']}"
        summary.append(macd_line + "。")
    momentum = []
    if rsi14 is not None:
        momentum.append(f"RSI(14) {rsi14:.1f}（{_rsi_state(rsi14)}）")
    if kdj is not None:
        kdj_text = (
            f"KDJ(9,3,3) K {kdj['k']:.1f} / D {kdj['d']:.1f} / J {kdj['j']:.1f}"
            f"（{_kdj_state(kdj)}）"
        )
        momentum.append(kdj_text)
    if momentum:
        summary.append("动量：" + "；".join(momentum) + "。")
    if boll is not None:
        summary.append(
            f"BOLL(20,2)：上轨 {_price(boll['upper'])} / 中轨 {_price(boll['mid'])} / "
            f"下轨 {_price(boll['lower'])}，收盘位于{_boll_position(close, boll)}。"
        )
    if volume_ratio is not None:
        direction = "收阳" if close >= clean[-1]["open"] else "收阴"
        summary.append(
            f"量价：最新成交量 {volume_ratio:.2f} 倍于前5日均量（{volume_state}，{direction}）；"
            f"近5日 {up_days} 阳 {down_days} 阴。"
        )
    range_line = f"支撑/压力：近20日低点 {_price(support)} / 高点 {_price(resistance)}"
    if range_pos is not None:
        range_line += f"，收盘位于20日区间 {range_pos:.0f}% 位置"
    summary.append(range_line + "。")
    if atr14 is not None:
        summary.append(f"波动：ATR(14) {_price(atr14)}（约为现价的 {atr14 / close * 100:.2f}%）。")
    pattern_text = "、".join(patterns) if patterns else "无明显单根/双根形态"
    summary.append(f"K线形态：最近一根{pattern_text}。")

    return {
        "bar_count": len(clean),
        "sufficient": True,
        "last_change_pct": round(last_change_pct, 2) if last_change_pct is not None else None,
        "change_5d_pct": round(pct5, 2) if pct5 is not None else None,
        "change_20d_pct": round(pct20, 2) if pct20 is not None else None,
        "trend": trend,
        "ma": {
            "ma5": ma5,
            "ma10": ma10,
            "ma20": ma20,
            "ma60": ma60,
            "alignment": alignment,
            "cross": ma_cross,
        },
        "macd": macd,
        "rsi14": rsi14,
        "rsi_state": _rsi_state(rsi14),
        "kdj": {**kdj, "state": _kdj_state(kdj)} if kdj is not None else None,
        "boll": {**boll, "position": _boll_position(close, boll)} if boll is not None else None,
        "atr14": atr14,
        "volume": {"ratio": volume_ratio, "state": volume_state},
        "support": support,
        "resistance": resistance,
        "range_position_pct": round(range_pos, 1) if range_pos is not None else None,
        "recent_high": max(bar["high"] for bar in recent),
        "recent_low": min(bar["low"] for bar in recent),
        "candle_patterns": patterns,
        "candle_up_days_5": up_days,
        "candle_down_days_5": down_days,
        "summary": summary,
        "summary_text": "\n".join(summary),
    }
