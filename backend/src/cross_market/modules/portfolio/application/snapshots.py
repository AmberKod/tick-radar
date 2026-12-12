"""冻结现时组合估值，并以同币种前一快照计算区间观察差额。"""

import json
from datetime import date, datetime, timedelta
from decimal import Decimal, DecimalException, localcontext
from hashlib import sha256
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cross_market.modules.portfolio.application import consolidated
from cross_market.modules.portfolio.application.consolidated_schemas import (
    ConsolidatedValuationResponse,
    Currency,
)
from cross_market.modules.portfolio.application.fx_schemas import FxBatchDTO
from cross_market.modules.portfolio.application.schemas import utc
from cross_market.modules.portfolio.application.snapshot_schemas import (
    ObservationSnapshot,
    SnapshotComparison,
    SnapshotCreate,
    SnapshotExternalFlow,
    SnapshotListItem,
    SnapshotPage,
)
from cross_market.modules.portfolio.application.valuation import money
from cross_market.modules.portfolio.infrastructure.fx_models import FxRateBatch
from cross_market.modules.portfolio.infrastructure.models import Entry
from cross_market.modules.portfolio.infrastructure.snapshot_models import ObservationSnapshotRow
from cross_market.modules.portfolio.infrastructure.snapshot_repository import lock_snapshot_writes
from cross_market.shared.exceptions import AppError

OBSERVATION_WARNING = "区间观察差额，非日终估值或正式收益率"
FLOW_FX_WARNING = (
    "外币现金流按发生 UTC 日及之前 7 个自然日内最近的参考汇率折算，"
    "参考率可能在发生后发布，不等于实际成交汇率或发生时已知汇率"
)
LEDGER_FIELDS = (
    "id",
    "account_id",
    "sequence",
    "request_id",
    "request_hash",
    "kind",
    "security_id",
    "currency",
    "quantity",
    "price",
    "amount",
    "fee",
    "tax",
    "gross_amount",
    "cash_delta",
    "status",
    "reversal_of_id",
    "reversed_by_id",
    "transfer_id",
)


def _hash(value) -> str:
    canonical = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return sha256(canonical.encode("utf-8")).hexdigest()


def request_hash(value) -> str:
    """请求摘要：现时快照与历史补录共用同一规范化口径。"""
    return _hash(value)


def decode_snapshot(row: ObservationSnapshotRow) -> ObservationSnapshot:
    return _decode(row)


async def latest_row(session: AsyncSession, base_currency: Currency):
    return await session.scalar(_by_currency(base_currency).limit(1))


def _payload_hash(payload: dict) -> str:
    return _hash({key: value for key, value in payload.items() if key != "payload_sha256"})


def _decode(row: ObservationSnapshotRow) -> ObservationSnapshot:
    try:
        payload = row.payload
        if not isinstance(payload, dict) or _payload_hash(payload) != row.payload_sha256:
            raise ValueError
        result = ObservationSnapshot.model_validate(payload)
        if (
            result.payload_sha256 != row.payload_sha256
            or result.id != row.id
            or result.request_id != row.request_id
            or result.base_currency != row.base_currency
            or result.generated_at != row.generated_at
            or result.note != row.note
        ):
            raise ValueError
    except (TypeError, ValueError):
        raise AppError(503, "SNAPSHOT_CORRUPTED", "观察快照内容校验失败") from None
    return result


def _by_currency(base_currency: Currency):
    return (
        select(ObservationSnapshotRow)
        .where(ObservationSnapshotRow.base_currency == base_currency)
        .order_by(ObservationSnapshotRow.generated_at.desc(), ObservationSnapshotRow.id.desc())
    )


def _ledger_hash(entries: list[Entry], cutoff: datetime) -> str:
    return _hash(
        [
            {
                **{field: getattr(entry, field) for field in LEDGER_FIELDS},
                **{
                    field: getattr(entry, field)
                    for field in ("split_new_shares", "split_old_shares", "split_quantity_step")
                    if getattr(entry, field) is not None
                },
                "occurred_at": utc(entry.occurred_at).isoformat(),
            }
            for entry in entries
            if utc(entry.occurred_at) <= cutoff
        ]
    )


