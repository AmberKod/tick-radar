import json
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation, localcontext
from zoneinfo import ZoneInfo

TIMEZONES = {"CN": "Asia/Shanghai", "HK": "Asia/Hong_Kong", "US": "America/New_York"}
CURRENCIES = {"CN": "CNY", "HK": "HKD", "US": "USD"}
WARNING = "观察报价，开市时效尚未验收"


def provider_symbol(symbol: str) -> str:
    market, _, ticker = symbol.partition(":")
    if market == "CN" and re.fullmatch(r"[0-9]{6}", ticker):
        if ticker.startswith(("6", "5")):
            return "sh" + ticker
        if ticker.startswith(("0", "3", "15")):
            return "sz" + ticker
        if ticker.startswith(("4", "8", "92")):
            return "bj" + ticker
    if market == "HK" and re.fullmatch(r"0[0-9]{4}", ticker):
        return "hk" + ticker
    if (
        market == "US"
        and len(ticker) <= 20
        and re.fullmatch(r"[A-Z][A-Z0-9]*(?:[.-][A-Z0-9]+)*", ticker)
    ):
        return "us" + ticker
    raise ValueError("不支持的证券代码")


def infer_exchange(symbol: str) -> str | None:
    key = provider_symbol(symbol)
    return {"sh": "SSE", "sz": "SZSE", "bj": "BSE", "hk": "HKEX"}.get(key[:2])


def source_time_age(
    market: str,
    timestamp: datetime | None,
    checked_at: datetime,
    *,
    timezone_basis: str | None = None,
) -> float | None:
    if timestamp is None:
        return None
    # 非沪深港市场必须明确是 UTC 时间才能算龄；`SOURCE_DECLARED_DELAY` 是「接收时刻
    # 减去源端已声明的固定延迟」得到的来源时间，与 UTC_EXPLICIT 同样可比较。
    if market not in {"CN", "HK"} and timezone_basis not in {
        "UTC_EXPLICIT",
        "SOURCE_DECLARED_DELAY",
    }:
        return None
    if (
        timestamp.tzinfo is None
        or timestamp.utcoffset() is None
        or checked_at.tzinfo is None
        or checked_at.utcoffset() is None
    ):
        return None
    return (checked_at.astimezone(UTC) - timestamp.astimezone(UTC)).total_seconds()


def source_time_status(age: float | None) -> str:
    if age is None:
        return "UNKNOWN"
    if age > 180:
        return "STALE"
    if age < -5:
        return "FUTURE"
    return "RECENT"


def positive_decimal(raw: str) -> Decimal:
    if not re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,12})?", raw):
        raise ValueError("价格格式无效")
    number = Decimal(raw)
    if not number.is_finite() or number <= 0:
        raise ValueError("价格必须为正数")
    return number


