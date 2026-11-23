from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request

from cross_market.modules.portfolio.application import fx
from cross_market.modules.portfolio.application.fx_schemas import (
    FxHistoryResponse,
    FxLatestResponse,
    FxReferenceRequest,
    FxReferenceResponse,
)
from cross_market.shared.database import get_session
from cross_market.shared.exceptions import BUSINESS_ERROR_RESPONSES, ErrorResponse
from cross_market.shared.security import require_token

router = APIRouter(
    prefix="/api/v1/portfolio/fx",
    tags=["portfolio"],
    dependencies=[Depends(require_token)],
    responses=BUSINESS_ERROR_RESPONSES,
)
Session = Annotated[Any, Depends(get_session, scope="function")]


@router.get("/latest", response_model=FxLatestResponse)
async def get_latest(session: Session):
    return await fx.latest(session)


@router.get("/history", response_model=FxHistoryResponse)
async def get_history(
    session: Session,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    return await fx.history(session, page, page_size)


@router.post(
    "/reference",
    response_model=FxReferenceResponse,
    responses={429: {"model": ErrorResponse}, 502: {"model": ErrorResponse}},
)
async def archive_reference(body: FxReferenceRequest, request: Request, session: Session):
    return await request.app.state.fx_service.archive_reference(session, body.reference_date)


@router.post(
    "/refresh",
    response_model=FxLatestResponse,
    responses={429: {"model": ErrorResponse}, 502: {"model": ErrorResponse}},
)
async def refresh(request: Request, session: Session):
    return await request.app.state.fx_service.refresh(session)
