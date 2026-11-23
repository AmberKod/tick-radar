from fastapi import APIRouter, Depends, Request

from cross_market.modules.portfolio.application.close_preview import preview_close
from cross_market.modules.portfolio.application.close_schemas import (
    ClosePreviewRequest,
    ClosePreviewResponse,
)
from cross_market.shared.exceptions import BUSINESS_ERROR_RESPONSES
from cross_market.shared.security import require_token

router = APIRouter(
    prefix="/api/v1/portfolio",
    tags=["portfolio"],
    dependencies=[Depends(require_token)],
    responses=BUSINESS_ERROR_RESPONSES,
)


@router.post("/close-preview", response_model=ClosePreviewResponse)
async def close_preview(body: ClosePreviewRequest, request: Request):
    return await preview_close(
        body,
        request.app.state.market_calendar,
        request.app.state.history_service,
    )
