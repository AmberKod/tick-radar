"""加密平台股票类标的报价的纯领域解析。

只依据 2026-11-25 一手接口响应（见 ADR-023「接口实测」）定义字段与校验：
- 币安 `fapi/v1/ticker/price`：`{"price","symbol","time"}`；
  `24hr`/`fundingRate` 被 Eligibility 地域限制拒绝。
- Bitget `v2/mix/market/ticker`：`{"code","msg","data":[{...}]}`，字段见 BITGET_TICKER_FIELDS。

约束：不推断时间语义、不换算涨跌幅/资金费率口径、不转 UTC、不猜时区、不跨场所拼接字段。
本机 httpx 采集链路未验收；本模块不发起网络请求，只做解析与校验。
"""

import re
from decimal import Decimal, InvalidOperation

CX_SYMBOL = re.compile(r"CX:(BINANCE|BITGET):(PERP|SPOT):([A-Z0-9\u4e00-\u9fff]{2,40})")

# 端点级分流：现有三市场走 market_data，CX 走本模块；不共用 DTO 与缓存。
VENUES = ("BINANCE", "BITGET")

# 按场所声明字段可用性，来自一手实测，不代表平台永久能力。
AVAILABLE = "AVAILABLE"
LOCATION_RESTRICTED = "LOCATION_RESTRICTED"
NOT_PROVIDED = "NOT_PROVIDED_BY_SOURCE"

BINANCE_PERP_FIELDS: dict[str, str] = {
    "price": AVAILABLE,
    "source_time_raw": AVAILABLE,
    "change_24h_raw": LOCATION_RESTRICTED,
    "funding_rate_raw": LOCATION_RESTRICTED,
    "index_price": LOCATION_RESTRICTED,
    "mark_price": LOCATION_RESTRICTED,
    "high_24h": LOCATION_RESTRICTED,
    "low_24h": LOCATION_RESTRICTED,
}

BITGET_PERP_FIELDS: dict[str, str] = {
    "price": AVAILABLE,
    "source_time_raw": AVAILABLE,
    "change_24h_raw": AVAILABLE,
    "funding_rate_raw": AVAILABLE,
    "index_price": AVAILABLE,
    "mark_price": AVAILABLE,
    "high_24h": AVAILABLE,
    "low_24h": AVAILABLE,
}

# 代币化现货（bStocks/rToken）的挂牌位置与符号形态未经实测，禁止猜测端点。
SPOT_FIELDS: dict[str, str] = {key: NOT_PROVIDED for key in BITGET_PERP_FIELDS}

ELIGIBILITY_MARKERS = ("restricted location", "'b. Eligibility'")

DISCLOSURE = (
    "加密平台公开接口标的，非真实股票；无股权、无投票权，永续合约无股息；"
    "美元数值报价、USDT 保证金与结算；7×24 交易，价格可能显著偏离正股；"
    "含杠杆与资金费率（永续）或发行方/托管方信用风险（代币化现货）。"
    "未核实展示/缓存授权，仅供观察。"
)


class ExchangeRecordError(ValueError):
    """供应商原始记录无效；只保留稳定错误码，不携带上游原文。"""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def parse_cx_symbol(symbol: str) -> tuple[str, str, str]:
    """解析 CX 四段式标的；非法格式抛 ValueError，不猜测场所或产品。"""
    match = CX_SYMBOL.fullmatch(symbol)
    if match is None:
        raise ValueError("不支持的加密平台标的代码")
    venue, product, venue_symbol = match.groups()
    return venue, product, venue_symbol


def field_availability(venue: str, product: str) -> dict[str, str]:
    """返回该场所/产品的字段可用性矩阵；未核验产品一律 NOT_PROVIDED。"""
    if product == "SPOT":
        return dict(SPOT_FIELDS)
    return dict(BINANCE_PERP_FIELDS if venue == "BINANCE" else BITGET_PERP_FIELDS)


def is_location_restricted(payload: dict) -> bool:
    """识别币安 Eligibility 地域限制响应（`code=0` 但 msg 为拒绝文案）。"""
    msg = payload.get("msg")
    if not isinstance(msg, str):
        return False
    lowered = msg.lower()
    return all(marker.lower() in lowered for marker in ELIGIBILITY_MARKERS)


