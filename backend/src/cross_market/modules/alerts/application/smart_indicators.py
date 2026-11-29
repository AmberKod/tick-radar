"""技术指标与复合观察规则快照构造器（仅通过 indicators.application 公共接口获取指标）。"""

from __future__ import annotations

from decimal import Decimal

from cross_market.modules.alerts.domain.smart_engine import (
    INDICATOR_SIGNALS,
    IndicatorSnapshot,
)
from cross_market.modules.indicators.application.minute_schemas import MinuteIndicatorRequest
from cross_market.modules.indicators.application.schemas import (
    IndicatorExtraParameters,
    IndicatorParameters,
    IndicatorRequest,
)

# 与用户常用短线参数一致的默认值。
DEFAULT_INDICATOR_PARAMS = {
    "ma_period": 10,
    "macd_fast": 6,
    "macd_slow": 13,
    "macd_signal": 5,
    "kdj_lookback": 13,
    "kdj_k": 5,
    "kdj_d": 5,
    "atr_period": 14,
}


def _dec(raw: str | None) -> Decimal | None:
    if raw is None:
        return None
    try:
        val = Decimal(raw)
        return val if val.is_finite() else None
    except Exception:
        return None


def rule_needs_indicators(rule_type: str, rule_config: dict | None) -> bool:
    if not isinstance(rule_config, dict):
        return False
    if rule_type == "INDICATOR_SIGNAL":
        return True
    if rule_type == "COMPOSITE":
        conditions = rule_config.get("conditions") or []
        return any(
            isinstance(item, dict) and item.get("kind") in INDICATOR_SIGNALS
            for item in conditions
        )
    return False


def _rule_needs_extras(rule_type: str, rule_config: dict) -> bool:
    extra_kinds = {"RSI_OVERSOLD", "RSI_OVERBOUGHT", "BOLL_BREAK_UPPER", "BOLL_BREAK_LOWER"}
    if rule_type == "INDICATOR_SIGNAL":
        return rule_config.get("signal") in extra_kinds
    conditions = rule_config.get("conditions") or []
    return any(isinstance(item, dict) and item.get("kind") in extra_kinds for item in conditions)


async def fetch_indicator_snapshot(
    symbol: str,
    rule_type: str,
    rule_config: dict,
    *,
    indicator_service=None,
    minute_indicator_service=None,
    cache: dict[tuple, IndicatorSnapshot | None] | None = None,
) -> IndicatorSnapshot | None:
    """按规则参数从日线/15分钟指标服务拉取最近两根 Bar 并抽取 IndicatorSnapshot。"""
    timeframe = rule_config.get("timeframe", "day")
    adjustment = rule_config.get("adjustment", "qfq" if timeframe == "day" else "vendor_unverified")
    raw_params = dict(DEFAULT_INDICATOR_PARAMS)
    if isinstance(rule_config.get("indicator_params"), dict):
        raw_params.update(rule_config["indicator_params"])
    needs_extras = _rule_needs_extras(rule_type, rule_config)

    cache_key = (
        symbol,
        timeframe,
        adjustment,
        needs_extras,
        tuple(sorted((k, str(v)) for k, v in raw_params.items())),
    )
    if cache is not None and cache_key in cache:
        return cache[cache_key]

    base_params = IndicatorParameters(
        ma_period=raw_params["ma_period"],
        macd_fast=raw_params["macd_fast"],
        macd_slow=raw_params["macd_slow"],
        macd_signal=raw_params["macd_signal"],
        kdj_lookback=raw_params["kdj_lookback"],
        kdj_k=raw_params["kdj_k"],
        kdj_d=raw_params["kdj_d"],
        atr_period=raw_params["atr_period"],
    )
    extras = (
        IndicatorExtraParameters(
            rsi_period=raw_params.get("rsi_period", 14),
            boll_period=raw_params.get("boll_period", 20),
            boll_multiplier=str(raw_params.get("boll_multiplier", "2")),
        )
        if needs_extras
        else None
    )

    try:
        if timeframe == "m15":
            if minute_indicator_service is None:
                snap = None
            else:
                req = MinuteIndicatorRequest(
                    symbol=symbol, limit=30, parameters=base_params, extras=extras
                )
                resp = await minute_indicator_service.calculate_minute(req)
                snap = _snapshot_from_response(resp)
        else:
            if indicator_service is None:
                snap = None
            else:
                # 美股不支持后复权，保守回退到前复权
                eff_adj = "qfq" if symbol.startswith("US:") and adjustment == "hfq" else adjustment
                req = IndicatorRequest(
                    symbol=symbol,
                    limit=30,
                    adjustment=eff_adj,
                    parameters=base_params,
                    extras=extras,
                )
                resp = await indicator_service.calculate_daily(req)
                snap = _snapshot_from_response(resp)
    except Exception:
        snap = None

    if cache is not None:
        cache[cache_key] = snap
    return snap


def _snapshot_from_response(resp) -> IndicatorSnapshot | None:
    bars = resp.history.bars
    points = resp.points
    if len(bars) < 2 or len(points) < 2:
        return None
    prev_bar, cur_bar = bars[-2], bars[-1]
    prev_pt, cur_pt = points[-2], points[-1]
    extra_pts = resp.extras.points if getattr(resp, "extras", None) is not None else None
    cur_extra = extra_pts[-1] if extra_pts else None
    bar_key = (
        cur_bar.timestamp.isoformat()
        if hasattr(cur_bar, "timestamp")
        else str(cur_bar.date)
    )
    return IndicatorSnapshot(
        bar_key=bar_key,
        prev_close=_dec(prev_bar.close),
        close=_dec(cur_bar.close),
        prev_ma=_dec(prev_pt.ma),
        ma=_dec(cur_pt.ma),
        prev_dif=_dec(prev_pt.dif),
        dif=_dec(cur_pt.dif),
        prev_dea=_dec(prev_pt.dea),
        dea=_dec(cur_pt.dea),
        kdj_k=_dec(cur_pt.k),
        kdj_d=_dec(cur_pt.d),
        kdj_j=_dec(cur_pt.j),
        rsi=_dec(cur_extra.rsi) if cur_extra is not None else None,
        boll_upper=_dec(cur_extra.boll_upper) if cur_extra is not None else None,
        boll_lower=_dec(cur_extra.boll_lower) if cur_extra is not None else None,
    )
