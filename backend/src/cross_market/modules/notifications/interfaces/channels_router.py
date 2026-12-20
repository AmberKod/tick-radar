"""独立通知渠道实例管理 HTTP 接口（/api/v1/notification-channels）。"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response

from cross_market.modules.notifications.application.channels_registry import (
    NotificationChannelInput,
    NotificationChannelItem,
    NotificationChannelListResponse,
    NotificationChannelTestResponse,
    create_channel,
    delete_channel,
    list_channels,
    test_channel,
    update_channel,
)
from cross_market.shared.database import get_session
from cross_market.shared.exceptions import BUSINESS_ERROR_RESPONSES
from cross_market.shared.identifiers import EntityId
from cross_market.shared.security import require_token

router = APIRouter(
    prefix="/api/v1/notification-channels",
    tags=["notification-channels"],
    dependencies=[Depends(require_token)],
    responses=BUSINESS_ERROR_RESPONSES,
)
Session = Annotated[Any, Depends(get_session, scope="function")]


def _key_file(request: Request) -> str:
    return getattr(request.app.state.settings, "system_settings_key_file", "")


@router.get("", response_model=NotificationChannelListResponse)
async def get_channels_list(request: Request, session: Session):
    return await list_channels(session, _key_file(request))


@router.post("", response_model=NotificationChannelItem, status_code=201)
async def post_channel(body: NotificationChannelInput, request: Request, session: Session):
    return await create_channel(session, _key_file(request), body)


@router.put("/{channel_id}", response_model=NotificationChannelItem)
async def put_channel(
    channel_id: EntityId, body: NotificationChannelInput, request: Request, session: Session
):
    return await update_channel(session, _key_file(request), channel_id, body)


@router.delete("/{channel_id}", status_code=204)
async def remove_channel(channel_id: EntityId, session: Session):
    await delete_channel(session, channel_id)
    return Response(status_code=204)


@router.post("/{channel_id}/test", response_model=NotificationChannelTestResponse, status_code=201)
async def post_test_channel(channel_id: EntityId, session: Session):
    return await test_channel(session, channel_id)
