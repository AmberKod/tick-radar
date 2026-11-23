from typing import Annotated, Any

from fastapi import APIRouter, Depends

from cross_market.modules.portfolio.application.as_of import get_as_of
from cross_market.modules.portfolio.application.as_of_schemas import AsOfRequest, AsOfResponse
from cross_market.shared.database import get_session
from cross_market.shared.exceptions import BUSINESS_ERROR_RESPONSES
from cross_market.shared.identifiers import EntityId
from cross_market.shared.security import require_token

router = APIRouter(
    prefix="/api/v1/portfolio/accounts",
    tags=["portfolio"],
    dependencies=[Depends(require_token)],
    responses=BUSINESS_ERROR_RESPONSES,
)
Session = Annotated[Any, Depends(get_session, scope="function")]


@router.post("/{account_id}/as-of", response_model=AsOfResponse)
async def as_of(account_id: EntityId, body: AsOfRequest, session: Session):
    return await get_as_of(session, account_id, body)
