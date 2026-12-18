"""Bitget 私有只读持仓/账户响应的纯领域解析。

只依据 Bitget v2 合约接口文档与 ccxt 一手字段注释（2026-12 核对）：
- `GET /api/v2/mix/position/all-position`：`{"code":"00000","msg":"success","data":[...]}`
- `GET /api/v2/mix/account/accounts`：同 envelope，`data` 为各保证金币种账户列表

约束：只读、不推断未声明字段语义、不补零、不换算盈亏/保证金口径、不计算衍生指标；
数值一律保留平台原文，缺失字段为 None，非法记录整份拒绝。
"""

import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

POSITION_SIDE = frozenset({"long", "short"})
SYMBOL_PATTERN = re.compile(r"[A-Z0-9\u4e00-\u9fff]{2,40}")


class AccountRecordError(ValueError):
    """供应商原始记录无效；只保留稳定错误码，不携带上游原文。"""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _envelope_data(payload: object) -> list:
    """校验 Bitget 成功响应信封并返回 data 列表。"""
    if not isinstance(payload, dict):
        raise AccountRecordError("INVALID_PROVIDER_RECORD")
    if payload.get("code") != "00000" or payload.get("msg") != "success":
        raise AccountRecordError("INVALID_PROVIDER_RECORD")
    data = payload.get("data")
    if not isinstance(data, list):
        raise AccountRecordError("INVALID_PROVIDER_RECORD")
    return data


def _finite_decimal(value: object, *, positive: bool = False, non_negative: bool = False) -> str:
    """校验数值并返回原文字符串；拒绝 NaN/Inf/非数值，不做精度换算。"""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise AccountRecordError("INVALID_PROVIDER_RECORD")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise AccountRecordError("INVALID_PROVIDER_RECORD") from exc
    if not number.is_finite() or (positive and number <= 0) or (non_negative and number < 0):
        raise AccountRecordError("INVALID_PROVIDER_RECORD")
    return str(value)


def _optional_decimal(
    value: object, *, positive: bool = False, non_negative: bool = False
) -> str | None:
    """缺失或空串保持 None；存在时按数值校验并保留原文。"""
    if value is None or value == "":
        return None
    return _finite_decimal(value, positive=positive, non_negative=non_negative)


def _raw_timestamp(value: object) -> str:
    """只校验 13 位毫秒时间戳形态并保留原文；不推断字段语义。"""
    text = str(value)
    if not re.fullmatch(r"[0-9]{13}", text):
        raise AccountRecordError("INVALID_PROVIDER_RECORD")
    return text


def _optional_timestamp(value: object) -> str | None:
    if value is None or value == "":
        return None
    return _raw_timestamp(value)


