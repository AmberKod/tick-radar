from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response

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
