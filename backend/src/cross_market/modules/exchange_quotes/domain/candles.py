"""加密平台股票类标的 K 线的纯领域解析。

只依据 2026-11-25 一手接口响应（7890 出口实测，见 ADR-023「接口实测」）：
- 币安 USDⓈ-M `fapi/v1/klines`：数组，每行 12 列，[0] 开盘毫秒、[1..4] OHLC、
  [5] 成交量、[6] 收盘毫秒；`1m/5m/15m/1h/1d` 实测 200。
- Bitget USDT-FUTURES `v2/mix/market/candles`：`{"code","msg","data":[[...]]}`，
  每行 7 列，[0] 毫秒、[1..4] OHLC、[5] 成交量、[6] 计价成交量；
  `1m/5m/15m/1H/1D` 实测成功，小写 `1h/1d` 返回 400171，故按场所映射参数。

约束：不推断时间语义、不推断最后一根是否已收盘、不补零、不跨场所拼接、
不为缺失周期伪造数据；SPOT 挂牌端点未实测，不发出请求。
"""

from datetime import UTC, datetime
from decimal import Decimal

from cross_market.modules.exchange_quotes.domain.quotes import (
    AVAILABLE,
    NOT_PROVIDED,
    ExchangeRecordError,
    _finite_decimal,
    _raw_timestamp,
)

# 对外统一周期；两所参数不同，映射依据均为本次一手实测。
INTERVALS: tuple[str, ...] = ("1m", "5m", "15m", "1h", "1d")
BINANCE_INTERVAL = {"1m": "1m", "5m": "5m", "15m": "15m", "1h": "1h", "1d": "1d"}
BITGET_GRANULARITY = {"1m": "1m", "5m": "5m", "15m": "15m", "1h": "1H", "1d": "1D"}
MIN_LIMIT = 1
MAX_LIMIT = 200

# K 线字段可用性按场所分别声明；两所都不提供「已收盘确认」标志，不得推断。
BINANCE_CANDLE_FIELDS: dict[str, str] = {
    "open_time": AVAILABLE,
    "open": AVAILABLE,
    "high": AVAILABLE,
    "low": AVAILABLE,
    "close": AVAILABLE,
    "volume": AVAILABLE,
    "close_time": AVAILABLE,
    "confirmed": NOT_PROVIDED,
}
BITGET_CANDLE_FIELDS: dict[str, str] = {
    "open_time": AVAILABLE,
    "open": AVAILABLE,
    "high": AVAILABLE,
    "low": AVAILABLE,
    "close": AVAILABLE,
    "volume": AVAILABLE,
    "close_time": NOT_PROVIDED,
    "confirmed": NOT_PROVIDED,
}

CANDLE_DISCLOSURE_SUFFIX = (
    "K 线为公开接口 REST 快照，非本地维护的增量行情；源端时间字段语义、"
    "最后一根是否已收盘、展示/缓存授权均未核验，仅供观察。"
)
CANDLE_WARNING = "K 线为观察快照，实时时效、授权与源独立性尚未验收"
LAST_BAR_WARNING = (
    "最后一根 K 线可能仍在形成；两所均未提供已收盘确认标志，不推断 confirmed，"
    "币安 closeTime 仅保留原文、未核验语义"
)


def interval_parameter(venue: str, interval: str) -> str:
    """返回该场所实际使用的周期参数；白名单外一律拒绝，不猜测。"""
    if interval not in INTERVALS:
        raise ValueError("不支持的 K 线周期")
    mapping = BINANCE_INTERVAL if venue == "BINANCE" else BITGET_GRANULARITY
    return mapping[interval]


def candle_field_availability(venue: str) -> dict[str, str]:
    return dict(BINANCE_CANDLE_FIELDS if venue == "BINANCE" else BITGET_CANDLE_FIELDS)


def _utc_from_ms(raw: str) -> datetime:
    """源端 13 位毫秒原文 → UTC datetime；只做确定换算，不推断字段语义。"""
    value = int(raw)
    return datetime.fromtimestamp(value // 1000, tz=UTC).replace(microsecond=(value % 1000) * 1000)


def _bar(
    raw_time: object,
    o: object,
    h: object,
    low_raw: object,
    c: object,
    v: object,
    close_time: object | None,
) -> dict:
    """校验单根 OHLCV 并返回原文字符串；任一字段非法即拒绝整份记录。"""
    open_time_raw = _raw_timestamp(raw_time)
    open_price = _finite_decimal(o, "open", positive=True)
    high = _finite_decimal(h, "high", positive=True)
    low = _finite_decimal(low_raw, "low", positive=True)
    close_price = _finite_decimal(c, "close", positive=True)
    volume = _finite_decimal(v, "volume", positive=False)
    high_number, low_number = Decimal(high), Decimal(low)
    if high_number < max(Decimal(open_price), Decimal(close_price), low_number) or low_number > min(
        Decimal(open_price), Decimal(close_price), high_number
    ):
        raise ExchangeRecordError("INVALID_PROVIDER_RECORD")
    close_time_raw = _raw_timestamp(close_time) if close_time is not None else None
    return {
        "open_time_raw": open_time_raw,
        "open_time_utc": _utc_from_ms(open_time_raw),
        "open": open_price,
        "high": high,
        "low": low,
        "close": close_price,
        "volume": volume,
        "close_time_raw": close_time_raw,
        "confirmed": None,
    }


def _ordered(bars: list[dict], limit: int) -> list[dict]:
    """按开盘时间严格升序去重；不补洞、不插值，超出请求根数只取最后 limit 根。"""
    previous: int | None = None
    for bar in bars:
        value = int(bar["open_time_raw"])
        if previous is not None and value <= previous:
            raise ExchangeRecordError("INVALID_PROVIDER_RECORD")
        previous = value
    return bars[-limit:]


def parse_binance_klines(payload: object, limit: int) -> list[dict]:
    """解析币安 klines 数组；形态或数值异常一律拒绝整份记录，不静默丢弃。"""
    if not isinstance(payload, list) or not payload:
        raise ExchangeRecordError("INVALID_PROVIDER_RECORD")
    bars = []
    for row in payload:
        if not isinstance(row, list) or len(row) < 7:
            raise ExchangeRecordError("INVALID_PROVIDER_RECORD")
        bars.append(_bar(row[0], row[1], row[2], row[3], row[4], row[5], row[6]))
    return _ordered(bars, limit)


def parse_bitget_candles(payload: object, limit: int) -> list[dict]:
    """解析 Bitget mix candles；code/msg 与 data 形态任一异常即拒绝。"""
    if (
        not isinstance(payload, dict)
        or payload.get("code") != "00000"
        or payload.get("msg") != "success"
    ):
        raise ExchangeRecordError("INVALID_PROVIDER_RECORD")
    data = payload.get("data")
    if not isinstance(data, list) or not data:
        raise ExchangeRecordError("INVALID_PROVIDER_RECORD")
    bars = []
    for row in data:
        if not isinstance(row, list) or len(row) < 6:
            raise ExchangeRecordError("INVALID_PROVIDER_RECORD")
        bars.append(_bar(row[0], row[1], row[2], row[3], row[4], row[5], None))
    return _ordered(bars, limit)