def _finite_decimal(value: object, field: str, *, positive: bool) -> str:
    """校验数值并返回原文字符串；拒绝 NaN/Inf/非数值，不做精度换算。"""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise ExchangeRecordError("INVALID_PROVIDER_RECORD")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ExchangeRecordError("INVALID_PROVIDER_RECORD") from exc
    if not number.is_finite() or (positive and number <= 0):
        raise ExchangeRecordError("INVALID_PROVIDER_RECORD")
    return str(value)


def _raw_timestamp(value: object) -> str:
    """只校验毫秒时间戳形态并保留原文；不转 UTC、不推断是服务器时间还是成交时间。"""
    text = str(value)
    if not re.fullmatch(r"[0-9]{13}", text):
        raise ExchangeRecordError("INVALID_PROVIDER_RECORD")
    return text


def parse_binance_ticker_price(venue_symbol: str, payload: dict) -> dict:
    """解析币安 ticker/price 单标的响应；地域限制或无记录单独标记。"""
    if is_location_restricted(payload):
        raise ExchangeRecordError("LOCATION_RESTRICTED")
    if payload.get("symbol") != venue_symbol:
        raise ExchangeRecordError("INVALID_PROVIDER_RECORD")
    price = _finite_decimal(payload.get("price"), "price", positive=True)
    source_time = _raw_timestamp(payload.get("time"))
    return {
        "price": price,
        "source_time_raw": source_time,
        "source_time_field": "time",
        # 币安其余字段在当前出口被地域限制拒绝，保持 None 且由矩阵说明原因。
        "change_24h_raw": None,
        "funding_rate_raw": None,
        "index_price": None,
        "mark_price": None,
        "high_24h": None,
        "low_24h": None,
    }


BITGET_TICKER_FIELDS = {
    "lastPr": "price",
    "ts": "source_time_raw",
    "change24h": "change_24h_raw",
    "fundingRate": "funding_rate_raw",
    "indexPrice": "index_price",
    "markPrice": "mark_price",
    "high24h": "high_24h",
    "low24h": "low_24h",
}


def parse_bitget_ticker(venue_symbol: str, payload: dict) -> dict:
    """解析 Bitget mix ticker 响应；code 非 success、多条/串记录一律拒绝。"""
    if is_location_restricted(payload):
        raise ExchangeRecordError("LOCATION_RESTRICTED")
    if payload.get("code") != "00000" or payload.get("msg") != "success":
        raise ExchangeRecordError("INVALID_PROVIDER_RECORD")
    data = payload.get("data")
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
        raise ExchangeRecordError("INVALID_PROVIDER_RECORD")
    record = data[0]
    if record.get("symbol") != venue_symbol:
        raise ExchangeRecordError("INVALID_PROVIDER_RECORD")
    result: dict[str, str | None] = {
        "source_time_field": "ts",
    }
    for raw_key, target in BITGET_TICKER_FIELDS.items():
        value = record.get(raw_key)
        if value is None or value == "":
            # 缺失字段保持 None，不补零、不借用其它场所的值。
            result[target] = None
            continue
        if target == "source_time_raw":
            result[target] = _raw_timestamp(value)
        elif target in {"price", "index_price", "mark_price", "high_24h", "low_24h"}:
            result[target] = _finite_decimal(value, target, positive=True)
        else:
            # change24h / fundingRate 允许负值或零，原文保留，口径未核验。
            result[target] = _finite_decimal(value, target, positive=False)
    if result.get("price") is None:
        raise ExchangeRecordError("INVALID_PROVIDER_RECORD")
    return result


def parse_bitget_ws_ticker(venue_symbol: str, record: dict) -> dict:
    """解析 Bitget v2 public WS `ticker` 频道单条推送记录（与 REST 保持同字段口径）。"""
    if not isinstance(record, dict):
        raise ExchangeRecordError("INVALID_PROVIDER_RECORD")
    inst_id = record.get("instId") or record.get("symbol")
    if inst_id != venue_symbol:
        raise ExchangeRecordError("INVALID_PROVIDER_RECORD")
    result: dict[str, str | None] = {
        "source_time_field": "ts",
    }
    for raw_key, target in BITGET_TICKER_FIELDS.items():
        value = record.get(raw_key)
        if value is None or value == "":
            result[target] = None
            continue
        if target == "source_time_raw":
            result[target] = _raw_timestamp(value)
        elif target in {"price", "index_price", "mark_price", "high_24h", "low_24h"}:
            result[target] = _finite_decimal(value, target, positive=True)
        else:
            result[target] = _finite_decimal(value, target, positive=False)
    if result.get("price") is None:
        raise ExchangeRecordError("INVALID_PROVIDER_RECORD")
    return result
