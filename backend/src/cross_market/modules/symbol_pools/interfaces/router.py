"""标的池监控端点：池与成员管理、实时阈值规则、即时检查与触发历史。"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response

from cross_market.modules.notifications.application.channels_registry import (
    validate_channel_ids,
)
from cross_market.modules.notifications.application.symbol_names import load_symbol_names
from cross_market.modules.symbol_pools.application import monitor, service
from cross_market.modules.symbol_pools.application.quotes import collect_quotes
from cross_market.modules.symbol_pools.application.schemas import (
    PoolCreate,
    PoolDTO,
    PoolEventsResponse,
    PoolListResponse,
    PoolMemberCreate,
    PoolMemberDTO,
    PoolMembersResponse,
    PoolRuleDTO,
    PoolRuleInput,
    PoolRuleListResponse,
    PoolUpdate,
)
from cross_market.shared.database import get_session
from cross_market.shared.exceptions import BUSINESS_ERROR_RESPONSES
from cross_market.shared.identifiers import EntityId
from cross_market.shared.security import require_token

router = APIRouter(
    prefix="/api/v1/symbol-pools",
    tags=["symbol-pools"],
    dependencies=[Depends(require_token)],
    responses=BUSINESS_ERROR_RESPONSES,
)
Session = Annotated[Any, Depends(get_session, scope="function")]
Page = Annotated[int, Query(ge=1, le=1000000)]
PageSize = Annotated[int, Query(ge=1, le=100)]


def _quote_services(request: Request) -> dict:
    state = request.app.state
    return {
        "exchange_trends_bitget": getattr(state, "exchange_trends_service", None),
        "exchange_trends_binance": getattr(state, "exchange_trends_binance_service", None),
        "quote_service": getattr(state, "quote_service", None),
        "spot_service": getattr(state, "crypto_spot_service", None),
    }


# ---------- 规则（静态路径先注册，避免被 /{pool_id} 抢占） ----------


@router.get("/rules", response_model=PoolRuleListResponse)
async def list_rules(session: Session, pool_id: EntityId | None = None):
    return await service.list_rules(session, pool_id)


@router.post("/rules", response_model=PoolRuleDTO, status_code=201)
async def create_rule(body: PoolRuleInput, session: Session):
    if body.channel_ids:
        await validate_channel_ids(session, body.channel_ids)
    return await service.create_rule(session, body)


@router.put("/rules/{rule_id}", response_model=PoolRuleDTO)
async def update_rule(rule_id: EntityId, body: PoolRuleInput, session: Session):
    if body.channel_ids:
        await validate_channel_ids(session, body.channel_ids)
    return await service.update_rule(session, rule_id, body)


@router.delete("/rules/{rule_id}", status_code=204)
async def delete_rule(rule_id: EntityId, session: Session):
    await service.delete_rule(session, rule_id)
    return Response(status_code=204)


@router.post("/rules/{rule_id}/preview")
async def preview_rule(rule_id: EntityId, request: Request, session: Session):
    return await monitor.preview_rule_by_id(
        session, rule_id, services=_quote_services(request)
    )


@router.get("/events", response_model=PoolEventsResponse)
async def list_events(
    session: Session,
    pool_id: EntityId | None = None,
    rule_id: EntityId | None = None,
    page: Page = 1,
    page_size: PageSize = 20,
):
    return await service.list_events(
        session, pool_id=pool_id, rule_id=rule_id, page=page, page_size=page_size
    )


# ---------- 标的池与成员 ----------


@router.get("", response_model=PoolListResponse)
async def list_pools(session: Session):
    return await service.list_pools(session)


@router.post("", response_model=PoolDTO, status_code=201)
async def create_pool(body: PoolCreate, session: Session):
    return await service.create_pool(session, body)


@router.put("/{pool_id}", response_model=PoolDTO)
async def update_pool(pool_id: EntityId, body: PoolUpdate, session: Session):
    return await service.update_pool(session, pool_id, body)


@router.delete("/{pool_id}", status_code=204)
async def delete_pool(pool_id: EntityId, session: Session):
    await service.delete_pool(session, pool_id)
    return Response(status_code=204)


@router.get("/{pool_id}/members", response_model=PoolMembersResponse)
async def list_members(pool_id: EntityId, request: Request, session: Session):
    members = await service.list_member_rows(session, pool_id)
    quotes: dict[str, Any] = {}
    if members:
        try:
            names = await load_symbol_names(session)
            quotes = await collect_quotes(
                members, names=names, **_quote_services(request)
            )
        except Exception:  # noqa: BLE001 - 行情快照失败时成员列表仍可展示
            quotes = {}
    return PoolMembersResponse(
        pool_id=pool_id,
        items=await service.serialize_members(session, members, quotes),
    )


@router.post("/{pool_id}/members", response_model=PoolMemberDTO, status_code=201)
async def add_member(
    pool_id: EntityId,
    body: PoolMemberCreate,
    request: Request,
    session: Session,
    response: Response,
):
    known: dict[str, set[str] | None] | None = None
    if body.kind == "EXCHANGE_CONTRACT":
        state = request.app.state
        known = {}
        services = {
            "BITGET": getattr(state, "exchange_trends_service", None),
            "BINANCE": getattr(state, "exchange_trends_binance_service", None),
        }
        for venue, svc in services.items():
            try:
                known[venue] = await svc.known_symbols() if svc is not None else None
            except Exception:  # noqa: BLE001 - 快照不可用时不做存在性校验
                known[venue] = None
    dto, created = await service.add_member(
        session, pool_id, body, known_symbols_by_venue=known
    )
    if not created:
        response.status_code = 200
    return dto


@router.delete("/{pool_id}/members/{member_id}", status_code=204)
async def remove_member(pool_id: EntityId, member_id: EntityId, session: Session):
    await service.remove_member(session, pool_id, member_id)
    return Response(status_code=204)