def _utc_from_ms(raw: str | None) -> datetime | None:
    """源端 13 位毫秒原文 → UTC datetime；只做确定换算。"""
    if raw is None:
        return None
    value = int(raw)
    return datetime.fromtimestamp(value // 1000, tz=UTC).replace(microsecond=(value % 1000) * 1000)


def _optional_text(value: object) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise AccountRecordError("INVALID_PROVIDER_RECORD")
    return value


def parse_bitget_positions(payload: object) -> list[dict]:
    """解析 `v2/mix/position/all-position`；任一记录字段非法即拒绝整份响应。"""
    data = _envelope_data(payload)
    positions: list[dict] = []
    for record in data:
        if not isinstance(record, dict):
            raise AccountRecordError("INVALID_PROVIDER_RECORD")
        symbol = record.get("symbol")
        if not isinstance(symbol, str) or SYMBOL_PATTERN.fullmatch(symbol) is None:
            raise AccountRecordError("INVALID_PROVIDER_RECORD")
        hold_side = record.get("holdSide")
        if hold_side not in POSITION_SIDE:
            raise AccountRecordError("INVALID_PROVIDER_RECORD")
        margin_coin = record.get("marginCoin")
        if not isinstance(margin_coin, str) or not margin_coin:
            raise AccountRecordError("INVALID_PROVIDER_RECORD")
        c_time_raw = _optional_timestamp(record.get("cTime"))
        positions.append(
            {
                "symbol": symbol,
                "hold_side": hold_side,
                "margin_coin": margin_coin,
                "total": _finite_decimal(record.get("total"), non_negative=True),
                "available": _optional_decimal(record.get("available"), non_negative=True),
                "locked": _optional_decimal(record.get("locked"), non_negative=True),
                "open_price_avg": _finite_decimal(record.get("openPriceAvg"), positive=True),
                "mark_price": _finite_decimal(record.get("markPrice"), positive=True),
                "unrealized_pl": _finite_decimal(record.get("unrealizedPL")),
                "leverage": _finite_decimal(record.get("leverage"), positive=True),
                "margin_size": _optional_decimal(record.get("marginSize"), non_negative=True),
                "achieved_profits": _optional_decimal(record.get("achievedProfits")),
                "liquidation_price": _optional_decimal(
                    record.get("liquidationPrice"), non_negative=True
                ),
                "margin_mode": _optional_text(record.get("marginMode")),
                "pos_mode": _optional_text(record.get("posMode")),
                "margin_ratio": _optional_decimal(record.get("marginRatio"), non_negative=True),
                "c_time_raw": c_time_raw,
                "open_time_utc": _utc_from_ms(c_time_raw),
                "u_time_raw": _optional_timestamp(record.get("uTime")),
            }
        )
    return positions


def parse_bitget_accounts(payload: object) -> dict | None:
    """解析 `v2/mix/account/accounts` 中的 USDT 保证金账户摘要；无 USDT 行返回 None。"""
    data = _envelope_data(payload)
    for record in data:
        if not isinstance(record, dict):
            raise AccountRecordError("INVALID_PROVIDER_RECORD")
        if record.get("marginCoin") != "USDT":
            continue
        return {
            "margin_coin": "USDT",
            "account_equity": _finite_decimal(
                record.get("accountEquity"), non_negative=True
            ),
            "available": _finite_decimal(record.get("available"), non_negative=True),
            "unrealized_pl": _optional_decimal(record.get("unrealizedPL")),
            "crossed_risk_rate": _optional_decimal(
                record.get("crossedRiskRate"), non_negative=True
            ),
            "usdt_equity": _optional_decimal(record.get("usdtEquity"), non_negative=True),
            "max_transfer_out": _optional_decimal(
                record.get("maxTransferOut"), non_negative=True
            ),
        }
    return None


def _uta_data(payload: object) -> dict:
    """UTA v3 响应：envelope 的 data 为对象，而不是数组。"""
    if not isinstance(payload, dict):
        raise AccountRecordError("INVALID_PROVIDER_RECORD")
    if payload.get("code") != "00000" or payload.get("msg") != "success":
        raise AccountRecordError("INVALID_PROVIDER_RECORD")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise AccountRecordError("INVALID_PROVIDER_RECORD")
    return data


def parse_bitget_uta_positions(payload: object) -> list[dict]:
    """解析统一交易账户 `v3/position/current-position` 的 `data.list`。"""
    data = _uta_data(payload)
    records = data.get("list")
    if not isinstance(records, list):
        raise AccountRecordError("INVALID_PROVIDER_RECORD")
    positions: list[dict] = []
    for record in records:
        if not isinstance(record, dict):
            raise AccountRecordError("INVALID_PROVIDER_RECORD")
        symbol = record.get("symbol")
        if not isinstance(symbol, str) or SYMBOL_PATTERN.fullmatch(symbol) is None:
            raise AccountRecordError("INVALID_PROVIDER_RECORD")
        hold_side = record.get("posSide") or record.get("holdSide")
        if hold_side not in POSITION_SIDE:
            raise AccountRecordError("INVALID_PROVIDER_RECORD")
        margin_coin = record.get("marginCoin")
        if not isinstance(margin_coin, str) or not margin_coin:
            raise AccountRecordError("INVALID_PROVIDER_RECORD")
        c_time_raw = _optional_timestamp(record.get("createdTime") or record.get("cTime"))
        positions.append(
            {
                "symbol": symbol,
                "hold_side": hold_side,
                "margin_coin": margin_coin,
                "total": _finite_decimal(record.get("total"), non_negative=True),
                "available": _optional_decimal(record.get("available"), non_negative=True),
                "locked": _optional_decimal(record.get("frozen"), non_negative=True),
                "open_price_avg": _finite_decimal(record.get("avgPrice"), positive=True),
                "mark_price": _finite_decimal(record.get("markPrice"), positive=True),
                "unrealized_pl": _finite_decimal(record.get("unrealisedPnl")),
                "leverage": _finite_decimal(record.get("leverage"), positive=True),
                "margin_size": None,
                "position_balance": _optional_decimal(
                    record.get("positionBalance"), non_negative=True
                ),
                "achieved_profits": None,
                "liquidation_price": _optional_decimal(
                    record.get("liquidationPrice"), non_negative=True
                ),
                "margin_mode": _optional_text(record.get("marginMode")),
                "pos_mode": _optional_text(record.get("holdMode") or record.get("posMode")),
                "margin_ratio": None,
                "profit_rate": _optional_decimal(record.get("profitRate")),
                "mmr": _optional_decimal(record.get("mmr"), non_negative=True),
                # 平台返回的保本价可能为负数（资金费率/手续费累积），保留有符号原文。
                "break_even_price": _optional_decimal(record.get("breakEvenPrice")),
                "position_status": _optional_text(record.get("positionStatus")),
                "c_time_raw": c_time_raw,
                "open_time_utc": _utc_from_ms(c_time_raw),
                "u_time_raw": _optional_timestamp(
                    record.get("updatedTime") or record.get("uTime")
                ),
            }
        )
    return positions


def parse_bitget_uta_accounts(payload: object) -> dict:
    """解析统一交易账户 `v3/account/assets` 的总权益与 USDT 资产行。"""
    data = _uta_data(payload)
    assets = data.get("assets")
    if not isinstance(assets, list):
        raise AccountRecordError("INVALID_PROVIDER_RECORD")
    usdt_asset = None
    for asset in assets:
        if not isinstance(asset, dict):
            raise AccountRecordError("INVALID_PROVIDER_RECORD")
        if asset.get("coin") == "USDT" and usdt_asset is None:
            usdt_asset = asset
    return {
        "margin_coin": "USDT",
        "account_equity": _finite_decimal(data.get("accountEquity"), non_negative=True),
        "available": (
            _optional_decimal(usdt_asset.get("available"), non_negative=True)
            if usdt_asset is not None
            else None
        ),
        "unrealized_pl": _optional_decimal(data.get("unrealisedPnl")),
        "crossed_risk_rate": None,
        "usdt_equity": _optional_decimal(data.get("usdtEquity"), non_negative=True),
        "max_transfer_out": None,
        "margin_ratio": _optional_decimal(data.get("mgnRatio"), non_negative=True),
        "position_value": _optional_decimal(data.get("positionValue"), non_negative=True),
        "mmr": _optional_decimal(data.get("mmr"), non_negative=True),
        "effective_equity": _optional_decimal(data.get("effEquity"), non_negative=True),
    }
