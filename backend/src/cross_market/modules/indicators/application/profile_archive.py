"""不可变参数档案与按实际市场固定的默认版本，均仅显式操作。"""

import hashlib
import json
from datetime import UTC, datetime
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import func, insert, select, update

from cross_market.modules.indicators.application.profile_archive_schemas import (
    ProfileDefaultResponse,
    ProfileRevisionPage,
    ProfileRevisionResponse,
)
from cross_market.modules.indicators.application.profile_schemas import ProfileResponse
from cross_market.modules.indicators.infrastructure.models import (
    IndicatorProfileDefault,
    IndicatorProfileRevision,
)
from cross_market.shared.exceptions import AppError

REVISIONS = IndicatorProfileRevision.__table__
DEFAULTS = IndicatorProfileDefault.__table__


def snapshot_hash(snapshot):
    return hashlib.sha256(
        json.dumps(
            snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode()
    ).hexdigest()


def utc(value):
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def decode(row):
    try:
        snapshot = row["snapshot"]
        if snapshot_hash(snapshot) != row["snapshot_sha256"]:
            raise ValueError
        profile = ProfileResponse.model_validate(snapshot)
        if profile.id != row["profile_id"] or profile.version != row["version"]:
            raise ValueError
        expected_algorithm = "daily-v1" if profile.timeframe == "day" else "m15-v1"
        canonical = json.dumps(
            profile.parameters.model_dump(), sort_keys=True, separators=(",", ":")
        )
        if (
            profile.algorithm_version != expected_algorithm
            or hashlib.sha256(canonical.encode()).hexdigest() != profile.parameter_hash
        ):
            raise ValueError
        return ProfileRevisionResponse(
            revision_id=row["id"],
            profile=profile,
            archived_at=utc(row["archived_at"]),
            action=row["action"],
            snapshot_sha256=row["snapshot_sha256"],
        )
    except (TypeError, ValueError, KeyError, ValidationError):
        raise AppError(503, "PROFILE_REVISION_CORRUPTED", "指标历史版本完整性校验失败") from None


async def append_revision(session, profile, action):
    snapshot = profile.model_dump(mode="json")
    await session.execute(
        insert(REVISIONS).values(
            id=str(uuid4()),
            profile_id=profile.id,
            version=profile.version,
            snapshot=snapshot,
            snapshot_sha256=snapshot_hash(snapshot),
            action=action,
            archived_at=datetime.now(UTC),
        )
    )


async def get_revision(session, profile_id, version):
    row = (
        (
            await session.execute(
                select(REVISIONS).where(
                    REVISIONS.c.profile_id == profile_id, REVISIONS.c.version == version
                )
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise AppError(404, "PROFILE_REVISION_NOT_FOUND", "该历史版本未归档")
    return decode(row)


async def list_revisions(session, profile_id, page=1, page_size=20):
    where = REVISIONS.c.profile_id == profile_id
    total = await session.scalar(select(func.count()).select_from(REVISIONS).where(where))
    if not total:
        raise AppError(404, "PROFILE_REVISION_NOT_FOUND", "该配置尚无归档版本")
    rows = (
        (
            await session.execute(
                select(REVISIONS)
                .where(where)
                .order_by(REVISIONS.c.version.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
        .mappings()
        .all()
    )
    return ProfileRevisionPage(
        items=[decode(row) for row in rows], total=total, page=page, page_size=page_size
    )


def context_key(context):
    return f"{context.timeframe}:{context.price_adjustment}:{context.market}"


def compatible(profile, context):
    return (
        profile.timeframe == context.timeframe
        and profile.price_adjustment == context.price_adjustment
        and profile.market_scope in ("ALL", context.market)
        and profile.algorithm_version == ("daily-v1" if context.timeframe == "day" else "m15-v1")
    )


async def get_default(session, context):
    row = (
        (
            await session.execute(
                select(DEFAULTS).where(DEFAULTS.c.context_key == context_key(context))
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise AppError(503, "PROFILE_DEFAULT_CONTEXT_MISSING", "默认配置上下文尚未初始化")
    pinned = None
    if row["revision_id"]:
        archived = (
            (await session.execute(select(REVISIONS).where(REVISIONS.c.id == row["revision_id"])))
            .mappings()
            .first()
        )
        if archived is None:
            raise AppError(503, "PROFILE_REVISION_CORRUPTED", "默认版本档案缺失")
        pinned = decode(archived)
        if not compatible(pinned.profile, context):
            raise AppError(503, "PROFILE_REVISION_CORRUPTED", "默认版本与上下文不兼容")
    return ProfileDefaultResponse(
        context=context,
        revision=row["revision"],
        status="PINNED" if pinned else "UNSET",
        pinned=pinned,
        updated_at=utc(row["updated_at"]) if row["updated_at"] else None,
    )


async def change_default(session, body, *, clear=False):
    from cross_market.modules.indicators.application.profile_archive_schemas import ProfileContext

    context = ProfileContext(**body.model_dump(include={"timeframe", "price_adjustment", "market"}))
    revision_id = None
    if not clear:
        archived = await get_revision(session, body.profile_id, body.profile_version)
        if not compatible(archived.profile, context):
            raise AppError(422, "PROFILE_CONTEXT_MISMATCH", "历史版本与当前市场、周期或复权不匹配")
        revision_id = archived.revision_id
    result = await session.execute(
        update(DEFAULTS)
        .where(
            DEFAULTS.c.context_key == context_key(context),
            DEFAULTS.c.revision == body.expected_revision,
        )
        .values(
            revision=body.expected_revision + 1,
            revision_id=revision_id,
            updated_at=datetime.now(UTC),
        )
    )
    if result.rowcount != 1:
        raise AppError(409, "DEFAULT_VERSION_CONFLICT", "该市场默认配置已变更，请刷新后重试")
    # 同事务能读取自身写入；目标档案已在CAS前读取且不可变，不刷新RR读视图。
    return await get_default(session, context)
