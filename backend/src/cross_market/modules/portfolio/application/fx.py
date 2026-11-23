import asyncio
import json
from datetime import UTC, date, datetime
from hashlib import sha256
from time import monotonic

import httpx
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from cross_market.modules.portfolio.application.accounts import lock_sqlite
from cross_market.modules.portfolio.application.fx_schemas import (
    FxBatchDTO,
    FxHistoryResponse,
    FxLatestResponse,
    FxReferenceResponse,
)
from cross_market.modules.portfolio.infrastructure.frankfurter import (
    PIVOT,
    SOURCE,
    FxSourceInvalid,
    FxSourceSnapshot,
    FxSourceUnavailable,
    fetch_latest,
    fetch_reference,
)
from cross_market.modules.portfolio.infrastructure.fx_models import FxRateBatch
from cross_market.shared.exceptions import AppError


def _newest_first():
    return select(FxRateBatch).order_by(
        FxRateBatch.reference_date.desc(), FxRateBatch.fetched_at.desc(), FxRateBatch.id.desc()
    )


async def latest(session: AsyncSession) -> FxLatestResponse:
    row = await session.scalar(_newest_first().limit(1))
    checked_at = datetime.now(UTC)
    if row is None:
        return FxLatestResponse(
            batch=None,
            checked_at=checked_at,
            age_days=None,
            status="UNAVAILABLE",
            warnings=["尚无已归档的日参考汇率"],
        )
    age_days = (checked_at.date() - row.reference_date).days
    warnings = ["ECB 日参考汇率仅供观察，不代表实时或实际成交汇率"]
    if age_days > 7:
        warnings.append("日参考汇率已超过 7 个自然日")
    return FxLatestResponse(
        batch=FxBatchDTO.model_validate(row),
        checked_at=checked_at,
        age_days=age_days,
        status="STALE" if age_days > 7 else "REFERENCE",
        warnings=warnings,
    )


async def history(
    session: AsyncSession, page: int = 1, page_size: int = 20
) -> FxHistoryResponse:
    total = await session.scalar(select(func.count()).select_from(FxRateBatch))
    rows = await session.scalars(_newest_first().offset((page - 1) * page_size).limit(page_size))
    return FxHistoryResponse(
        items=[FxBatchDTO.model_validate(row) for row in rows],
        page=page,
        page_size=page_size,
        total=total or 0,
    )


async def save_batch(session: AsyncSession, snapshot: FxSourceSnapshot) -> FxRateBatch:
    canonical_rates = {
        symbol: rate.rstrip("0").rstrip(".") if "." in rate else rate
        for symbol, rate in snapshot.eur_rates.items()
    }
    content = json.dumps(
        [SOURCE, snapshot.reference_date.isoformat(), canonical_rates],
        sort_keys=True,
        separators=(",", ":"),
    )
    content_hash = sha256(content.encode("utf-8")).hexdigest()
    row = FxRateBatch(
        content_hash=content_hash,
        source=SOURCE,
        source_url=snapshot.source_url,
        reference_date=snapshot.reference_date,
        pivot_currency=PIVOT,
        eur_rates=snapshot.eur_rates,
        raw_body=snapshot.raw_body,
        raw_sha256=snapshot.raw_sha256,
        fetched_at=snapshot.fetched_at,
    )
    # SQLite 的首条 SAVEPOINT 若无外层 BEGIN，释放时会提前提交。
    await lock_sqlite(session)
    try:
        async with session.begin_nested():
            session.add(row)
            await session.flush()
    except IntegrityError:
        # 唯一约束冲突后做当前读，避免提前锁住不存在的键。
        existing = await session.scalar(
            select(FxRateBatch)
            .where(FxRateBatch.content_hash == content_hash)
            .with_for_update(read=True)
        )
        if existing is None:
            raise
        return existing
    return row


class FxRateService:
    """单 API 进程内共享同一服务实例及刷新冷却时间。"""

    def __init__(self, client: httpx.AsyncClient):
        self._client = client
        self._lock = asyncio.Lock()
        self._next_attempt = float("-inf")

    async def refresh(self, session: AsyncSession) -> FxLatestResponse:
        await self._archive(session)
        return await latest(session)

    async def archive_reference(
        self, session: AsyncSession, reference_date: date
    ) -> FxReferenceResponse:
        if type(reference_date) is not date or not (
            date(1999, 1, 4) <= reference_date <= datetime.now(UTC).date()
        ):
            raise AppError(422, "FX_REFERENCE_DATE_INVALID", "参考日期超出允许范围")
        batch = await self._archive(session, reference_date)
        warnings = [
            "ECB 日参考汇率仅供观察，不代表实际成交汇率或现金流发生当时已知的汇率",
            "历史现金流不得使用当前或未来参考批次补齐",
        ]
        if batch.reference_date != reference_date:
            warnings.append("请求日无参考汇率，归档的是此前不超过 7 个自然日的参考汇率")
        return FxReferenceResponse(
            requested_date=reference_date,
            batch=FxBatchDTO.model_validate(batch),
            checked_at=datetime.now(UTC),
            warnings=warnings,
        )

    async def _archive(
        self, session: AsyncSession, reference_date: date | None = None
    ) -> FxRateBatch:
        if self._lock.locked():
            raise AppError(409, "FX_REFRESH_BUSY", "日参考汇率刷新正在进行")
        async with self._lock:
            started = monotonic()
            if started < self._next_attempt:
                raise AppError(429, "FX_REFRESH_COOLDOWN", "日参考汇率刷新间隔为 60 秒")
            self._next_attempt = started + 60
            try:
                snapshot = (
                    await fetch_latest(self._client)
                    if reference_date is None
                    else await fetch_reference(self._client, reference_date)
                )
            except FxSourceUnavailable:
                raise AppError(503, "FX_SOURCE_UNAVAILABLE", "日参考汇率来源暂不可用") from None
            except FxSourceInvalid:
                raise AppError(502, "FX_SOURCE_INVALID", "日参考汇率来源响应无效") from None
            return await save_batch(session, snapshot)
