"""Bitget 全量 USDT 永续合约趋势的纯领域解析与变化计算。

字段依据 2026-11-25 一手实测（见 ADR-023 与 market-probe 证据）：
- `GET /api/v2/mix/market/tickers?productType=USDT-FUTURES` 返回 `data` 数组，
  含 `lastPr/high24h/low24h/change24h/usdtVolume/baseVolume/fundingRate/`
  `holdingAmount/markPrice/indexPrice/ts`；`change24h` 为比率
  （例如 -0.02716 表示 -2.716%），本模块只做确定的 ×100 换算并保留 2 位小数。
- `GET /api/v2/mix/market/candles` 返回 `data` 数组，每行至少 6 列：
  `[ts, open, high, low, close, volume, ...]`；
  仅用于后台建立 1 小时/7 天变化锚点，不把锚点缺失补成 0。

约束：不补零、不伪造缺失锚点、不跨场所拼接；锚点与变化均为可追溯的确定换算。
"""

import re
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

SYMBOL_PATTERN = re.compile(r"[A-Z0-9\u4e00-\u9fff]{2,40}")
HOUR_MS = 3_600_000
DAILY_ANCHOR_DAYS = 7
MAX_DAILY_CLOSES = 8
MAX_MINUTE_POINTS = 16
FIVE_MINUTE_MIN_AGE_SECONDS = 240
FIVE_MINUTE_MAX_AGE_SECONDS = 450
FIVE_MINUTE_TARGET_SECONDS = 300
PCT_QUANT = Decimal("0.01")


class TrendRecordError(ValueError):
    """供应商原始记录无效；只保留稳定错误码，不携带上游原文。"""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _finite_decimal(value: object, *, positive: bool = False, non_negative: bool = False) -> str:
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise TrendRecordError("INVALID_PROVIDER_RECORD")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise TrendRecordError("INVALID_PROVIDER_RECORD") from exc
    if not number.is_finite() or (positive and number <= 0) or (non_negative and number < 0):
        raise TrendRecordError("INVALID_PROVIDER_RECORD")
    return str(value)


def _optional_decimal(
    value: object, *, positive: bool = False, non_negative: bool = False
) -> str | None:
    if value is None or value == "":
        return None
    return _finite_decimal(value, positive=positive, non_negative=non_negative)


def _raw_timestamp(value: object) -> str:
    text = str(value)
    if not re.fullmatch(r"[0-9]{13}", text):
        raise TrendRecordError("INVALID_PROVIDER_RECORD")
    return text


def _optional_text(value: object) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise TrendRecordError("INVALID_PROVIDER_RECORD")
    return value


