"""按历史收盘价补录观察快照：只追加在该币种最新快照之后，不做历史汇率换算。

为什么要这个：建仓当天没有净值点，TWR/回撤/归因全部只能报「数据不足」，用户得干等
一天。补录用**目标交易日的收盘价**加上**当日账本重放**估值，让净值序列当天就能起步。

口径写死四条：
1. 只支持「全部账户币种 == 基准币」——跨币种要历史汇率，本批不做，直接 422；
2. 价格只取目标日**当天**的不复权收盘，取不到就整批拒绝，不沿用更早价格；
3. 补录时点必须**晚于该币种最新快照**，否则会打乱已有区间收益的比较链；
4. 快照标 `HISTORICAL_CLOSE_BACKFILL` 并附口径警告，不冒充正式日终核算。
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select

from cross_market.modules.market_data.application.schemas import QuoteDTO, QuotesResponse
from cross_market.modules.portfolio.application import accounts, consolidated, snapshots
from cross_market.modules.portfolio.application.as_of import get_as_of
from cross_market.modules.portfolio.application.as_of_schemas import AsOfRequest
from cross_market.modules.portfolio.application.fx_schemas import FxLatestResponse
from cross_market.modules.portfolio.application.schemas import utc
from cross_market.modules.portfolio.application.snapshot_schemas import (
    ObservationSnapshot,
    SnapshotBackfillCreate,
)
from cross_market.modules.portfolio.infrastructure.snapshot_models import ObservationSnapshotRow
from cross_market.modules.portfolio.infrastructure.snapshot_repository import lock_snapshot_writes
from cross_market.modules.securities.application.service import get_securities
from cross_market.shared.exceptions import AppError

MARKET_OF_CURRENCY = {"CNY": "CN", "HKD": "HK", "USD": "US"}
ZONE_OF_MARKET = {"CN": "Asia/Shanghai", "HK": "Asia/Hong_Kong", "US": "America/New_York"}
# 同一市场内各交易所常规时段一致，取一个代表交易所问日历即可。
REPRESENTATIVE_EXCHANGE = {"CN": "SSE", "HK": "HKEX", "US": "NASDAQ"}

BACKFILL_WARNINGS = (
    "历史补录：按目标交易日收盘价与当日账本重放估值，不是正式日终核算，也不代表当时已知信息",
    "价格为该日不复权收盘，只用于当日点估值；缺当日收盘的标的不估值、不沿用更早价格",
    "历史补录不做历史汇率换算，仅支持全部账户与基准币一致",
)


def _session(calendar, market: str, trade_date: date, now: datetime):
    try:
        return calendar.get_session(REPRESENTATIVE_EXCHANGE[market], trade_date, now)
    except Exception as exc:
        raise AppError(422, "SNAPSHOT_BACKFILL_CALENDAR_UNKNOWN", "交易日历暂不可用") from exc


def _close_time(calendar, market: str, trade_date: date, now: datetime) -> datetime:
    session = _session(calendar, market, trade_date, now)
    if (
        session.status != "KNOWN"
        or session.session_date != trade_date
        or session.session_close is None
        or session.carried_forward
    ):
        raise AppError(
            422,
            "SNAPSHOT_BACKFILL_NOT_TRADING_DAY",
            f"{trade_date} 不是已验证的交易日，或该日收盘时刻不可得",
        )
    return utc(session.session_close)


async def _summaries(session, owners, cutoff: datetime):
    """按目标收盘时点重放每个账户；账户在该时点尚未录入则跳过（当时本就没有持仓）。"""
    result = []
    for owner in owners:
        answer = await get_as_of(
            session,
            owner.id,
            AsOfRequest(cutoff=cutoff, view="RESTATED"),
            ignore_creation_time=True,
        )
        result.append(answer.summary)
    return result


async def _closes(session, summaries, trade_date: date, close_time: datetime, history_service):
    held = [
        position
        for summary in summaries
        for position in summary.positions
        if Decimal(position.quantity) > 0
    ]
    securities = await get_securities(session, [item.security_id for item in held])
    quotes = []
    missing = []
    for position in held:
        security = securities.get(position.security_id)
        if security is None:
            missing.append(position.symbol)
            continue
        try:
            data = await history_service.get_history(
                security.symbol, 1, "raw", end=trade_date
            )
        except AppError as error:
            if error.code in {"HISTORY_UNAVAILABLE", "HISTORY_BUSY"}:
                raise
            missing.append(security.symbol)
            continue
        bar = next((item for item in data.bars if item.date == trade_date), None)
        try:
            close = Decimal(bar.close) if bar is not None else None
        except (ArithmeticError, ValueError):
            close = None
        if close is None or not close.is_finite() or close <= 0:
            missing.append(security.symbol)
            continue
        quotes.append(
            QuoteDTO(
                symbol=security.symbol,
                name=security.name,
                market=security.market,
                currency=security.currency,
                provider_symbol=security.symbol,
                provider_exchange=security.exchange,
                price=bar.close,
                market_timestamp=close_time,
                received_at=close_time,
                # 该日已收市，价格是收盘价而非实时报价。
                quality_status="MARKET_CLOSED",
                market_status="MARKET_CLOSED",
                market_state="CLOSED",
                warnings=[f"{security.symbol}：使用 {trade_date} 不复权收盘价补录"],
            )
        )
    if missing:
        raise AppError(
            422,
            "SNAPSHOT_BACKFILL_PRICE_MISSING",
            f"以下标的在 {trade_date} 没有可用的当日收盘价：{'、'.join(sorted(missing))}",
        )
    return quotes


async def backfill_snapshot(
    session, body: SnapshotBackfillCreate, calendar, history_service
) -> ObservationSnapshot:
    await lock_snapshot_writes(session)
    digest = snapshots.request_hash(body.model_dump(mode="json"))
    existing = await session.scalar(
        select(ObservationSnapshotRow).where(ObservationSnapshotRow.request_id == body.request_id)
    )
    if existing is not None:
        if existing.request_hash != digest:
            raise AppError(409, "IDEMPOTENCY_CONFLICT", "请求标识已用于不同的历史补录请求")
        return snapshots.decode_snapshot(existing)

    market = MARKET_OF_CURRENCY[body.base_currency]
    owners = (await accounts.list_accounts(session))["items"]
    if not owners:
        raise AppError(422, "SNAPSHOT_BACKFILL_NO_ACCOUNT", "没有可估值的账户")
    foreign = [owner.name for owner in owners if owner.currency != body.base_currency]
    if foreign:
        raise AppError(
            422,
            "SNAPSHOT_BACKFILL_FX_UNSUPPORTED",
            f"历史补录不做历史汇率换算；账户「{'、'.join(foreign)}」币种与基准币不同",
        )
    now = datetime.now(UTC)
    local_today = now.astimezone(ZoneInfo(ZONE_OF_MARKET[market])).date()
    if body.trade_date > local_today - timedelta(days=1):
        raise AppError(
            422,
            "SNAPSHOT_BACKFILL_DATE_UNAVAILABLE",
            "历史日线只开放当地今天之前的日期，请选择已收市的交易日",
        )
    close_time = _close_time(calendar, market, body.trade_date, now)
    latest = await snapshots.latest_row(session, body.base_currency)
    if latest is not None and utc(latest.generated_at) >= close_time:
        raise AppError(
            409,
            "SNAPSHOT_BACKFILL_NOT_LATEST",
            "补录时点必须晚于该币种最新一条快照，否则会打乱已有区间收益的比较链",
        )
    native = await _summaries(session, owners, close_time)
    if not native:
        raise AppError(422, "SNAPSHOT_BACKFILL_NO_ACCOUNT", "目标时点没有任何已录入账户")
    quotes = await _closes(session, native, body.trade_date, close_time, history_service)
    valuation = await consolidated.value_portfolio(
        session,
        None,
        body.base_currency,
        native_summaries=native,
        checked_at=close_time,
        supplied_snapshot=QuotesResponse(quotes=quotes, checked_at=close_time),
    )
    # 顶层汇率块显式声明未参与：补录不做历史汇率，避免把今天的参考率挂在历史时点上。
    valuation = valuation.model_copy(
        update={
            "fx": FxLatestResponse(
                batch=None,
                checked_at=close_time,
                age_days=None,
                status="UNAVAILABLE",
                warnings=["历史补录不重算历史汇率；本批仅支持全部账户与基准币一致"],
            ),
            "warnings": list(dict.fromkeys([*valuation.warnings, *BACKFILL_WARNINGS])),
        }
    )
    return await snapshots.record_snapshot(
        session,
        request_id=body.request_id,
        request_hash=digest,
        base_currency=body.base_currency,
        valuation=valuation,
        note=body.note,
        kind="HISTORICAL_CLOSE_BACKFILL",
        warnings=BACKFILL_WARNINGS,
    )


MAX_CANDIDATE_LOOKBACK_DAYS = 40
MAX_CANDIDATES = 10


async def backfill_candidates(
    session, base_currency: str, calendar, limit: int = 5
) -> dict:
    """最近若干个已收市交易日（新的在前），并标出哪些已被最新快照覆盖。"""
    if not 1 <= limit <= MAX_CANDIDATES:
        raise AppError(422, "SNAPSHOT_BACKFILL_LIMIT_INVALID", f"候选交易日最多{MAX_CANDIDATES}个")
    market = MARKET_OF_CURRENCY[base_currency]
    now = datetime.now(UTC)
    latest = await snapshots.latest_row(session, base_currency)
    latest_at = utc(latest.generated_at) if latest is not None else None
    items = []
    day = now.astimezone(ZoneInfo(ZONE_OF_MARKET[market])).date() - timedelta(days=1)
    for _ in range(MAX_CANDIDATE_LOOKBACK_DAYS):
        if len(items) >= limit:
            break
        try:
            session_row = _session(calendar, market, day, now)
        except AppError:
            break
        close = session_row.session_close
        usable = (
            session_row.status == "KNOWN"
            and session_row.session_date == day
            and close is not None
            and not session_row.carried_forward
        )
        if usable:
            close_at = utc(close)
            if close_at <= now:
                items.append(
                    {
                        "trade_date": day,
                        "close_at": close_at,
                        "already_covered": latest_at is not None and latest_at >= close_at,
                    }
                )
        day -= timedelta(days=1)
    return {"base_currency": base_currency, "latest_snapshot_at": latest_at, "items": items}
