from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from cross_market.modules.alerts.interfaces.router import router as alerts_router
from cross_market.modules.alerts.interfaces.schedules import router as schedules_router
from cross_market.modules.exchange_quotes.interfaces.router import (
    router as exchange_quotes_router,
)
from cross_market.modules.indicators.interfaces.profile_archive import (
    router as profile_archive_router,
)
from cross_market.modules.indicators.interfaces.profiles import router as profiles_router
from cross_market.modules.indicators.interfaces.router import router as indicators_router
from cross_market.modules.market_calendar.interfaces.router import router as calendar_router
from cross_market.modules.market_data.interfaces.events import router as market_events_router
from cross_market.modules.market_data.interfaces.router import router as market_router
from cross_market.modules.notifications.interfaces.router import router as notifications_router
from cross_market.modules.portfolio.interfaces.as_of import router as as_of_router
from cross_market.modules.portfolio.interfaces.close_preview import router as close_preview_router
from cross_market.modules.portfolio.interfaces.consolidated import router as consolidated_router
from cross_market.modules.portfolio.interfaces.fx import router as fx_router
from cross_market.modules.portfolio.interfaces.router import router as portfolio_router
from cross_market.modules.portfolio.interfaces.snapshots import router as snapshots_router
from cross_market.modules.portfolio.interfaces.transfers import router as transfers_router
from cross_market.modules.portfolio.interfaces.valuation import router as valuation_router
from cross_market.modules.securities.interfaces.router import router as securities_router
from cross_market.modules.system.interfaces.router import router
from cross_market.modules.watchlist.interfaces.router import router as watchlist_router
from cross_market.shared.security import require_token

auth_router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


class SessionStatus(BaseModel):
    authenticated: Literal[True] = True


@auth_router.get("/session", response_model=SessionStatus, dependencies=[Depends(require_token)])
async def auth_session():
    return {"authenticated": True}


def register_modules(app):
    app.include_router(router)
    app.include_router(auth_router)
    app.include_router(securities_router)
    app.include_router(watchlist_router)
    app.include_router(market_router)
    app.include_router(exchange_quotes_router)
    app.include_router(market_events_router)
    app.include_router(calendar_router)
    app.include_router(indicators_router)
    app.include_router(profiles_router)
    app.include_router(profile_archive_router)
    app.include_router(portfolio_router)
    app.include_router(as_of_router)
    app.include_router(close_preview_router)
    app.include_router(consolidated_router)
    app.include_router(snapshots_router)
    app.include_router(fx_router)
    app.include_router(transfers_router)
    app.include_router(valuation_router)
    app.include_router(alerts_router)
    app.include_router(schedules_router)
    app.include_router(notifications_router)
