from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request

from cross_market.modules.portfolio.application.consolidated import value_portfolio
from cross_market.modules.portfolio.application.consolidated_schemas import (
    ConsolidatedValuationResponse,
)
from cross_market.shared.database import get_session
from cross_market.shared.exceptions import BUSINESS_ERROR_RESPONSES
from cross_market.shared.security import require_token

router = APIRouter(
    prefix="/api/v1/portfolio",
    tags=["portfolio"],
    dependencies=[Depends(require_token)],
    responses=BUSINESS_ERROR_RESPONSES,
)
Session = Annotated[Any, Depends(get_session, scope="function")]


@router.get("/valuation", response_model=ConsolidatedValuationResponse)
async def valuation(
    request: Request,
    session: Session,
    base_currency: Literal["CNY", "HKD", "USD"] = Query("CNY"),
):
    return await value_portfolio(session, request.app.state.quote_service, base_currency)