def parse_record(symbol: str, raw: str) -> dict:
    provider_symbol(symbol)
    market, ticker = symbol.split(":")
    parts = raw.split("~")
    currencies = {part.strip().upper() for part in parts} & {"USD", "CNY", "RMB", "HKD"}
    currencies = {"CNY" if value == "RMB" else value for value in currencies}
    if currencies - {CURRENCIES[market]}:
        raise ValueError("供应商报价币种不匹配")
    if len(parts) < 5:
        raise ValueError("报价记录不完整")
    actual = parts[2]
    provider_exchange = infer_exchange(symbol)
    if market == "US":
        exchanges = {".OQ": "NASDAQ", ".N": "NYSE", ".A": "AMEX"}
        suffix = actual.removeprefix(ticker) if actual.startswith(ticker) else None
        matched = actual == ticker or suffix in exchanges
        provider_exchange = exchanges.get(suffix)
    else:
        matched = actual == ticker
    if not matched or (market in {"HK", "US"} and parts[0] != {"HK": "100", "US": "200"}[market]):
        raise ValueError("供应商证券标识不匹配")
    price, previous = positive_decimal(parts[3]), positive_decimal(parts[4])
    with localcontext() as context:
        context.prec = 80
        change = price - previous
        percent = (change / previous * 100).quantize(Decimal("0.0001"))
    source_time = parts[30].strip() if len(parts) > 30 else ""
    timestamp = None
    if source_time and market != "US":
        for pattern in ("%Y%m%d%H%M%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
            try:
                timestamp = (
                    datetime.strptime(source_time, pattern)
                    .replace(tzinfo=ZoneInfo(TIMEZONES[market]))
                    .astimezone(UTC)
                )
                break
            except ValueError:
                continue
    return {
        "name": parts[1].strip()[:120] or None,
        "provider_exchange": provider_exchange,
        "price": parts[3],
        "prev_close": parts[4],
        "change": format(change, "f"),
        "change_percent": format(percent, ".4f"),
        "source_time_raw": source_time or None,
        "market_timestamp": timestamp,
        "timestamp_timezone_basis": "MARKET_INFERRED" if timestamp else "UNVERIFIED",
    }


def sina_symbol_key(symbol: str) -> str | None:
    """新浪公开行情代码；未验证覆盖的证券返回 None，不猜测。

    北交所（4/8/92 开头）与带点划线的美股代码尚未验证新浪覆盖，明确不映射。
    """
    market, _, ticker = symbol.partition(":")
    if market == "CN" and re.fullmatch(r"[0-9]{6}", ticker):
        if ticker.startswith(("4", "8", "92")):
            return None
        if ticker.startswith(("6", "5")):
            return "sh" + ticker
        if ticker.startswith(("0", "3", "15")):
            return "sz" + ticker
        return None
    if market == "HK" and re.fullmatch(r"0[0-9]{4}", ticker):
        return "rt_hk" + ticker
    if market == "US" and re.fullmatch(r"[A-Z][A-Z0-9]*", ticker):
        return "gb_" + ticker.lower()
    return None


# 新浪三市场字段布局：价格、昨收、名称、日期、时刻、时区。
# 美股 parts[3] 只是未核验语义的更新标记，与腾讯 US 一致只保留原文、不转 UTC。
_SINA_LAYOUT = {
    "CN": (3, 2, 0, 30, 31, "Asia/Shanghai"),
    "HK": (6, 3, 1, 17, 18, "Asia/Hong_Kong"),
    "US": (1, 26, 0, 3, None, None),
}


def parse_sina_record(symbol: str, raw: str) -> dict:
    """解析新浪逗号分隔记录，输出与 parse_record 相同的字段集合。

    CN 昨收 parts[2]、HK 昨收 parts[3]、US 昨收 parts[26] 已与腾讯同标的昨收
    逐项对照；不把美股更新标记当作行情时点，也不为停牌零价编造报价。
    """
    if sina_symbol_key(symbol) is None:
        raise ValueError("新浪源未覆盖该证券代码")
    market = symbol.split(":")[0]
    price_index, previous_index, name_index, date_index, time_index, zone = _SINA_LAYOUT[market]
    parts = raw.split(",")
    needed = max(
        index
        for index in (price_index, previous_index, name_index, date_index, time_index)
        if index is not None
    )
    if len(parts) <= needed:
        raise ValueError("报价记录不完整")
    # 新浪记录内不含证券代码或币种字段，身份由 fetch 的 key 白名单保证（见 sina.py）；
    # CN/HK 再按市场校验日期指纹，防止把其他市场的记录错位解析成行情。
    # 美股时间语义未核验、也不转 UTC，不用它做格式门槛。
    if zone and not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}" if market == "CN" else r"\d{4}/\d{2}/\d{2}",
        parts[date_index].strip(),
    ):
        raise ValueError("供应商记录布局与市场不匹配")
    price_text = parts[price_index].strip()
    previous_text = parts[previous_index].strip()
    price = positive_decimal(price_text)
    previous = positive_decimal(previous_text)
    with localcontext() as context:
        context.prec = 80
        change = price - previous
        percent = (change / previous * 100).quantize(Decimal("0.0001"))
    source_time = (
        f"{parts[date_index].strip()} {parts[time_index].strip()}"
        if time_index is not None
        else parts[date_index].strip()
    )
    timestamp = None
    if zone:
        for pattern in ("%Y%m%d%H%M%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
            try:
                timestamp = (
                    datetime.strptime(source_time, pattern)
                    .replace(tzinfo=ZoneInfo(zone))
                    .astimezone(UTC)
                )
                break
            except ValueError:
                continue
    return {
        "name": parts[name_index].strip()[:120] or None,
        "provider_exchange": infer_exchange(symbol),
        "price": price_text,
        "prev_close": previous_text,
        "change": format(change, "f"),
        "change_percent": format(percent, ".4f"),
        "source_time_raw": source_time or None,
        "market_timestamp": timestamp,
        "timestamp_timezone_basis": "MARKET_INFERRED" if timestamp else "UNVERIFIED",
    }


# 通达信市场号（供应商数据，实测核对：沪 1 / 深 0 / 港股主板 31 / 美股 74）。
# 放在 domain 只作为常量表，不 import 协议包的枚举，避免领域层依赖供应商代码。
TDX_MARKETS = {"SH": 1, "SZ": 0, "HK": 31, "US": 74}


def tdx_symbol_key(symbol: str) -> str | None:
    """通达信供应商代码「市场号:代码」；未验证覆盖的证券返回 None，不猜测。

    北交所（4/8/92 开头）、基金代码与带点划线的美股代码尚未验证通达信覆盖，
    明确不映射——宁可少一个标的，也不要拿错市场号去查出一只同名证券。
    """
    market, _, ticker = symbol.partition(":")
    if market == "CN":
        if not re.fullmatch(r"[0-9]{6}", ticker):
            return None
        # 920xxx 是北交所，虽然以 9 开头但不是沪市，不能按「9 开头归沪」处理。
        if ticker.startswith("920"):
            return None
        if ticker.startswith(("6", "9")):
            return f"{TDX_MARKETS['SH']}:{ticker}"
        if ticker.startswith(("0", "3")):
            return f"{TDX_MARKETS['SZ']}:{ticker}"
        return None
    if market == "HK" and re.fullmatch(r"0[0-9]{4}", ticker):
        return f"{TDX_MARKETS['HK']}:{ticker}"
    if market == "US" and re.fullmatch(r"[A-Z][A-Z0-9]*", ticker):
        return f"{TDX_MARKETS['US']}:{ticker}"
    return None


def parse_tdx_quote(symbol: str, raw: str) -> dict:
    """解析通达信报价记录，输出与 parse_record 相同的字段集合。

    基础设施层已把二进制协议的响应序列化成 JSON（见 infrastructure/tdx_quote.py），
    因为 `raw` 在本项目里表示「供应商原始记录」，而二进制协议没有可读的原始文本。

    **通达信报价不带源端时间戳**（字段里没有时间列），因此 `source_time_raw` 与
    `market_timestamp` 恒为 None，时区基准记 `UNAVAILABLE`。不拿接收时刻冒充来源
    时刻——那会把「不知道」说成「零延迟」。新鲜度仍由缓存接收时间把关。
    """
    provider_symbol(symbol)
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("通达信报价记录不可解析") from exc
    if not isinstance(payload, dict):
        raise ValueError("通达信报价记录结构无效")
    price = positive_decimal(str(payload.get("price") or ""))
    previous = positive_decimal(str(payload.get("prev_close") or ""))
    with localcontext() as context:
        context.prec = 80
        change = price - previous
        percent = (change / previous * 100).quantize(Decimal("0.0001"))
    name = payload.get("name")
    return {
        "name": str(name).strip()[:120] or None if name else None,
        "provider_exchange": None,
        "price": format(price, "f"),
        "prev_close": format(previous, "f"),
        "change": format(change, "f"),
        "change_percent": format(percent, ".4f"),
        "source_time_raw": None,
        "market_timestamp": None,
        "timestamp_timezone_basis": "UNAVAILABLE",
    }


def finnhub_symbol_key(symbol: str) -> str | None:
    """Finnhub 美股代码映射：仅接受 US:*，不覆盖 CN/HK。"""
    market, _, ticker = symbol.partition(":")
    if (
        market == "US"
        and len(ticker) <= 20
        and re.fullmatch(r"[A-Z][A-Z0-9]*(?:[.-][A-Z0-9]+)*", ticker)
    ):
        return ticker
    return None


def positive_json_decimal(value) -> tuple[Decimal, str]:
    """把 JSON 数值字段转成 Decimal 与规范化字符串；非正数一律判无效。

    公开给其他 JSON 型供应商适配器复用（如富途快照），避免各家各写一份精度处理：
    JSON 数字先落到 float 再转字符串会引入精度噪声，这里统一按 `str(value)` 解析。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("价格格式无效")
    raw = str(value).strip()
    try:
        number = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError("价格格式无效") from exc
    if not number.is_finite() or number <= 0:
        raise ValueError("价格必须为正数")
    formatted = format(number.normalize(), "f")
    if "." in formatted:
        formatted = formatted.rstrip("0").rstrip(".")
    return number, formatted


def parse_finnhub_quote(symbol: str, raw: str) -> dict:
    """解析 Finnhub `/api/v1/quote` JSON 字符串。

    Finnhub 响应字段：`c` 当前价、`pc` 昨收、`t` UTC Unix 秒时间戳（无效或不存在标的返回 c=0,t=0）。
    """
    if finnhub_symbol_key(symbol) is None:
        raise ValueError("Finnhub 源仅覆盖美股代码")
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ValueError("Finnhub 报价 JSON 无效") from exc
    if not isinstance(payload, dict):
        raise ValueError("Finnhub 报价结构无效")
    price, price_text = positive_json_decimal(payload.get("c"))
    previous, previous_text = positive_json_decimal(payload.get("pc"))
    with localcontext() as context:
        context.prec = 80
        change = price - previous
        percent = (change / previous * 100).quantize(Decimal("0.0001"))
    raw_ts = payload.get("t")
    timestamp = None
    source_time_raw = None
    if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool) and raw_ts > 0:
        try:
            timestamp = datetime.fromtimestamp(float(raw_ts), tz=UTC)
            source_time_raw = str(int(raw_ts))
        except (OSError, OverflowError, ValueError):
            timestamp = None
    return {
        "name": None,
        "provider_exchange": None,
        "price": price_text,
        "prev_close": previous_text,
        "change": format(change, "f"),
        "change_percent": format(percent, ".4f"),
        "source_time_raw": source_time_raw,
        "market_timestamp": timestamp,
        "timestamp_timezone_basis": "UTC_EXPLICIT" if timestamp else "UNVERIFIED",
    }


def parse_finnhub_trade_update(
    symbol: str,
    price_value,
    trade_ms,
    *,
    existing_prev_close: str | None = None,
    existing_name: str | None = None,
    existing_exchange: str | None = None,
) -> dict:
    """将 Finnhub WebSocket 单笔 trade 消息规整为 QuoteDTO 更新字段。"""
    if finnhub_symbol_key(symbol) is None:
        raise ValueError("Finnhub WS 仅覆盖美股代码")
    price, price_text = positive_json_decimal(price_value)
    prev_close_text = existing_prev_close
    change_text = None
    percent_text = None
    if existing_prev_close:
        try:
            previous = positive_decimal(existing_prev_close)
            with localcontext() as context:
                context.prec = 80
                change = price - previous
                percent = (change / previous * 100).quantize(Decimal("0.0001"))
            change_text = format(change, "f")
            percent_text = format(percent, ".4f")
        except ValueError:
            prev_close_text = None
    timestamp = None
    source_time_raw = None
    if isinstance(trade_ms, (int, float)) and not isinstance(trade_ms, bool) and trade_ms > 0:
        try:
            timestamp = datetime.fromtimestamp(float(trade_ms) / 1000.0, tz=UTC)
            source_time_raw = str(int(trade_ms))
        except (OSError, OverflowError, ValueError):
            timestamp = None
    return {
        "name": existing_name,
        "provider_exchange": existing_exchange,
        "price": price_text,
        "prev_close": prev_close_text,
        "change": change_text,
        "change_percent": percent_text,
        "source_time_raw": source_time_raw,
        "market_timestamp": timestamp,
        "timestamp_timezone_basis": "UTC_EXPLICIT" if timestamp else "UNVERIFIED",
    }