def _utc_from_ms(raw: str) -> datetime:
    value = int(raw)
    return datetime.fromtimestamp(value // 1000, tz=UTC).replace(microsecond=(value % 1000) * 1000)


def _envelope_data(payload: object) -> list:
    if not isinstance(payload, dict):
        raise TrendRecordError("INVALID_PROVIDER_RECORD")
    if payload.get("code") != "00000" or payload.get("msg") != "success":
        raise TrendRecordError("INVALID_PROVIDER_RECORD")
    data = payload.get("data")
    if not isinstance(data, list):
        raise TrendRecordError("INVALID_PROVIDER_RECORD")
    return data


def parse_bitget_futures_tickers(payload: object) -> list[dict]:
    """解析全量 USDT 永续 ticker；任一记录形态/数值异常即拒绝整份响应。"""
    data = _envelope_data(payload)
    if not data:
        raise TrendRecordError("INVALID_PROVIDER_RECORD")
    tickers: list[dict] = []
    seen: set[str] = set()
    for record in data:
        if not isinstance(record, dict):
            raise TrendRecordError("INVALID_PROVIDER_RECORD")
        symbol = record.get("symbol")
        if not isinstance(symbol, str) or SYMBOL_PATTERN.fullmatch(symbol) is None:
            raise TrendRecordError("INVALID_PROVIDER_RECORD")
        if symbol in seen:
            raise TrendRecordError("INVALID_PROVIDER_RECORD")
        seen.add(symbol)
        tickers.append(
            {
                "symbol": symbol,
                "last_price": _finite_decimal(record.get("lastPr"), positive=True),
                "change_24h_raw": _optional_decimal(record.get("change24h")),
                "high_24h": _optional_decimal(record.get("high24h"), positive=True),
                "low_24h": _optional_decimal(record.get("low24h"), positive=True),
                "open_24h": _optional_decimal(record.get("open24h"), positive=True),
                "usdt_volume_24h": _optional_decimal(record.get("usdtVolume"), non_negative=True),
                "base_volume_24h": _optional_decimal(record.get("baseVolume"), non_negative=True),
                "funding_rate": _optional_decimal(record.get("fundingRate")),
                "open_interest": _optional_decimal(record.get("holdingAmount"), non_negative=True),
                "mark_price": _optional_decimal(record.get("markPrice"), positive=True),
                "index_price": _optional_decimal(record.get("indexPrice"), positive=True),
                "source_time_raw": _raw_timestamp(record.get("ts")),
                "symbol_status": _optional_text(record.get("symbolStatus")),
            }
        )
    return tickers


def parse_bitget_hourly_candles(payload: object) -> list[dict]:
    """解析 Bitget 1H K 线，仅保留锚点计算需要的 `open_time_raw` 与 `close`。"""
    data = _envelope_data(payload)
    if not data:
        raise TrendRecordError("INVALID_PROVIDER_RECORD")
    bars: list[dict] = []
    previous: int | None = None
    for row in data:
        if not isinstance(row, list) or len(row) < 6:
            raise TrendRecordError("INVALID_PROVIDER_RECORD")
        raw_time = _raw_timestamp(row[0])
        close = _finite_decimal(row[4], positive=True)
        current = int(raw_time)
        if previous is not None and current <= previous:
            raise TrendRecordError("INVALID_PROVIDER_RECORD")
        previous = current
        bars.append({"open_time_raw": raw_time, "close": close})
    return bars


def parse_binance_exchange_symbols(payload: object) -> dict[str, str]:
    """解析币安 USDⓈ-M 目录，仅保留 USDT 保证金、交易中的永续（含股票/商品类 TRADIFI 永续）。"""
    if not isinstance(payload, dict):
        raise TrendRecordError("INVALID_PROVIDER_RECORD")
    symbols = payload.get("symbols")
    if not isinstance(symbols, list):
        raise TrendRecordError("INVALID_PROVIDER_RECORD")
    result: dict[str, str] = {}
    for row in symbols:
        if not isinstance(row, dict):
            raise TrendRecordError("INVALID_PROVIDER_RECORD")
        if (
            row.get("quoteAsset") != "USDT"
            or row.get("marginAsset") != "USDT"
            or row.get("status") != "TRADING"
            or row.get("contractType") not in {"PERPETUAL", "TRADIFI_PERPETUAL"}
        ):
            continue
        symbol = row.get("symbol")
        if not isinstance(symbol, str) or SYMBOL_PATTERN.fullmatch(symbol) is None:
            raise TrendRecordError("INVALID_PROVIDER_RECORD")
        if symbol in result:
            raise TrendRecordError("INVALID_PROVIDER_RECORD")
        result[symbol] = str(row["contractType"])
    if not result:
        raise TrendRecordError("INVALID_PROVIDER_RECORD")
    return result


def parse_binance_premium_index(
    payload: object,
    symbols: dict[str, str] | None = None,
) -> dict[str, dict]:
    """解析全量 premiumIndex：标记价、指数价与最新资金费率；缺失字段保持 None。

    全量接口同时返回交割合约（如 `BTCUSDT_261225`，符号含下划线），它们不在永续目录内，
    直接跳过而不拒绝整份响应。
    """
    if not isinstance(payload, list) or not payload:
        raise TrendRecordError("INVALID_PROVIDER_RECORD")
    result: dict[str, dict] = {}
    for record in payload:
        if not isinstance(record, dict):
            raise TrendRecordError("INVALID_PROVIDER_RECORD")
        symbol = record.get("symbol")
        if not isinstance(symbol, str):
            raise TrendRecordError("INVALID_PROVIDER_RECORD")
        if SYMBOL_PATTERN.fullmatch(symbol) is None:
            continue
        if symbols is not None and symbol not in symbols:
            continue
        result[symbol] = {
            "mark_price": _optional_decimal(record.get("markPrice"), positive=True),
            "index_price": _optional_decimal(record.get("indexPrice"), positive=True),
            "funding_rate": _optional_decimal(record.get("lastFundingRate")),
        }
    return result


def parse_binance_tickers(
    payload: object,
    symbols: dict[str, str],
    premium: dict[str, dict],
) -> list[dict]:
    """解析币安全量 24hr ticker，按目录过滤并合并 premiumIndex；任一选中记录异常拒绝整份响应。"""
    if not isinstance(payload, list) or not payload:
        raise TrendRecordError("INVALID_PROVIDER_RECORD")
    tickers: list[dict] = []
    seen: set[str] = set()
    for record in payload:
        if not isinstance(record, dict):
            raise TrendRecordError("INVALID_PROVIDER_RECORD")
        symbol = record.get("symbol")
        if not isinstance(symbol, str):
            raise TrendRecordError("INVALID_PROVIDER_RECORD")
        if symbol not in symbols:
            continue
        if symbol in seen:
            raise TrendRecordError("INVALID_PROVIDER_RECORD")
        seen.add(symbol)
        extra = premium.get(symbol) or {}
        tickers.append(
            {
                "symbol": symbol,
                "last_price": _finite_decimal(record.get("lastPrice"), positive=True),
                "change_24h_raw": _optional_decimal(record.get("priceChangePercent")),
                "change_24h_unit": "percent",
                "high_24h": _optional_decimal(record.get("highPrice"), positive=True),
                "low_24h": _optional_decimal(record.get("lowPrice"), positive=True),
                "open_24h": _optional_decimal(record.get("openPrice"), positive=True),
                "usdt_volume_24h": _optional_decimal(record.get("quoteVolume"), non_negative=True),
                "base_volume_24h": _optional_decimal(record.get("volume"), non_negative=True),
                "funding_rate": extra.get("funding_rate"),
                "open_interest": None,
                "mark_price": extra.get("mark_price"),
                "index_price": extra.get("index_price"),
                "source_time_raw": _raw_timestamp(record.get("closeTime")),
                "symbol_status": "TRADING",
                "contract_type": symbols[symbol],
            }
        )
    if not tickers:
        raise TrendRecordError("INVALID_PROVIDER_RECORD")
    return tickers


def parse_binance_hourly_candles(payload: object) -> list[dict]:
    """解析币安 1h K 线数组，仅保留锚点计算需要的 `open_time_raw` 与 `close`。"""
    if not isinstance(payload, list) or not payload:
        raise TrendRecordError("INVALID_PROVIDER_RECORD")
    bars: list[dict] = []
    previous: int | None = None
    for row in payload:
        if not isinstance(row, list) or len(row) < 6:
            raise TrendRecordError("INVALID_PROVIDER_RECORD")
        raw_time = _raw_timestamp(row[0])
        close = _finite_decimal(row[4], positive=True)
        current = int(raw_time)
        if previous is not None and current <= previous:
            raise TrendRecordError("INVALID_PROVIDER_RECORD")
        previous = current
        bars.append({"open_time_raw": raw_time, "close": close})
    return bars


def hour_bucket(now: datetime) -> datetime:
    return now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def utc_date(now: datetime) -> date:
    return now.astimezone(UTC).date()


def _parse_iso(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _normalize_daily_closes(value: object) -> list[dict]:
    """把锚点中的日收盘列表整理为按日期升序、最多 8 条的合法记录。"""
    if not isinstance(value, list):
        return []
    merged: dict[str, str] = {}
    for item in value:
        if not isinstance(item, dict):
            continue
        day = item.get("date")
        close = item.get("close")
        if not isinstance(day, str):
            continue
        try:
            date.fromisoformat(day)
            number = Decimal(str(close))
        except (ValueError, InvalidOperation):
            continue
        if not number.is_finite() or number <= 0:
            continue
        merged[day] = str(close)
    ordered = sorted(merged.items())[-MAX_DAILY_CLOSES:]
    return [{"date": day, "close": close} for day, close in ordered]


def empty_anchor() -> dict:
    return {
        "prev_hour_close": None,
        "hour_bucket": None,
        "daily_closes": [],
        "minute_points": [],
        "last_price": None,
        "last_price_at": None,
        "bootstrapped_at": None,
    }


def build_anchor_from_hourly_bars(bars: list[dict], now: datetime) -> dict:
    """由 1H K 线建立锚点：上一完整小时收盘价 + 最近 8 个 UTC 日收盘价。"""
    if not bars:
        raise TrendRecordError("INVALID_PROVIDER_RECORD")
    current = now.astimezone(UTC)
    bucket = hour_bucket(current)
    bucket_ms = int(bucket.timestamp() * 1000)
    completed = [bar for bar in bars if int(bar["open_time_raw"]) < bucket_ms]
    prev_hour_close = completed[-1]["close"] if completed else None
    daily: dict[str, str] = {}
    for bar in completed:
        day = _utc_from_ms(bar["open_time_raw"]).date().isoformat()
        daily[day] = bar["close"]
    anchor = empty_anchor()
    anchor["prev_hour_close"] = prev_hour_close
    anchor["hour_bucket"] = bucket.isoformat()
    anchor["daily_closes"] = _normalize_daily_closes(
        [{"date": day, "close": close} for day, close in sorted(daily.items())]
    )
    anchor["bootstrapped_at"] = current.isoformat()
    return anchor


def _normalize_minute_points(value: object) -> list[dict]:
    """整理最近分钟级滚动价格点（按分钟桶升序，最多保留 16 个点用于 5 分钟涨跌计算）。"""
    if not isinstance(value, list):
        return []
    merged: dict[int, str] = {}
    for item in value:
        if not isinstance(item, dict):
            continue
        ts = item.get("t")
        price = item.get("p")
        if not isinstance(ts, int) or isinstance(ts, bool) or ts <= 0:
            continue
        try:
            number = Decimal(str(price))
        except (InvalidOperation, ValueError):
            continue
        if not number.is_finite() or number <= 0:
            continue
        merged[ts] = str(price)
    ordered = sorted(merged.items())[-MAX_MINUTE_POINTS:]
    return [{"t": ts, "p": price} for ts, price in ordered]


def anchor_5m_price(anchor: dict, now: datetime) -> str | None:
    """从分钟滚动点中取距当前最接近 5 分钟前（4–7.5 分钟窗口内）的价格；缺失返回 None。"""
    current_sec = int(now.astimezone(UTC).timestamp())
    points = _normalize_minute_points(anchor.get("minute_points"))
    best_price: str | None = None
    best_distance: int | None = None
    for item in points:
        age = current_sec - item["t"]
        if not FIVE_MINUTE_MIN_AGE_SECONDS <= age <= FIVE_MINUTE_MAX_AGE_SECONDS:
            continue
        distance = abs(age - FIVE_MINUTE_TARGET_SECONDS)
        if best_distance is None or distance < best_distance:
            best_distance = distance
            best_price = item["p"]
    return best_price


def update_anchor(anchor: dict | None, last_price: str, now: datetime) -> dict:
    """按最新价推进小时/日滚动：小时切换把上一小时最后观测价作为 1 小时锚点。"""
    current = now.astimezone(UTC)
    updated = dict(anchor) if isinstance(anchor, dict) else empty_anchor()
    updated["daily_closes"] = _normalize_daily_closes(updated.get("daily_closes"))
    minute_points = _normalize_minute_points(updated.get("minute_points"))
    minute_bucket = int(current.timestamp() // 60) * 60
    point_map = {item["t"]: item["p"] for item in minute_points}
    point_map[minute_bucket] = last_price
    updated["minute_points"] = _normalize_minute_points(
        [{"t": ts, "p": price} for ts, price in sorted(point_map.items())]
    )
    bucket = hour_bucket(current)
    bucket_iso = bucket.isoformat()
    previous_bucket = (bucket - timedelta(hours=1)).isoformat()
    last_at = _parse_iso(updated.get("last_price_at"))
    if updated.get("hour_bucket") != bucket_iso:
        # 只有上一时段恰好是前一小时且最后观测发生在其内，才可作为 1 小时锚点；
        # 采集中断更久时宁可留空，也不把更早的价格冒充 1 小时前价格。
        if (
            updated.get("hour_bucket") == previous_bucket
            and last_at is not None
            and last_at >= bucket - timedelta(hours=1)
            and isinstance(updated.get("last_price"), str)
        ):
            updated["prev_hour_close"] = updated["last_price"]
        else:
            updated["prev_hour_close"] = None
            # 停机或采集断档超过 1 小时导致锚点失效时，清除 bootstrapped_at 以触发后台自动重补。
            if updated.get("hour_bucket") is not None:
                updated["bootstrapped_at"] = None
        updated["hour_bucket"] = bucket_iso
    today = current.date().isoformat()
    if last_at is not None and isinstance(updated.get("last_price"), str):
        previous_day = last_at.date().isoformat()
        if previous_day < today:
            if (current.date() - last_at.date()).days >= 2:
                updated["bootstrapped_at"] = None
            closes = {
                item["date"]: item["close"] for item in updated["daily_closes"]
            }
            closes[previous_day] = updated["last_price"]
            updated["daily_closes"] = _normalize_daily_closes(
                [{"date": day, "close": close} for day, close in sorted(closes.items())]
            )
    updated["last_price"] = last_price
    updated["last_price_at"] = current.isoformat()
    return updated


def _format_pct(value: Decimal) -> str:
    quantized = value.quantize(PCT_QUANT, rounding=ROUND_HALF_UP)
    if quantized == 0:
        quantized = Decimal("0.00")
    return format(quantized, "f")


def change_pct(last_price: str | None, anchor_price: str | None) -> str | None:
    """确定换算的涨跌幅百分比；任一价格缺失或非法返回 None，不补 0。"""
    if last_price is None or anchor_price is None:
        return None
    try:
        last = Decimal(str(last_price))
        anchor = Decimal(str(anchor_price))
    except (InvalidOperation, ValueError):
        return None
    if not last.is_finite() or not anchor.is_finite() or last <= 0 or anchor <= 0:
        return None
    return _format_pct((last - anchor) / anchor * Decimal("100"))


def ratio_to_pct(raw_ratio: str | None) -> str | None:
    """把平台比率原文（如 -0.02716）换算为百分比字符串；缺失返回 None。"""
    if raw_ratio is None:
        return None
    try:
        ratio = Decimal(str(raw_ratio))
    except (InvalidOperation, ValueError):
        return None
    if not ratio.is_finite():
        return None
    return _format_pct(ratio * Decimal("100"))


def percent_to_pct(raw_percent: str | None) -> str | None:
    """把平台已是百分比的原文（如 2.716 表示 2.716%）规范为两位小数字符串；缺失返回 None。"""
    if raw_percent is None:
        return None
    try:
        percent = Decimal(str(raw_percent))
    except (InvalidOperation, ValueError):
        return None
    if not percent.is_finite():
        return None
    return _format_pct(percent)


def anchor_7d_price(anchor: dict, now: datetime) -> str | None:
    """取恰好 7 个自然日前的 UTC 日收盘锚点；缺该日期则不计算。"""
    target = (utc_date(now) - timedelta(days=DAILY_ANCHOR_DAYS)).isoformat()
    for item in _normalize_daily_closes(anchor.get("daily_closes")):
        if item["date"] == target:
            return item["close"]
    return None


def build_contract_trend(
    ticker: dict, anchor: dict | None, now: datetime
) -> tuple[dict, dict]:
    """合并 ticker 与锚点，返回 (趋势 DTO 原始字典, 更新后的锚点)。"""
    updated = update_anchor(anchor, ticker["last_price"], now)
    raw_change = ticker.get("change_24h_raw")
    change_24h = (
        percent_to_pct(raw_change)
        if ticker.get("change_24h_unit") == "percent"
        else ratio_to_pct(raw_change)
    )
    dto = {
        "symbol": ticker["symbol"],
        "last_price": ticker["last_price"],
        "mark_price": ticker.get("mark_price"),
        "index_price": ticker.get("index_price"),
        "change_5m_pct": change_pct(ticker["last_price"], anchor_5m_price(updated, now)),
        "change_1h_pct": change_pct(ticker["last_price"], updated.get("prev_hour_close")),
        "change_24h_pct": change_24h,
        "change_7d_pct": change_pct(ticker["last_price"], anchor_7d_price(updated, now)),
        "high_24h": ticker.get("high_24h"),
        "low_24h": ticker.get("low_24h"),
        "open_24h": ticker.get("open_24h"),
        "usdt_volume_24h": ticker.get("usdt_volume_24h"),
        "base_volume_24h": ticker.get("base_volume_24h"),
        "funding_rate": ticker.get("funding_rate"),
        "open_interest": ticker.get("open_interest"),
        "source_time_raw": ticker["source_time_raw"],
        "symbol_status": ticker.get("symbol_status"),
        "contract_type": ticker.get("contract_type"),
    }
    return dto, updated
