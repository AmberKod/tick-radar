"""标的池与监控规则 CRUD、成员序列化与触发历史查询。"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import delete, func, select

from cross_market.modules.notifications.application.symbol_names import (
    display_symbol,
    load_symbol_names,
)
from cross_market.modules.securities.application.service import get_securities_by_symbols
from cross_market.modules.symbol_pools.application.schemas import (
    PoolCreate,
    PoolDTO,
    PoolEventDTO,
    PoolEventsResponse,
    PoolListResponse,
    PoolMemberCreate,
    PoolMemberDTO,
    PoolMembersResponse,
    PoolQuoteDTO,
    PoolRuleDTO,
    PoolRuleInput,
    PoolRuleListResponse,
    PoolUpdate,
)
from cross_market.modules.symbol_pools.infrastructure.models import (
    SymbolPool,
    SymbolPoolEvent,
    SymbolPoolMember,
    SymbolPoolRule,
    SymbolPoolState,
)
from cross_market.shared.exceptions import AppError

MAX_POOLS = 20
MAX_POOL_MEMBERS = 200
MAX_POOL_RULES = 30


def item_key_for(kind: str, venue: str | None, symbol: str) -> str:
    if kind == "SECURITY":
        return f"SECURITY:{symbol}"
    return f"{kind}:{venue}:{symbol}"


async def _get_pool(session, pool_id: str, *, lock: bool = False) -> SymbolPool:
    statement = select(SymbolPool).where(SymbolPool.id == pool_id)
    if lock:
        statement = statement.with_for_update()
    row = await session.scalar(statement)
    if row is None:
        raise AppError(404, "SYMBOL_POOL_NOT_FOUND", "标的池不存在")
    return row


async def _pool_dto(session, row: SymbolPool) -> PoolDTO:
    member_count = await session.scalar(
        select(func.count()).select_from(SymbolPoolMember).where(
            SymbolPoolMember.pool_id == row.id
        )
    )
    rule_count = await session.scalar(
        select(func.count()).select_from(SymbolPoolRule).where(SymbolPoolRule.pool_id == row.id)
    )
    return PoolDTO(
        id=row.id,
        name=row.name,
        description=row.description,
        member_count=int(member_count or 0),
        rule_count=int(rule_count or 0),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def list_pools(session) -> PoolListResponse:
    rows = list(await session.scalars(select(SymbolPool).order_by(SymbolPool.created_at)))
    return PoolListResponse(items=[await _pool_dto(session, row) for row in rows])


async def create_pool(session, body: PoolCreate) -> PoolDTO:
    count = await session.scalar(select(func.count()).select_from(SymbolPool))
    if int(count or 0) >= MAX_POOLS:
        raise AppError(409, "SYMBOL_POOL_LIMIT", f"最多可创建 {MAX_POOLS} 个标的池")
    row = SymbolPool(name=body.name, description=body.description)
    session.add(row)
    await session.flush()
    return await _pool_dto(session, row)


async def update_pool(session, pool_id: str, body: PoolUpdate) -> PoolDTO:
    row = await _get_pool(session, pool_id, lock=True)
    row.name = body.name
    row.description = body.description
    row.updated_at = datetime.now(UTC)
    await session.flush()
    return await _pool_dto(session, row)


async def delete_pool(session, pool_id: str) -> None:
    row = await _get_pool(session, pool_id, lock=True)
    rule_ids = list(
        await session.scalars(select(SymbolPoolRule.id).where(SymbolPoolRule.pool_id == row.id))
    )
    if rule_ids:
        await session.execute(
            delete(SymbolPoolState).where(SymbolPoolState.rule_id.in_(rule_ids))
        )
    await session.execute(delete(SymbolPoolEvent).where(SymbolPoolEvent.pool_id == row.id))
    await session.execute(delete(SymbolPoolRule).where(SymbolPoolRule.pool_id == row.id))
    await session.execute(delete(SymbolPoolMember).where(SymbolPoolMember.pool_id == row.id))
    await session.delete(row)
    await session.flush()


async def list_member_rows(session, pool_id: str) -> list[SymbolPoolMember]:
    await _get_pool(session, pool_id)
    return list(
        await session.scalars(
            select(SymbolPoolMember)
            .where(SymbolPoolMember.pool_id == pool_id)
            .order_by(SymbolPoolMember.created_at, SymbolPoolMember.id)
        )
    )


async def _member_display_names(
    session, members: list[SymbolPoolMember]
) -> tuple[dict[str, str], dict[str, str]]:
    """返回 (item_key -> 展示名, security symbol -> 中文名)。"""
    names = await load_symbol_names(session)
    security_symbols = [m.symbol for m in members if m.kind == "SECURITY"]
    securities = (
        await get_securities_by_symbols(session, list(dict.fromkeys(security_symbols)))
        if security_symbols
        else {}
    )
    security_names = {sym: dto.name for sym, dto in securities.items() if dto.name}
    display: dict[str, str] = {}
    for member in members:
        if member.kind == "SECURITY":
            cn = security_names.get(member.symbol)
            display[member.item_key] = f"{cn} {member.symbol}" if cn else member.symbol
        else:
            display[member.item_key] = display_symbol(member.symbol, names)
    return display, security_names


def _quote_dto(quote) -> PoolQuoteDTO | None:
    if quote is None:
        return None
    def fmt(value: Decimal | None) -> str | None:
        return format(value, "f") if value is not None else None

    return PoolQuoteDTO(
        price=fmt(getattr(quote, "price", None)),
        change_5m=fmt(getattr(quote, "change_5m", None)),
        change_1h=fmt(getattr(quote, "change_1h", None)),
        change_24h=fmt(getattr(quote, "change_24h", None)),
        change_7d=fmt(getattr(quote, "change_7d", None)),
        funding_rate=fmt(getattr(quote, "funding_rate", None)),
        volume_24h=fmt(getattr(quote, "volume_24h", None)),
        quality_status=getattr(quote, "quality_status", "UNAVAILABLE"),
    )


async def serialize_members(
    session,
    members: list[SymbolPoolMember],
    quotes: dict[str, object] | None = None,
) -> list[PoolMemberDTO]:
    display, _ = await _member_display_names(session, members)
    quotes = quotes or {}
    return [
        PoolMemberDTO(
            id=m.id,
            pool_id=m.pool_id,
            kind=m.kind,
            venue=m.venue,
            symbol=m.symbol,
            item_key=m.item_key,
            display_name=display.get(m.item_key, m.symbol),
            quote=_quote_dto(quotes.get(m.item_key)),
            created_at=m.created_at,
        )
        for m in members
    ]


async def list_members(session, pool_id: str, quotes: dict[str, object] | None = None):
    members = await list_member_rows(session, pool_id)
    return PoolMembersResponse(
        pool_id=pool_id,
        items=await serialize_members(session, members, quotes),
    )


async def add_member(
    session,
    pool_id: str,
    body: PoolMemberCreate,
    *,
    known_symbols_by_venue: dict[str, set[str] | None] | None = None,
) -> tuple[PoolMemberDTO, bool]:
    await _get_pool(session, pool_id, lock=True)
    key = item_key_for(body.kind, body.venue, body.symbol)
    existing = await session.scalar(
        select(SymbolPoolMember).where(
            SymbolPoolMember.pool_id == pool_id, SymbolPoolMember.item_key == key
        )
    )
    if existing is not None:
        items = await serialize_members(session, [existing])
        return items[0], False
    count = await session.scalar(
        select(func.count()).select_from(SymbolPoolMember).where(
            SymbolPoolMember.pool_id == pool_id
        )
    )
    if int(count or 0) >= MAX_POOL_MEMBERS:
        raise AppError(409, "SYMBOL_POOL_MEMBER_LIMIT", f"单个标的池最多 {MAX_POOL_MEMBERS} 个标的")
    if body.kind == "SECURITY":
        securities = await get_securities_by_symbols(session, [body.symbol])
        if body.symbol not in securities:
            raise AppError(
                422,
                "SYMBOL_POOL_SYMBOL_UNKNOWN",
                f"证券主数据中不存在标的 {body.symbol}，请先在证券主数据中维护",
            )
    elif known_symbols_by_venue is not None:
        known = known_symbols_by_venue.get(body.venue or "")
        if known is not None and body.symbol not in known:
            raise AppError(
                422,
                "SYMBOL_POOL_SYMBOL_UNKNOWN",
                f"{body.venue} 当前合约列表中不存在 {body.symbol}",
            )
    row = SymbolPoolMember(
        pool_id=pool_id,
        kind=body.kind,
        venue=body.venue,
        symbol=body.symbol,
        item_key=key,
    )
    session.add(row)
    await session.flush()
    items = await serialize_members(session, [row])
    return items[0], True


async def remove_member(session, pool_id: str, member_id: str) -> None:
    await _get_pool(session, pool_id)
    row = await session.scalar(
        select(SymbolPoolMember).where(
            SymbolPoolMember.id == member_id, SymbolPoolMember.pool_id == pool_id
        )
    )
    if row is None:
        raise AppError(404, "SYMBOL_POOL_MEMBER_NOT_FOUND", "标的池成员不存在")
    # 移除成员时清掉该池规则下对应的冷却状态，避免重新加入后在冷却期内被静默跳过
    rule_ids = list(
        await session.scalars(select(SymbolPoolRule.id).where(SymbolPoolRule.pool_id == pool_id))
    )
    if rule_ids:
        await session.execute(
            delete(SymbolPoolState).where(
                SymbolPoolState.rule_id.in_(rule_ids),
                SymbolPoolState.item_key == row.item_key,
            )
        )
    await session.delete(row)
    await session.flush()


async def _rule_dto(session, row: SymbolPoolRule, pool_name: str | None = None) -> PoolRuleDTO:
    if pool_name is None:
        pool_name = await session.scalar(
            select(SymbolPool.name).where(SymbolPool.id == row.pool_id)
        )
    return PoolRuleDTO(
        id=row.id,
        pool_id=row.pool_id,
        pool_name=pool_name or "",
        name=row.name,
        enabled=row.enabled,
        match_mode=row.match_mode,
        conditions=row.conditions,
        cooldown_seconds=row.cooldown_seconds,
        quiet_start=row.quiet_start,
        quiet_end=row.quiet_end,
        channel_ids=row.channel_ids or [],
        include_in_app=row.include_in_app,
        last_triggered_at=row.last_triggered_at,
        last_status=row.last_status,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def list_rules(session, pool_id: str | None = None) -> PoolRuleListResponse:
    statement = select(SymbolPoolRule).order_by(SymbolPoolRule.created_at)
    if pool_id is not None:
        statement = statement.where(SymbolPoolRule.pool_id == pool_id)
    rows = list(await session.scalars(statement))
    pool_names = {
        row.id: row.name for row in await session.scalars(select(SymbolPool))
    }
    return PoolRuleListResponse(
        items=[await _rule_dto(session, row, pool_names.get(row.pool_id, "")) for row in rows]
    )


def _rule_fields(body: PoolRuleInput) -> dict:
    return {
        "pool_id": body.pool_id,
        "name": body.name,
        "enabled": body.enabled,
        "match_mode": body.match_mode,
        "conditions": [condition.model_dump(mode="json") for condition in body.conditions],
        "cooldown_seconds": body.cooldown_seconds,
        "quiet_start": body.quiet_start,
        "quiet_end": body.quiet_end,
        "channel_ids": list(body.channel_ids),
        "include_in_app": body.include_in_app,
    }


async def create_rule(session, body: PoolRuleInput) -> PoolRuleDTO:
    await _get_pool(session, body.pool_id)
    count = await session.scalar(
        select(func.count()).select_from(SymbolPoolRule).where(
            SymbolPoolRule.pool_id == body.pool_id
        )
    )
    if int(count or 0) >= MAX_POOL_RULES:
        raise AppError(409, "SYMBOL_POOL_RULE_LIMIT", f"单个标的池最多 {MAX_POOL_RULES} 条规则")
    row = SymbolPoolRule(**_rule_fields(body))
    session.add(row)
    await session.flush()
    return await _rule_dto(session, row)


async def update_rule(session, rule_id: str, body: PoolRuleInput) -> PoolRuleDTO:
    row = await session.scalar(
        select(SymbolPoolRule).where(SymbolPoolRule.id == rule_id).with_for_update()
    )
    if row is None:
        raise AppError(404, "SYMBOL_POOL_RULE_NOT_FOUND", "标的池规则不存在")
    if body.pool_id != row.pool_id:
        raise AppError(
            422,
            "SYMBOL_POOL_RULE_POOL_MISMATCH",
            "不支持将规则移动到其它标的池，请在目标标的池中新建规则",
        )
    await _get_pool(session, body.pool_id)
    for key, value in _rule_fields(body).items():
        setattr(row, key, value)
    row.updated_at = datetime.now(UTC)
    await session.flush()
    return await _rule_dto(session, row)


async def load_enabled_members(session) -> tuple[int, list[SymbolPoolMember]]:
    """供 Worker 扫描：返回 (启用规则数, 这些规则所属池的全部成员)。"""
    rule_count = int(
        await session.scalar(
            select(func.count()).select_from(SymbolPoolRule).where(
                SymbolPoolRule.enabled.is_(True)
            )
        )
        or 0
    )
    if not rule_count:
        return 0, []
    pool_ids = list(
        await session.scalars(
            select(SymbolPoolRule.pool_id)
            .where(SymbolPoolRule.enabled.is_(True))
            .distinct()
        )
    )
    members = list(
        await session.scalars(
            select(SymbolPoolMember).where(SymbolPoolMember.pool_id.in_(pool_ids))
        )
    )
    return rule_count, members


async def get_rule_row(session, rule_id: str) -> SymbolPoolRule:
    row = await session.scalar(select(SymbolPoolRule).where(SymbolPoolRule.id == rule_id))
    if row is None:
        raise AppError(404, "SYMBOL_POOL_RULE_NOT_FOUND", "标的池规则不存在")
    return row


async def delete_rule(session, rule_id: str) -> None:
    row = await session.scalar(
        select(SymbolPoolRule).where(SymbolPoolRule.id == rule_id).with_for_update()
    )
    if row is None:
        raise AppError(404, "SYMBOL_POOL_RULE_NOT_FOUND", "标的池规则不存在")
    await session.execute(delete(SymbolPoolState).where(SymbolPoolState.rule_id == rule_id))
    await session.delete(row)
    await session.flush()


async def list_events(
    session,
    *,
    pool_id: str | None = None,
    rule_id: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> PoolEventsResponse:
    filters = []
    if pool_id:
        filters.append(SymbolPoolEvent.pool_id == pool_id)
    if rule_id:
        filters.append(SymbolPoolEvent.rule_id == rule_id)
    total = await session.scalar(
        select(func.count()).select_from(SymbolPoolEvent).where(*filters)
    )
    rows = list(
        await session.scalars(
            select(SymbolPoolEvent)
            .where(*filters)
            .order_by(SymbolPoolEvent.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    return PoolEventsResponse(
        total=int(total or 0),
        items=[
            PoolEventDTO(
                id=row.id,
                pool_id=row.pool_id,
                pool_name=row.pool_name,
                rule_id=row.rule_id,
                rule_name=row.rule_name,
                item_count=row.item_count,
                symbols_summary=row.symbols_summary,
                title=row.title,
                body=row.body,
                items=row.items or [],
                created_at=row.created_at,
            )
            for row in rows
        ],
    )
