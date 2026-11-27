from datetime import UTC, date, datetime

from fastapi import APIRouter, Depends, HTTPException, Request

from cross_market.modules.market_calendar.application.schemas import (
    CalendarSessionResponse,
    Exchange,
    MarketCalendarStatusesResponse,
)
from cross_market.shared.exceptions import BUSINESS_ERROR_RESPONSES
from cross_market.shared.security import require_token

router = APIRouter(
    tags=["market-calendar"],
    dependencies=[Depends(require_token)],
    responses=BUSINESS_ERROR_RESPONSES,
)


@router.get("/api/v1/market-calendar/session", response_model=CalendarSessionResponse)
async def session(request: Request, exchange: Exchange, session_date: date):
    if set(request.query_params) - {"exchange", "session_date"}:
        raise HTTPException(status_code=422, detail="仅支持exchange和session_date查询参数")
    return request.app.state.market_calendar.get_session(exchange, session_date, datetime.now(UTC))


@router.get("/api/v1/market-calendar/statuses", response_model=MarketCalendarStatusesResponse)
async def statuses(request: Request, exchange: Exchange | None = None):
    checked_at = datetime.now(UTC)
    service = request.app.state.market_calendar
    exchanges = [exchange] if exchange is not None else list(Exchange)
    return MarketCalendarStatusesResponse(
        statuses=[service.get_status(item, checked_at) for item in exchanges],
        checked_at=checked_at,
    )
