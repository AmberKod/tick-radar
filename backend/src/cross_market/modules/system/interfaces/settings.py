from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response

from cross_market.modules.system.application.channel_settings import (
    ChannelName,
    ChannelSettingsInput,
    ChannelSettingsList,
    ChannelSettingsResponse,
    delete_channel_settings,
    read_channel_settings,
    read_one_channel_settings,
    save_channel_settings,
)
from cross_market.modules.system.application.exchange_account_settings import (
    BinanceAccountSettingsInput,
    BinanceAccountSettingsResponse,
    BitgetAccountSettingsInput,
    BitgetAccountSettingsResponse,
    delete_binance_account_settings,
    delete_bitget_account_settings,
    read_binance_account_settings,
    read_bitget_account_settings,
    save_binance_account_settings,
    save_bitget_account_settings,
)
from cross_market.modules.system.application.mail_settings import (
    EmailSettingsInput,
    EmailSettingsResponse,
    delete_email_settings,
    read_email_settings,
    save_email_settings,
)
from cross_market.shared.database import get_session
from cross_market.shared.exceptions import BUSINESS_ERROR_RESPONSES
from cross_market.shared.security import require_token

router = APIRouter(
    prefix="/api/v1/system/settings",
    tags=["system settings"],
    dependencies=[Depends(require_token)],
    responses=BUSINESS_ERROR_RESPONSES,
)
Session = Annotated[Any, Depends(get_session, scope="function")]


@router.get("/email", response_model=EmailSettingsResponse)
async def read_email(request: Request, session: Session):
    return await read_email_settings(session, request.app.state.settings.system_settings_key_file)


@router.put("/email", response_model=EmailSettingsResponse)
async def write_email(data: EmailSettingsInput, request: Request, session: Session):
    return await save_email_settings(
        session, request.app.state.settings.system_settings_key_file, data
    )


@router.delete("/email", status_code=204)
async def delete_email(session: Session):
    await delete_email_settings(session)
    return Response(status_code=204)


@router.get("/channels", response_model=ChannelSettingsList)
async def read_channels(request: Request, session: Session):
    return await read_channel_settings(session, request.app.state.settings.system_settings_key_file)


@router.get("/channels/{channel}", response_model=ChannelSettingsResponse)
async def read_channel(channel: ChannelName, request: Request, session: Session):
    return await read_one_channel_settings(
        session, request.app.state.settings.system_settings_key_file, channel
    )


@router.put("/channels/{channel}", response_model=ChannelSettingsResponse)
async def write_channel(
    channel: ChannelName, data: ChannelSettingsInput, request: Request, session: Session
):
    return await save_channel_settings(
        session, request.app.state.settings.system_settings_key_file, channel, data
    )


@router.delete("/channels/{channel}", status_code=204)
async def delete_channel(channel: ChannelName, session: Session):
    await delete_channel_settings(session, channel)
    return Response(status_code=204)


@router.get("/exchange/bitget", response_model=BitgetAccountSettingsResponse)
async def read_bitget_account(session: Session):
    return await read_bitget_account_settings(session)


@router.put("/exchange/bitget", response_model=BitgetAccountSettingsResponse)
async def write_bitget_account(
    data: BitgetAccountSettingsInput, request: Request, session: Session
):
    result = await save_bitget_account_settings(
        session, request.app.state.settings.system_settings_key_file, data
    )
    service = getattr(request.app.state, "exchange_account_service", None)
    if service is not None:
        await service.invalidate_cache()
    return result


@router.delete("/exchange/bitget", status_code=204)
async def delete_bitget_account(request: Request, session: Session):
    await delete_bitget_account_settings(session)
    service = getattr(request.app.state, "exchange_account_service", None)
    if service is not None:
        await service.invalidate_cache()
    return Response(status_code=204)


@router.get("/exchange/binance", response_model=BinanceAccountSettingsResponse)
async def read_binance_account(session: Session):
    return await read_binance_account_settings(session)


@router.put("/exchange/binance", response_model=BinanceAccountSettingsResponse)
async def write_binance_account(
    data: BinanceAccountSettingsInput, request: Request, session: Session
):
    result = await save_binance_account_settings(
        session, request.app.state.settings.system_settings_key_file, data
    )
    service = getattr(request.app.state, "exchange_account_binance_service", None)
    if service is not None:
        await service.invalidate_cache()
    return result


@router.delete("/exchange/binance", status_code=204)
async def delete_binance_account(request: Request, session: Session):
    await delete_binance_account_settings(session)
    service = getattr(request.app.state, "exchange_account_binance_service", None)
    if service is not None:
        await service.invalidate_cache()
    return Response(status_code=204)
