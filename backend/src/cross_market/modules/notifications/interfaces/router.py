from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response

from cross_market.modules.notifications.application import service
from cross_market.modules.notifications.application.channels_registry import (
    load_runtime_channel_registry,
    validate_channel_ids,
)
from cross_market.modules.notifications.application.schemas import (
    Channel,
    NotificationChannels,
    NotificationDeliveryList,
    NotificationInboxPage,
    NotificationMessage,
    NotificationOutbox,
    NotificationOutboxPage,
    NotificationReadAllResult,
    NotificationReadRequest,
    NotificationTestRequest,
    OutboxStatus,
)
from cross_market.modules.notifications.application.symbol_names import (
    SymbolNamesPayload,
    SymbolNamesResponse,
    get_symbol_names,
    update_symbol_names,
)
from cross_market.modules.notifications.application.trend_digest import (
    DigestServices,
    TrendDigestPreviewResponse,
    TrendDigestSendNowResponse,
    build_trend_digest,
    send_trend_digest_now,
)
from cross_market.modules.system.application.trend_digest_settings import (
    TrendDigestListResponse,
    TrendDigestRule,
    TrendDigestRuleInput,
    create_trend_digest,
    delete_trend_digest,
    get_trend_digest,
    list_trend_digests,
    update_trend_digest,
)
from cross_market.shared.database import get_session
from cross_market.shared.exceptions import BUSINESS_ERROR_RESPONSES
from cross_market.shared.identifiers import EntityId
from cross_market.shared.security import require_token

router = APIRouter(
    prefix="/api/v1/notifications",
    tags=["notifications"],
    dependencies=[Depends(require_token)],
    responses=BUSINESS_ERROR_RESPONSES,
)
Session = Annotated[Any, Depends(get_session, scope="function")]
Page = Annotated[int, Query(ge=1, le=1000000)]
PageSize = Annotated[int, Query(ge=1, le=100)]


@router.get("/inbox", response_model=NotificationInboxPage)
async def inbox(
    session: Session, page: Page = 1, page_size: PageSize = 20, unread_only: bool = False
):
    return await service.list_inbox(session, page, page_size, unread_only)


@router.put("/inbox/{message_id}/read", response_model=NotificationMessage)
async def mark_read(
    message_id: EntityId, session: Session, body: NotificationReadRequest | None = None
):
    return await service.mark_read(session, message_id)


@router.post("/inbox/read-all", response_model=NotificationReadAllResult)
async def read_all(session: Session):
    return await service.read_all(session)


@router.get("/channels", response_model=NotificationChannels)
async def channels(request: Request, session: Session):
    configs, _, _ = await load_runtime_channel_registry(
        session, getattr(request.app.state.settings, "system_settings_key_file", "")
    )
    items = [{"channel": service.IN_APP, "configured": True}]
    items.extend(
        {"channel": name, "configured": name in configs}
        for name in service.EXTERNAL_CHANNELS
    )
    return {"items": items}


@router.get("/outbox", response_model=NotificationOutboxPage)
async def outbox(
    session: Session,
    page: Page = 1,
    page_size: PageSize = 20,
    status: OutboxStatus | None = None,
    channel: Channel | None = None,
):
    return await service.list_outbox(session, page, page_size, status, channel)


@router.get("/outbox/{outbox_id}/deliveries", response_model=NotificationDeliveryList)
async def deliveries(outbox_id: EntityId, session: Session):
    return await service.list_deliveries(session, outbox_id)


@router.post("/outbox/{outbox_id}/retry", response_model=NotificationOutbox)
async def retry(outbox_id: EntityId, session: Session):
    return await service.retry_outbox(session, outbox_id)


@router.post("/test", response_model=NotificationOutbox, status_code=201)
async def test_notification(body: NotificationTestRequest, session: Session):
    outbox_id = await service.enqueue(
        session,
        body.request_id,
        "通知投递测试",
        "这是一条投递测试，不代表行情触发。",
        {"kind": "DELIVERY_TEST"},
    )
    return await service.get_outbox(session, outbox_id)


def _digest_services(request: Request) -> DigestServices:
    state = request.app.state
    return DigestServices(
        exchange_account_bitget=getattr(state, "exchange_account_service", None),
        exchange_account_binance=getattr(state, "exchange_account_binance_service", None),
        exchange_trends_bitget=getattr(state, "exchange_trends_service", None),
        exchange_trends_binance=getattr(state, "exchange_trends_binance_service", None),
        quote_service=getattr(state, "quote_service", None),
        candle_service=getattr(state, "exchange_candle_service", None),
        redis=getattr(state, "redis", None),
    )


@router.get("/symbol-names", response_model=SymbolNamesResponse)
async def symbol_names(session: Session):
    return await get_symbol_names(session)


@router.put("/symbol-names", response_model=SymbolNamesResponse)
async def save_symbol_names(body: SymbolNamesPayload, session: Session):
    return await update_symbol_names(session, body.items)


@router.get("/trend-digests", response_model=TrendDigestListResponse)
async def list_digests(session: Session):
    return await list_trend_digests(session)


@router.post("/trend-digests", response_model=TrendDigestRule, status_code=201)
async def create_digest(body: TrendDigestRuleInput, session: Session):
    if body.channel_ids:
        await validate_channel_ids(session, body.channel_ids)
    return await create_trend_digest(session, body)


@router.put("/trend-digests/{rule_id}", response_model=TrendDigestRule)
async def update_digest(rule_id: EntityId, body: TrendDigestRuleInput, session: Session):
    if body.channel_ids:
        await validate_channel_ids(session, body.channel_ids)
    return await update_trend_digest(session, rule_id, body)


@router.delete("/trend-digests/{rule_id}", status_code=204)
async def delete_digest(rule_id: EntityId, session: Session):
    await delete_trend_digest(session, rule_id)
    return Response(status_code=204)


@router.post("/trend-digests/{rule_id}/preview", response_model=TrendDigestPreviewResponse)
async def preview_digest(rule_id: EntityId, request: Request, session: Session):
    rule = await get_trend_digest(session, rule_id)
    return await build_trend_digest(
        session, rule, _digest_services(request), record_baseline=False
    )


@router.post("/trend-digests/{rule_id}/send-now", response_model=TrendDigestSendNowResponse)
async def send_digest_now(rule_id: EntityId, request: Request, session: Session):
    return await send_trend_digest_now(session, rule_id, _digest_services(request))
