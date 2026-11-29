from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from cross_market.modules.analytics.application.tail_schemas import (
    TailCandidateRow,
    TailCandidatesResponse,
    TailPayload,
    TailSaveRequest,
    TailSessionListResponse,
    TailSessionResponse,
)
from cross_market.modules.analytics.infrastructure.tail_models import TailSession
from cross_market.shared.exceptions import AppError

CANDIDATE_WARNINGS = [
    "候选仅基于共享缓存报价与昨收计算，不含量比、换手率与资金流，不能替代人工筛选",
    "「接近涨停」按 9.8% 近似，「过热」按 7% 近似；不同板块涨跌幅限制不同，仅供初筛",
    "60 日线位置、大盘环境与是否追高必须在「执行复核」里人工确认",
]


def _response(row: TailSession) -> TailSessionResponse:
    return TailSessionResponse(
        trade_date=row.trade_date,
        stage=row.stage,
        payload=TailPayload.model_validate(row.payload),
        version=row.version,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def get_session(session, trade_date: date) -> TailSessionResponse | None:
    row = await session.scalar(select(TailSession).where(TailSession.trade_date == trade_date))
    return None if row is None else _response(row)


async def list_sessions(session, limit: int = 30) -> TailSessionListResponse:
    rows = await session.scalars(
        select(TailSession).order_by(TailSession.trade_date.desc()).limit(limit)
    )
    return TailSessionListResponse(items=[_response(row) for row in rows])


def _positive_decimal(raw: str) -> bool:
    try:
        value = Decimal(raw)
    except (InvalidOperation, ValueError):
        return False
    return value.is_finite() and value > 0


def _validate_stage(stage: str, payload: TailPayload) -> None:
    """阶段门禁：不允许在复核未完成时直接进入执行，也不允许空复盘收尾。"""
    if stage == "CANDIDATES":
        return
    if not any(item.selected for item in payload.candidates):
        raise AppError(422, "TAIL_NO_CANDIDATE", "至少勾选一只候选后才能进入复核或后续阶段")
    review = payload.review
    if not review.stop_loss_plan.strip():
        raise AppError(422, "TAIL_REVIEW_INCOMPLETE", "复核阶段必须写明止损计划")
    if review.above_ma60 is None:
        raise AppError(422, "TAIL_REVIEW_INCOMPLETE", "复核阶段必须确认是否站上 60 日线")
    if not review.no_chase or not review.market_ok:
        raise AppError(
            422, "TAIL_REVIEW_INCOMPLETE", "复核阶段必须同时确认「不追高」与「大盘环境可做」"
        )
    if stage in {"EXECUTION", "POSTMORTEM", "DONE"} and payload.execution.executed:
        execution = payload.execution
        if not _positive_decimal(execution.planned_price):
            raise AppError(422, "TAIL_EXECUTION_INCOMPLETE", "已标记成交时必须填写有效买入价")
        if not execution.quantity:
            raise AppError(422, "TAIL_EXECUTION_INCOMPLETE", "已标记成交时必须填写成交数量")
    if stage == "DONE":
        postmortem = payload.postmortem
        if postmortem.score is None:
            raise AppError(422, "TAIL_POSTMORTEM_INCOMPLETE", "归档前必须给出复盘评分（0–5）")
        if not postmortem.improvements.strip():
            raise AppError(422, "TAIL_POSTMORTEM_INCOMPLETE", "归档前必须写下改进项")


async def save_session(session, trade_date: date, body: TailSaveRequest) -> TailSessionResponse:
    _validate_stage(body.stage, body.payload)
    row = await session.scalar(
        select(TailSession).where(TailSession.trade_date == trade_date).with_for_update()
    )
    now = datetime.now(UTC)
    document = body.payload.model_dump(mode="json")
    if row is None:
        if body.version is not None:
            raise AppError(409, "TAIL_VERSION_CONFLICT", "当日记录尚未创建，请刷新后重试")
        row = TailSession(
            trade_date=trade_date,
            stage=body.stage,
            payload=document,
            version=1,
            created_at=now,
            updated_at=now,
        )
        session.add(row)
        await session.flush()
        return _response(row)
    if body.version is None or body.version != row.version:
        raise AppError(409, "TAIL_VERSION_CONFLICT", "该交易日记录已被修改，请刷新后重试")
    row.stage = body.stage
    row.payload = document
    row.version = row.version + 1
    row.updated_at = now
    await session.flush()
    await session.refresh(row)
    return _response(row)


def _flags(percent: Decimal | None) -> list[str]:
    if percent is None:
        return []
    flags: list[str] = []
    if percent >= Decimal("9.8"):
        flags.append("接近涨停")
    if percent >= Decimal("7"):
        flags.append("过热")
    elif percent >= Decimal("2"):
        flags.append("强势")
    if percent <= Decimal("-2"):
        flags.append("弱势")
    if percent < 0:
        flags.append("下跌")
    if percent == 0:
        flags.append("平盘")
    return flags


async def build_candidates(symbols: list[str], quote_service) -> TailCandidatesResponse:
    snapshot = await quote_service.snapshot(symbols[:50])
    rows: list[TailCandidateRow] = []
    for quote in snapshot.quotes:
        percent: Decimal | None = None
        if quote.change_percent is not None:
            try:
                percent = Decimal(quote.change_percent)
            except (InvalidOperation, ValueError):
                percent = None
        rows.append(
            TailCandidateRow(
                symbol=quote.symbol,
                name=quote.name,
                price=quote.price,
                change_percent=quote.change_percent,
                flags=_flags(percent),
                quality_status=quote.quality_status,
                market_state=quote.market_state,
            )
        )
    return TailCandidatesResponse(
        items=rows, checked_at=snapshot.checked_at, warnings=CANDIDATE_WARNINGS
    )