async def _flow_batch(
    session: AsyncSession, occurred_on: date, generated_at: datetime
) -> FxBatchDTO | None:
    rows = await session.scalars(
        select(FxRateBatch)
        .where(
            FxRateBatch.reference_date.between(occurred_on - timedelta(days=7), occurred_on),
            FxRateBatch.fetched_at <= generated_at,
        )
        .order_by(
            FxRateBatch.reference_date.desc(), FxRateBatch.fetched_at.desc(), FxRateBatch.id.desc()
        )
    )
    for row in rows:
        try:
            batch = FxBatchDTO.model_validate(row)
            if set(batch.eur_rates) != consolidated.CURRENCIES:
                continue
            rates = [Decimal(value) for value in batch.eur_rates.values()]
            if all(
                rate.is_finite() and Decimal("1e-12") <= rate <= Decimal("1e6") for rate in rates
            ):
                return batch
        except (ValidationError, DecimalException):
            continue
    return None


async def _compare(
    session: AsyncSession,
    valuation: ConsolidatedValuationResponse,
    entries: list[Entry],
    previous_row: ObservationSnapshotRow | None,
) -> SnapshotComparison:
    if previous_row is None:
        return SnapshotComparison(status="FIRST_SNAPSHOT")
    previous = _decode(previous_row)
    generated_at = utc(valuation.checked_at)
    if generated_at <= previous.generated_at:
        raise AppError(503, "SNAPSHOT_CLOCK_INVALID", "观察时点未晚于上一快照，请稍后重试")
    if not previous.valuation.complete or not valuation.complete:
        return SnapshotComparison(previous_snapshot_id=previous.id, status="INCOMPLETE_VALUATION")
    if _ledger_hash(entries, previous.generated_at) != previous_row.ledger_prefix_sha256:
        return SnapshotComparison(previous_snapshot_id=previous.id, status="LEDGER_REVISED")

    interval = sorted(
        (
            entry
            for entry in entries
            if previous.generated_at < utc(entry.occurred_at) <= generated_at
            and entry.status == "ACTIVE"
            and entry.kind in {"DEPOSIT", "WITHDRAWAL"}
        ),
        key=lambda entry: (utc(entry.occurred_at), entry.id),
    )
    batches: dict[date, FxBatchDTO | None] = {}
    flows = []
    missing_dates = set()
    base_currency = valuation.base_currency
    for entry in interval:
        occurred_at = utc(entry.occurred_at)
        batch = None
        if entry.currency == base_currency:
            basis = "IDENTITY"
            amount = consolidated.convert_money(entry.cash_delta, entry.currency, base_currency, {})
        else:
            occurred_on = occurred_at.date()
            if occurred_on not in batches:
                batches[occurred_on] = await _flow_batch(session, occurred_on, generated_at)
            batch = batches[occurred_on]
            if batch is None:
                basis = "MISSING"
                amount = None
                missing_dates.add(occurred_on.isoformat())
            else:
                basis = "DAILY_REFERENCE"
                amount = consolidated.convert_money(
                    entry.cash_delta, entry.currency, base_currency, batch.eur_rates
                )
        flows.append(
            SnapshotExternalFlow(
                entry_id=entry.id,
                account_id=entry.account_id,
                occurred_at=occurred_at,
                currency=entry.currency,
                native_amount=entry.cash_delta,
                base_amount=amount,
                fx_basis=basis,
                fx_batch=batch,
            )
        )
    warnings = [FLOW_FX_WARNING] if batches else []
    if missing_dates:
        return SnapshotComparison(
            previous_snapshot_id=previous.id,
            status="MISSING_FLOW_FX",
            flows=flows,
            missing_fx_dates=sorted(missing_dates),
            warnings=warnings,
        )
    current_nav = valuation.net_asset_value
    previous_nav = previous.valuation.net_asset_value
    assert current_nav is not None and previous_nav is not None
    with localcontext() as context:
        context.prec = 80
        net_flow = sum((Decimal(flow.base_amount) for flow in flows), Decimal(0))
        interval_pnl = Decimal(current_nav) - Decimal(previous_nav) - net_flow
        return SnapshotComparison(
            previous_snapshot_id=previous.id,
            status="COMPARABLE",
            external_net_flow=money(net_flow),
            interval_pnl=money(interval_pnl),
            flows=flows,
            warnings=warnings,
        )


