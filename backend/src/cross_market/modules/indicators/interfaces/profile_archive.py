from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from cross_market.modules.indicators.application import profile_archive
from cross_market.modules.indicators.application.profile_archive_schemas import (
    ProfileContext,
    ProfileDefaultClear,
    ProfileDefaultResponse,
    ProfileDefaultSet,
    ProfileRevisionPage,
    ProfileRevisionResponse,
)
from cross_market.shared.database import get_session
from cross_market.shared.exceptions import BUSINESS_ERROR_RESPONSES
from cross_market.shared.identifiers import EntityId
from cross_market.shared.security import require_token

router = APIRouter(
    prefix="/api/v1/indicators",
    tags=["indicator-profiles"],
    dependencies=[Depends(require_token)],
    responses=BUSINESS_ERROR_RESPONSES,
)
Session = Annotated[Any, Depends(get_session, scope="function")]


@router.get("/profile-default", response_model=ProfileDefaultResponse)
async def get_default(context: Annotated[ProfileContext, Query()], session: Session):
    return await profile_archive.get_default(session, context)


@router.put("/profile-default", response_model=ProfileDefaultResponse)
async def set_default(body: ProfileDefaultSet, session: Session):
    return await profile_archive.change_default(session, body)


@router.post("/profile-default/clear", response_model=ProfileDefaultResponse)
async def clear_default(body: ProfileDefaultClear, session: Session):
    return await profile_archive.change_default(session, body, clear=True)


@router.get("/profiles/{profile_id}/versions", response_model=ProfileRevisionPage)
async def list_versions(
    profile_id: EntityId,
    session: Session,
    page: Annotated[int, Query(ge=1, le=1000000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
):
    return await profile_archive.list_revisions(session, profile_id, page, page_size)


@router.get("/profiles/{profile_id}/versions/{version}", response_model=ProfileRevisionResponse)
async def get_version(profile_id: EntityId, version: int, session: Session):
    if not 1 <= version <= 2147483647:
        from cross_market.shared.exceptions import AppError

        raise AppError(422, "VALIDATION_ERROR", "版本超出范围")
    return await profile_archive.get_revision(session, profile_id, version)
