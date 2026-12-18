"""Bitget / 币安合约候选池服务。

候选合约是用户手工维护的观察名单，按交易所（venue）分开持久化到数据库；加入时对照
当前所选交易所的全量合约快照校验，不在快照中的代码不落库；重复加入幂等返回已有记录。
"""

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from cross_market.modules.exchange_trends.application.schemas import (
    ExchangeTrendCandidateDTO,
    ExchangeTrendCandidatesResponse,
)
from cross_market.modules.exchange_trends.domain.trends import SYMBOL_PATTERN
from cross_market.modules.exchange_trends.infrastructure.models import ExchangeTrendCandidate
from cross_market.shared.exceptions import AppError

VENUE_LABELS = {"BITGET": "Bitget", "BINANCE": "币安"}


def venue_label(venue: str) -> str:
    return VENUE_LABELS.get(venue, venue)


def _check_venue(venue: str) -> str:
    if venue not in VENUE_LABELS:
        raise AppError(422, "INVALID_CANDIDATE_VENUE", "不支持的交易所")
    return venue


def normalize_candidate_symbol(raw: str) -> str:
    symbol = (raw or "").strip().upper()
    if not SYMBOL_PATTERN.fullmatch(symbol):
        raise AppError(422, "INVALID_CANDIDATE_SYMBOL", "候选合约代码格式无效")
    return symbol


async def list_candidates(
    session, venue: str = "BITGET"
) -> ExchangeTrendCandidatesResponse:
    venue = _check_venue(venue)
    rows = list(
        await session.scalars(
            select(ExchangeTrendCandidate)
            .where(ExchangeTrendCandidate.venue == venue)
            .order_by(ExchangeTrendCandidate.created_at, ExchangeTrendCandidate.symbol)
        )
    )
    return ExchangeTrendCandidatesResponse(
        venue=venue,
        candidates=[
            ExchangeTrendCandidateDTO(symbol=row.symbol, created_at=row.created_at)
            for row in rows
        ],
        count=len(rows),
        checked_at=datetime.now(UTC),
    )


async def _find(session, symbol: str, venue: str) -> ExchangeTrendCandidate | None:
    return await session.scalar(
        select(ExchangeTrendCandidate).where(
            ExchangeTrendCandidate.venue == venue,
            ExchangeTrendCandidate.symbol == symbol,
        )
    )


async def add_candidate(
    session,
    raw_symbol: str,
    known_symbols: set[str] | None,
    venue: str = "BITGET",
) -> tuple[ExchangeTrendCandidateDTO, bool]:
    """返回 (候选记录, 是否新建)；快照缺失或代码不在快照中时拒绝。"""
    venue = _check_venue(venue)
    symbol = normalize_candidate_symbol(raw_symbol)
    if known_symbols is None:
        raise AppError(
            503,
            "TRENDS_SNAPSHOT_UNAVAILABLE",
            f"尚未取得 {venue_label(venue)} 全量合约趋势快照，无法校验候选合约，请先刷新合约趋势",
        )
    if symbol not in known_symbols:
        raise AppError(
            404,
            "CONTRACT_NOT_FOUND",
            f"该合约不在当前 {venue_label(venue)} USDT 永续合约快照中",
        )
    existing = await _find(session, symbol, venue)
    if existing is not None:
        return (
            ExchangeTrendCandidateDTO(symbol=existing.symbol, created_at=existing.created_at),
            False,
        )
    row = ExchangeTrendCandidate(venue=venue, symbol=symbol, created_at=datetime.now(UTC))
    session.add(row)
    try:
        await session.flush()
    except IntegrityError:
        # 并发重复加入：回滚本次插入后返回已落库记录。
        await session.rollback()
        existing = await _find(session, symbol, venue)
        if existing is not None:
            return (
                ExchangeTrendCandidateDTO(symbol=existing.symbol, created_at=existing.created_at),
                False,
            )
        raise
    return ExchangeTrendCandidateDTO(symbol=row.symbol, created_at=row.created_at), True


async def remove_candidate(session, raw_symbol: str, venue: str = "BITGET") -> None:
    venue = _check_venue(venue)
    symbol = normalize_candidate_symbol(raw_symbol)
    row = await _find(session, symbol, venue)
    if row is None:
        raise AppError(404, "CANDIDATE_NOT_FOUND", "候选合约不存在")
    await session.delete(row)
    await session.flush()
