"""uSMART SG OpenAPI 快照的代码映射与记录解析。

代码口径为「小写市场前缀 + 原始代码」：`hk00700`、`sz000001`、`usAAPL`，
与项目 `CN:000001` 的冒号约定不同，映射集中在本模块。

**沪市（sh）暂不映射。** 2026-12-15 开盘并行实测中，uSMART 的 `sh600519` 的
`latestTime` 与成交量全程停在前一交易日收盘，而深市与港股正常推进；在平台给出
说明前，不把沪市标的交给该源，避免用一个「看似有报价、实际停更」的源兜底。

时间字段 `latestTime` 是 17 位交易所本地时间（`YYYYMMDDHHMMSS` + 3 位毫秒）。
CN/HK 按交易所时区推定后交给既有 `source_time_age` 判定；美股沿用现有口径记为
`MARKET_INFERRED`，不冒充 UTC 明确时间。**本模块不声明固定延迟。**
"""

import json
import re
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from zoneinfo import ZoneInfo

from cross_market.modules.market_data.domain.quotes import positive_json_decimal

_MARKET_ZONES = {
    "sh": ZoneInfo("Asia/Shanghai"),
    "sz": ZoneInfo("Asia/Shanghai"),
    "hk": ZoneInfo("Asia/Hong_Kong"),
    "us": ZoneInfo("America/New_York"),
}


def usmart_symbol_key(symbol: str) -> str | None:
    """返回 uSMART 代码；未验证覆盖的证券返回 None，不猜测。"""
    market, _, ticker = symbol.partition(":")
    if market == "CN" and re.fullmatch(r"[0-9]{6}", ticker):
        # 仅深市（0/3/15）；沪市 6/5 因实测停更暂不接入，北交所未验证覆盖。
        if ticker.startswith(("0", "3", "15")):
            return f"sz{ticker}"
        return None
    if market == "HK" and re.fullmatch(r"0[0-9]{4}", ticker):
        return f"hk{ticker}"
    # 带点划线的美股代码未验证覆盖，不映射。
    if market == "US" and re.fullmatch(r"[A-Z][A-Z0-9]*", ticker):
        return f"us{ticker}"
    return None


def usmart_exchange(code: str) -> str | None:
    """由 uSMART 代码前缀推出交易所；美股无法区分 NASDAQ/NYSE/AMEX，返回 None。"""
    prefix = code[:2]
    if prefix == "sz":
        return "SZSE"
    if prefix == "hk":
        return "HKEX"
    return None


def parse_usmart_snapshot(symbol: str, raw: str) -> dict:
    """解析单条 uSMART 实时快照，输出与 `quotes.parse_record` 相同的字段集合。

    `latestPrice` 与 `preClose` 必须为正：未开盘或无数据时为 0，此时判无效，由上层
    按标的降级，而不是拿 0 去算一个 -100% 的涨跌幅。uSMART 快照不返回证券名称，
    保留 None，由调用方在降级时沿用缓存里已有的名称。
    """
    code = usmart_symbol_key(symbol)
    if code is None:
        raise ValueError("uSMART 源未覆盖该证券代码")
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("uSMART 快照记录不可解析") from exc
    if not isinstance(payload, dict):
        raise ValueError("uSMART 快照记录结构无效")
    if f"{payload.get('market')}{payload.get('symbol')}" != code:
        raise ValueError("uSMART 快照标的代码不匹配")
    price, price_text = positive_json_decimal(payload.get("latestPrice"))
    previous, previous_text = positive_json_decimal(payload.get("preClose"))
    with localcontext() as context:
        context.prec = 80
        change = price - previous
        percent = (change / previous * 100).quantize(Decimal("0.0001"))
    timestamp, source_time_raw = _snapshot_time(payload.get("latestTime"), code[:2])
    name = payload.get("name")
    return {
        "name": str(name).strip()[:120] or None if name else None,
        "provider_exchange": usmart_exchange(code),
        "price": price_text,
        "prev_close": previous_text,
        "change": format(change, "f"),
        "change_percent": format(percent, ".4f"),
        "source_time_raw": source_time_raw,
        "market_timestamp": timestamp,
        "timestamp_timezone_basis": "MARKET_INFERRED" if timestamp else "UNAVAILABLE",
    }


def _snapshot_time(value, market: str) -> tuple[datetime | None, str | None]:
    """`latestTime` 形如 20261217160910000：前 14 位为交易所本地时间，后 3 位毫秒。"""
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        return None, None
    text = str(value)
    if len(text) < 14:
        return None, None
    try:
        naive = datetime.strptime(text[:14], "%Y%m%d%H%M%S")
    except ValueError:
        return None, None
    zone = _MARKET_ZONES.get(market)
    if zone is None:
        return None, None
    return naive.replace(tzinfo=zone).astimezone(UTC), text
