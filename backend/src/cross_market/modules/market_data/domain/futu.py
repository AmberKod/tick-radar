"""富途 OpenAPI 快照的代码映射与记录解析。

富途统一使用 `{MARKET}.{CODE}`（如 `HK.00700`、`SH.600519`、`US.AAPL`），与本项目
`CN:600519` 的冒号约定不同，映射集中在本模块，调用方不接触富途前缀。

**本模块不声明任何固定延迟。** 快照接口不返回「延迟」字段，是否实时取决于账户行情
权限等级（需另调 `/quote/permissions`），而权限等级又「不能直接推导盘口档数」、
「延时权限也会映射为 NONE」——也就是说等级本身不能反推出秒数。与其猜一个延迟值，
不如如实使用 `update_time`（Unix 毫秒，绝对时刻）：它转成 UTC 后交给既有
`source_time_age` 判定，超阈值自然落 STALE。没有 `update_time` 就记 UNAVAILABLE，
不拿接收时刻冒充来源时刻。
"""

import json
import re
from datetime import UTC, datetime
from decimal import Decimal, localcontext

from cross_market.modules.market_data.domain.quotes import positive_json_decimal


def futu_symbol_key(symbol: str) -> str | None:
    """返回富途代码；未验证覆盖的证券返回 None，不猜测。

    沪深京归属规则与 `quotes.provider_symbol` 保持一致（6/5 沪、0/3/15 深、4/8/92 京），
    避免同一标的在不同源里被分到不同交易所。港股沿用 `HK:0xxxx` 五位码口径；
    美股接受带点划线的代码，但**指数**（富途写作 `US..SPX` 双点）不映射——本项目
    的证券主数据只登记正股与 ETF。
    """
    market, _, ticker = symbol.partition(":")
    if market == "CN":
        if not re.fullmatch(r"[0-9]{6}", ticker):
            return None
        if ticker.startswith(("6", "5")):
            return f"SH.{ticker}"
        if ticker.startswith(("0", "3", "15")):
            return f"SZ.{ticker}"
        if ticker.startswith(("4", "8", "92")):
            return f"BJ.{ticker}"
        return None
    if market == "HK" and re.fullmatch(r"0[0-9]{4}", ticker):
        return f"HK.{ticker}"
    if (
        market == "US"
        and len(ticker) <= 20
        and re.fullmatch(r"[A-Z][A-Z0-9]*(?:[.-][A-Z0-9]+)*", ticker)
    ):
        return f"US.{ticker}"
    return None


def futu_exchange(code: str) -> str | None:
    """由富途代码前缀推出交易所；美股无法区分 NASDAQ/NYSE/AMEX，返回 None。"""
    return {"SH": "SSE", "SZ": "SZSE", "BJ": "BSE", "HK": "HKEX"}.get(code.partition(".")[0])


def parse_futu_snapshot(symbol: str, raw: str) -> dict:
    """解析单条富途快照，输出与 `quotes.parse_record` 相同的字段集合。

    `raw` 是 `snapshot_list` 里的一条记录序列化成的 JSON——本项目里 `raw` 表示
    「供应商原始记录」，而快照是结构化 JSON，适配器按条切分后再交给本函数。

    价格取 `last_price`，昨收取 `prev_close_price`，两者都必须为正：未开盘或无数据
    时为 0，此时判无效，由上层按标的降级，而不是拿 0 去算一个 -100% 的涨跌幅。
    名称优先简体 `sc_name`，缺失时退回 `name`。
    """
    code = futu_symbol_key(symbol)
    if code is None:
        raise ValueError("富途源未覆盖该证券代码")
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("富途快照记录不可解析") from exc
    if not isinstance(payload, dict):
        raise ValueError("富途快照记录结构无效")
    if payload.get("code") != code:
        raise ValueError("富途快照标的代码不匹配")
    price, price_text = positive_json_decimal(payload.get("last_price"))
    previous, previous_text = positive_json_decimal(payload.get("prev_close_price"))
    with localcontext() as context:
        context.prec = 80
        change = price - previous
        percent = (change / previous * 100).quantize(Decimal("0.0001"))
    timestamp, source_time_raw = _snapshot_time(payload.get("update_time"))
    name = payload.get("sc_name") or payload.get("name")
    return {
        "name": str(name).strip()[:120] or None if name else None,
        "provider_exchange": futu_exchange(code),
        "price": price_text,
        "prev_close": previous_text,
        "change": format(change, "f"),
        "change_percent": format(percent, ".4f"),
        "source_time_raw": source_time_raw,
        "market_timestamp": timestamp,
        "timestamp_timezone_basis": "UTC_EXPLICIT" if timestamp else "UNAVAILABLE",
    }


def _snapshot_time(value) -> tuple[datetime | None, str | None]:
    """`update_time` 是 Unix 毫秒；0 表示无数据，与「解析失败」区分开。"""
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        return None, None
    try:
        return datetime.fromtimestamp(value / 1000.0, tz=UTC), str(value)
    except (OSError, OverflowError, ValueError):
        return None, None
