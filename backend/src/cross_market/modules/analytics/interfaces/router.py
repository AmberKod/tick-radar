from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request

from cross_market.modules.analytics.application import service
from cross_market.modules.analytics.application.schemas import AnalyticsOverviewResponse, Currency
from cross_market.shared.database import get_session
from cross_market.shared.exceptions import BUSINESS_ERROR_RESPONSES
from cross_market.shared.security import require_token

router = APIRouter(
    prefix="/api/v1/analytics",
    tags=["analytics"],
    dependencies=[Depends(require_token)],
    responses=BUSINESS_ERROR_RESPONSES,
)
Session = Annotated[Any, Depends(get_session, scope="function")]


@router.get("/overview", response_model=AnalyticsOverviewResponse)
async def analytics_overview(
    request: Request,
    session: Session,
    base_currency: Annotated[Currency, Query()] = "CNY",
    snapshot_limit: Annotated[int, Query(ge=2, le=100)] = 60,
):
    return await service.get_overview(
        session,
        request.app.state.quote_service,
        base_currency=base_currency,
        snapshot_limit=snapshot_limit,
    )
