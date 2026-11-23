"""逐证券日终前置核对；不冻结价格、不写业务事实、不承诺最终收盘。"""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from zoneinfo import ZoneInfo

from cross_market.modules.market_data.application.symbols import resolve_exchange
from cross_market.modules.portfolio.application.close_schemas import ClosePreviewResponse
from cross_market.shared.exceptions import AppError

CURRENCIES = {"CN": "CNY", "HK": "HKD", "US": "USD"}
WARNINGS = [
    "只核对常规交易会话及供应商未复权日线条目，不生成正式日终快照。",
    "来源最终性、公司行为、价格存储许可和组合日终核算条件仍未完成。",
]


async def preview_close(body, calendar, history_service, *, business_cutoff=None):
    checked_at = datetime.now(UTC)
    try:
        exchange = resolve_exchange(body.symbol, body.exchange)
    except ValueError as error:
        raise AppError(422, "CLOSE_IDENTITY_INVALID", "证券代码与交易所无效或不匹配") from error
    if (
        not datetime(1900, 1, 1).date()
        <= body.valuation_date
        <= checked_at.astimezone(ZoneInfo("Asia/Shanghai")).date()
    ):
        raise AppError(422, "CLOSE_DATE_INVALID", "估值日期须在1900年至当前北京时间日期之间")
    market = body.symbol.split(":")[0]
    warnings = list(WARNINGS)
    if market == "US":
        warnings.append("美股交易所由用户指定，本预检未独立核实该证券在指定交易所的上市身份。")
    common = dict(
        symbol=body.symbol,
        exchange=exchange,
        valuation_date=body.valuation_date,
        currency=CURRENCIES[market],
        checked_at=checked_at,
        calendar_basis="UNAVAILABLE",
        calendar_version="UNAVAILABLE",
        warnings=warnings,
    )
    try:
        session = calendar.get_session(exchange, body.valuation_date, checked_at)
    except Exception:
        return ClosePreviewResponse(
            **common,
            status="CALENDAR_UNKNOWN",
            reason="日历暂不可用，未查询价格",
        )
    common.update(
        price_date=session.session_date,
        carried_forward=session.carried_forward,
        session_open=session.session_open,
        session_close=session.session_close,
        calendar_basis=str(session.basis),
        calendar_version=session.calendar_version,
        warnings=list(dict.fromkeys(warnings + session.warnings)),
    )
    if session.status != "KNOWN" or session.session_close is None or session.session_date is None:
        return ClosePreviewResponse(
            **common,
            status="CALENDAR_UNKNOWN",
            reason="日期或最近有效会话不在已验证日历内",
        )
    if (
        session.exchange != exchange
        or session.requested_date != body.valuation_date
        or session.market != market
        or session.session_date > body.valuation_date
    ):
        return ClosePreviewResponse(
            **common,
            status="CALENDAR_UNKNOWN",
            reason="日历返回的市场、日期或交易所不匹配",
        )
    # 盘前与盘后均可能 OUTSIDE_REGULAR_SESSION；只比较真实收市时刻。
    effective_cutoff = min(checked_at, business_cutoff) if business_cutoff else checked_at
    if effective_cutoff < session.session_close:
        return ClosePreviewResponse(
            **common,
            status="WAITING_CLOSE",
            reason=(
                "目标会话收市晚于账本业务截止，未请求未来收盘价"
                if business_cutoff
                else "目标交易会话尚未收市，未请求历史价格"
            ),
        )
    local_today = checked_at.astimezone(ZoneInfo(session.timezone)).date()
    if session.session_date >= local_today:
        return ClosePreviewResponse(
            **common,
            status="HISTORY_DATE_UNAVAILABLE",
            reason="历史服务仅开放当地今天之前的日线，目标会话条目尚未开放",
        )
    try:
        result = await history_service.get_history(
            body.symbol,
            1,
            "raw",
            end=session.session_date,
        )
    except AppError as error:
        if error.code == "HISTORY_END_NOT_AVAILABLE":
            return ClosePreviewResponse(
                **common,
                status="HISTORY_DATE_UNAVAILABLE",
                reason="目标日期日线暂未开放",
            )
        return ClosePreviewResponse(
            **common,
            status="SOURCE_UNAVAILABLE",
            reason="目标日期历史来源暂不可用",
        )
    except Exception:
        return ClosePreviewResponse(
            **common,
            status="SOURCE_UNAVAILABLE",
            reason="目标日期历史来源暂不可用",
        )
    if (
        result.symbol != body.symbol
        or result.currency != CURRENCIES[market]
        or result.market != market
        or result.adjustment != "raw"
        or result.period != "day"
    ):
        return ClosePreviewResponse(
            **common,
            status="SOURCE_UNAVAILABLE",
            reason="历史响应的证券或价格口径不匹配",
        )
    metadata = dict(source=result.source, source_checked_at=result.checked_at)
    matching = [bar for bar in result.bars if bar.date == session.session_date]
    if len(matching) != 1 or any(bar.date > session.session_date for bar in result.bars):
        return ClosePreviewResponse(
            **common,
            **metadata,
            status="PRICE_MISSING",
            reason="未取得目标会话唯一收盘条目，不沿用任意更早价格",
        )
    bar = matching[0]
    try:
        close = Decimal(bar.close)
        if not close.is_finite() or close <= 0:
            raise InvalidOperation
    except (InvalidOperation, ValueError, TypeError):
        return ClosePreviewResponse(
            **common,
            **metadata,
            status="PRICE_MISSING",
            reason="收盘条目含无效价格",
        )
    source_time = result.checked_at
    if (
        source_time.tzinfo is None
        or source_time.utcoffset() is None
        or source_time > datetime.now(UTC) + timedelta(seconds=5)
    ):
        return ClosePreviewResponse(
            **common,
            status="SOURCE_UNAVAILABLE",
            reason="来源核对时间缺少时区或异常超前",
        )
    evidence = {
        "symbol": body.symbol,
        "exchange": exchange,
        "session": session.model_dump(mode="json"),
        "source": result.source,
        "adjustment": result.adjustment,
        "bar": bar.model_dump(mode="json"),
        "source_checked_at": source_time.isoformat(),
    }
    digest = sha256(
        json.dumps(
            evidence,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode()
    ).hexdigest()
    common["warnings"] = list(dict.fromkeys(common["warnings"] + result.warnings))
    return ClosePreviewResponse(
        **common,
        **metadata,
        status="CLOSE_OBSERVED",
        close=bar.close,
        reason="已观察到目标会话收盘条目；来源最终性未经独立确认",
        input_sha256=digest,
    )
