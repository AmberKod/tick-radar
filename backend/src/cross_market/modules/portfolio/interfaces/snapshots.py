from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request

from cross_market.modules.portfolio.application import historical_snapshot, returns, snapshots
from cross_market.modules.portfolio.application.snapshot_schemas import (
    BackfillCandidatesResponse,
    ObservationSnapshot,
    PortfolioReturns,
    SnapshotBackfillCreate,
    SnapshotCreate,
    SnapshotPage,
)
from cross_market.shared.database import get_session
from cross_market.shared.exceptions import BUSINESS_ERROR_RESPONSES
from cross_market.shared.identifiers import EntityId
from cross_market.shared.security import require_token

router = APIRouter(
    prefix="/api/v1/portfolio/snapshots",
    tags=["portfolio"],
    dependencies=[Depends(require_token)],
    responses=BUSINESS_ERROR_RESPONSES,
)
Session = Annotated[Any, Depends(get_session, scope="function")]


@router.post("", response_model=ObservationSnapshot, status_code=201)
async def create(body: SnapshotCreate, request: Request, session: Session):
    return await snapshots.create_snapshot(session, body, request.app.state.quote_service)


@router.post("/backfill", response_model=ObservationSnapshot, status_code=201)
async def backfill(body: SnapshotBackfillCreate, request: Request, session: Session):
    return await historical_snapshot.backfill_snapshot(
        session,
        body,
        request.app.state.market_calendar,
        request.app.state.history_service,
    )


@router.get("/backfill/candidates", response_model=BackfillCandidatesResponse)
async def backfill_candidates(
    request: Request,
    session: Session,
    base_currency: Literal["CNY", "HKD", "USD"] = Query("CNY"),
    limit: int = Query(5, ge=1, le=10),
):
    return await historical_snapshot.backfill_candidates(
        session, base_currency, request.app.state.market_calendar, limit
    )


@router.get("", response_model=SnapshotPage)
async def list_snapshots(
    session: Session,
    base_currency: Literal["CNY", "HKD", "USD"] = Query("CNY"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    return await snapshots.list_snapshots(session, base_currency, page, page_size)


@router.get("/returns/analysis", response_model=PortfolioReturns)
async def get_returns(
    session: Session,
    base_currency: Literal["CNY", "HKD", "USD"] = Query("CNY"),
):
    return await returns.portfolio_returns(session, base_currency)


@router.get("/{snapshot_id}", response_model=ObservationSnapshot)
async def get_snapshot(snapshot_id: EntityId, session: Session):
    return await snapshots.get_snapshot(session, snapshot_id)