async def record_snapshot(
    session: AsyncSession,
    *,
    request_id: str,
    request_hash: str,
    base_currency: Currency,
    valuation: ConsolidatedValuationResponse,
    note: str,
    kind: str = "MANUAL_OBSERVATION",
    warnings: tuple[str, ...] = (),
) -> ObservationSnapshot:
    """写入一条观察快照；现时快照与历史补录共用同一套区间比较与账本前缀摘要。"""
    previous_row = await session.scalar(_by_currency(base_currency).limit(1))
    generated_at = utc(valuation.checked_at)
    # 账本的 DATETIME 按 UTC 存放，所有查询沿用估值事务的同一读视图。
    entries = list(
        await session.scalars(
            select(Entry)
            .where(Entry.occurred_at <= generated_at.replace(tzinfo=None))
            .order_by(Entry.id)
        )
    )
    comparison = await _compare(session, valuation, entries, previous_row)
    snapshot = ObservationSnapshot(
        id=str(uuid4()),
        request_id=request_id,
        base_currency=base_currency,
        kind=kind,
        generated_at=generated_at,
        note=note,
        valuation=valuation,
        comparison=comparison,
        payload_sha256="",
        warnings=list(dict.fromkeys([OBSERVATION_WARNING, *warnings])),
    )
    payload = snapshot.model_dump(mode="json")
    snapshot.payload_sha256 = payload["payload_sha256"] = _payload_hash(payload)
    session.add(
        ObservationSnapshotRow(
            id=snapshot.id,
            request_id=snapshot.request_id,
            request_hash=request_hash,
            base_currency=snapshot.base_currency,
            generated_at=snapshot.generated_at,
            note=snapshot.note,
            ledger_prefix_sha256=_ledger_hash(entries, generated_at),
            payload=payload,
            payload_sha256=snapshot.payload_sha256,
        )
    )
    await session.flush()
    return snapshot


async def create_snapshot(
    session: AsyncSession, body: SnapshotCreate, quote_service
) -> ObservationSnapshot:
    await lock_snapshot_writes(session)
    request_hash = _hash(body.model_dump(mode="json"))
    existing = await session.scalar(
        select(ObservationSnapshotRow).where(ObservationSnapshotRow.request_id == body.request_id)
    )
    if existing is not None:
        if existing.request_hash != request_hash:
            raise AppError(409, "IDEMPOTENCY_CONFLICT", "请求标识已用于不同的观察快照请求")
        return _decode(existing)
    valuation = await consolidated.value_portfolio(session, quote_service, body.base_currency)
    return await record_snapshot(
        session,
        request_id=body.request_id,
        request_hash=request_hash,
        base_currency=body.base_currency,
        valuation=valuation,
        note=body.note,
    )


async def list_snapshots(
    session: AsyncSession, base_currency: Currency = "CNY", page: int = 1, page_size: int = 20
) -> SnapshotPage:
    total = await session.scalar(
        select(func.count())
        .select_from(ObservationSnapshotRow)
        .where(ObservationSnapshotRow.base_currency == base_currency)
    )
    rows = await session.scalars(
        _by_currency(base_currency).offset((page - 1) * page_size).limit(page_size)
    )
    items = []
    for row in rows:
        snapshot = _decode(row)
        items.append(
            SnapshotListItem(
                id=snapshot.id,
                base_currency=snapshot.base_currency,
                kind=snapshot.kind,
                generated_at=snapshot.generated_at,
                note=snapshot.note,
                complete=snapshot.valuation.complete,
                net_asset_value=snapshot.valuation.net_asset_value,
                known_net_asset_value=snapshot.valuation.known_net_asset_value,
                comparison_status=snapshot.comparison.status,
                interval_pnl=snapshot.comparison.interval_pnl,
                external_net_flow=snapshot.comparison.external_net_flow,
                previous_snapshot_id=snapshot.comparison.previous_snapshot_id,
                external_flow_count=len(snapshot.comparison.flows),
            )
        )
    return SnapshotPage(items=items, total=total or 0, page=page, page_size=page_size)


async def list_snapshot_payloads(
    session: AsyncSession, base_currency: Currency = "CNY", limit: int = 60
) -> list[ObservationSnapshot]:
    """按时间倒序返回完整快照（含估值明细），供跨快照归因等只读聚合使用。"""
    rows = await session.scalars(_by_currency(base_currency).limit(limit))
    return [_decode(row) for row in rows]


async def find_by_request_id(session: AsyncSession, request_id: str) -> ObservationSnapshot | None:
    """按请求标识查已存在的快照；日终自动快照用它区分「新建」与「今天已经冻结过」。"""
    row = await session.scalar(
        select(ObservationSnapshotRow).where(ObservationSnapshotRow.request_id == request_id)
    )
    return None if row is None else _decode(row)


async def get_snapshot(session: AsyncSession, id: str) -> ObservationSnapshot:
    row = await session.get(ObservationSnapshotRow, id)
    if row is None:
        raise AppError(404, "SNAPSHOT_NOT_FOUND", "观察快照不存在")
    return _decode(row)
