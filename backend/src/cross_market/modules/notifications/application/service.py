import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError

from cross_market.modules.notifications.infrastructure.models import (
    InboxMessage,
    NotificationDelivery,
    NotificationOutbox,
    utcnow,
)
from cross_market.shared.exceptions import AppError

Adapter = Callable[..., Awaitable[None]]
IN_APP = "IN_APP"
EXTERNAL_CHANNELS = ("FEISHU", "FEISHU_APP", "BARK", "TELEGRAM", "EMAIL")
ALL_CHANNELS = (IN_APP, *EXTERNAL_CHANNELS)


async def _write_lock(session):
    connection = await session.connection()
    if connection.dialect.name == "sqlite":
        raw = await connection.get_raw_connection()
        if not raw.driver_connection.in_transaction:
            await session.execute(text("BEGIN IMMEDIATE"))


def _time(value):
    value = value or utcnow()
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("时间必须包含时区")
    return value.astimezone(UTC)


def _snapshot(event_id, title, body, payload):
    try:
        event_id = str(UUID(str(event_id)))
        if not isinstance(title, str) or not 1 <= len(title) <= 160:
            raise ValueError
        if not isinstance(body, str) or not 1 <= len(body) <= 2000:
            raise ValueError
        if not isinstance(payload, dict):
            raise ValueError
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        if len(encoded.encode("utf-8")) > 65536:
            raise ValueError
        payload = json.loads(encoded)
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise AppError(422, "NOTIFICATION_INVALID", "通知内容无效或超过长度限制") from exc
    return event_id, title, body, payload


def _target_key(channel: str, channel_id: str | None = None) -> str:
    return f"{channel}:{channel_id}" if channel_id else channel


async def _insert_outbox_row(
    session,
    *,
    event_id: str,
    channel: str,
    title: str,
    body: str,
    payload: dict,
    channel_id: str | None = None,
    channel_name: str | None = None,
    next_attempt_at=None,
) -> NotificationOutbox:
    tkey = _target_key(channel, channel_id)
    statement = select(NotificationOutbox).where(
        NotificationOutbox.event_id == event_id, NotificationOutbox.target_key == tkey
    )
    existing = await session.scalar(statement)
    if existing is not None:
        return existing
    kwargs = dict(
        event_id=event_id,
        channel=channel,
        channel_id=channel_id,
        channel_name=channel_name,
        target_key=tkey,
        title=title,
        body=body,
        payload=payload,
    )
    if next_attempt_at is not None:
        kwargs["next_attempt_at"] = next_attempt_at
    row = NotificationOutbox(**kwargs)
    try:
        async with session.begin_nested():
            session.add(row)
            await session.flush()
        return row
    except IntegrityError:
        existing = await session.scalar(statement.with_for_update())
        if existing is None:
            raise
        return existing


async def enqueue(
    session, event_id, title, body, payload, *, channel_ids: list[str] | None = None
) -> str:
    """写入站内行；若显式传入 channel_ids（非 None），同步写入对应渠道实例并禁止默认全广播。"""
    # 仅 dict 可浅拷贝；保留空列表等非 dict 原值交给 _snapshot 校验拒绝，None 兼容为空对象。
    raw_payload = (
        dict(payload) if isinstance(payload, dict) else ({} if payload is None else payload)
    )
    if channel_ids is not None and isinstance(raw_payload, dict):
        raw_payload["explicit_channels"] = True
    event_id, title, body, checked_payload = _snapshot(event_id, title, body, raw_payload)
    await _write_lock(session)
    statement = select(NotificationOutbox).where(
        NotificationOutbox.event_id == event_id, NotificationOutbox.target_key == IN_APP
    )
    existing = await session.scalar(statement)
    if existing is None:
        row = NotificationOutbox(
            event_id=event_id,
            channel=IN_APP,
            target_key=IN_APP,
            title=title,
            body=body,
            payload=checked_payload,
        )
        try:
            async with session.begin_nested():
                session.add(row)
                await session.flush()
            in_app_id = row.id
        except IntegrityError:
            existing = await session.scalar(statement.with_for_update())
            if existing is None:
                raise
            if (existing.title, existing.body, existing.payload) != (
                title,
                body,
                checked_payload,
            ):
                raise AppError(
                    409, "NOTIFICATION_EVENT_CONFLICT", "该事件已存在不同的通知内容"
                ) from None
            in_app_id = existing.id
    else:
        if (existing.title, existing.body, existing.payload) != (title, body, checked_payload):
            raise AppError(409, "NOTIFICATION_EVENT_CONFLICT", "该事件已存在不同的通知内容")
        in_app_id = existing.id

    if channel_ids:
        from cross_market.modules.notifications.application.channels_registry import (
            resolve_enabled_targets,
        )

        targets = await resolve_enabled_targets(session, channel_ids)
        for ctype, cid, cname in targets:
            await _insert_outbox_row(
                session,
                event_id=event_id,
                channel=ctype,
                channel_id=cid,
                channel_name=cname,
                title=title,
                body=body,
                payload=checked_payload,
            )
    return in_app_id


async def enqueue_single_channel(
    session,
    event_id: str,
    title: str,
    body: str,
    payload: dict,
    *,
    channel: str,
    channel_id: str,
    channel_name: str,
) -> str:
    """向单一命名渠道实例投递（如单渠道测试按钮）。"""
    if channel not in EXTERNAL_CHANNELS:
        raise AppError(422, "NOTIFICATION_CHANNELS_INVALID", "无效的外部通知渠道类型")
    tagged = {**(payload or {}), "explicit_channels": True}
    event_id, title, body, tagged = _snapshot(event_id, title, body, tagged)
    await _write_lock(session)
    row = await _insert_outbox_row(
        session,
        event_id=event_id,
        channel=channel,
        channel_id=channel_id,
        channel_name=channel_name,
        title=title,
        body=body,
        payload=tagged,
    )
    return row.id


async def enqueue_for_channel_ids(
    session,
    event_id: str,
    title: str,
    body: str,
    payload: dict,
    *,
    channel_ids: list[str],
    include_in_app: bool = False,
) -> list[str]:
    """按选定的通知渠道实例 ID 列表直接写入发件箱（支持同类型多实例并发投递）。"""
    from cross_market.modules.notifications.application.channels_registry import (
        resolve_enabled_targets,
    )

    targets = await resolve_enabled_targets(session, channel_ids)
    if not targets and not include_in_app:
        raise AppError(422, "NOTIFICATION_CHANNELS_INVALID", "所选通知渠道未启用或不存在")
    tagged = {**(payload or {}), "explicit_channels": True}
    event_id, title, body, tagged = _snapshot(event_id, title, body, tagged)
    await _write_lock(session)
    ids: list[str] = []
    if include_in_app:
        row = await _insert_outbox_row(
            session,
            event_id=event_id,
            channel=IN_APP,
            title=title,
            body=body,
            payload=tagged,
        )
        ids.append(row.id)
    for ctype, cid, cname in targets:
        row = await _insert_outbox_row(
            session,
            event_id=event_id,
            channel=ctype,
            channel_id=cid,
            channel_name=cname,
            title=title,
            body=body,
            payload=tagged,
        )
        ids.append(row.id)
    return ids


async def enqueue_for_channels(
    session, event_id, title, body, payload, channels
) -> list[str]:
    """按显式指定渠道类型直接写入发件箱（兼容旧按类型配置）。"""
    ordered = list(dict.fromkeys(channels))
    if not ordered or any(channel not in ALL_CHANNELS for channel in ordered):
        raise AppError(422, "NOTIFICATION_CHANNELS_INVALID", "至少选择一个有效的通知渠道")
    tagged_payload = {**(payload or {}), "explicit_channels": True}
    event_id, title, body, tagged_payload = _snapshot(event_id, title, body, tagged_payload)
    await _write_lock(session)
    outbox_ids: list[str] = []
    for channel in ordered:
        row = await _insert_outbox_row(
            session,
            event_id=event_id,
            channel=channel,
            title=title,
            body=body,
            payload=tagged_payload,
        )
        outbox_ids.append(row.id)
    return outbox_ids


def schedule_expiry_error(payload, now):
    """定时提醒仅在有效期内投递；缺失或畸形时间禁止迟到入箱。"""
    if payload.get("kind") != "SCHEDULE_REMINDER":
        return None
    try:
        expires_at = _time(datetime.fromisoformat(payload["expires_at"]))
        scheduled_at = _time(datetime.fromisoformat(payload["scheduled_at"]))
        if expires_at <= scheduled_at or now < scheduled_at:
            return "SCHEDULE_WINDOW_INVALID"
        return "SCHEDULE_EXPIRED" if now >= expires_at else None
    except (KeyError, TypeError, ValueError, OverflowError):
        return "SCHEDULE_WINDOW_INVALID"


async def deliver_in_app(session, outbox, now):
    existing = await session.scalar(select(InboxMessage).where(InboxMessage.outbox_id == outbox.id))
    if existing is None:
        session.add(
            InboxMessage(
                outbox_id=outbox.id,
                event_id=outbox.event_id,
                title=outbox.title,
                body=outbox.body,
                payload=outbox.payload,
                created_at=now,
            )
        )
        await session.flush()


async def _expire(session, row, now, code):
    row.status, row.last_error = "EXPIRED", code
    row.attempts += 1
    session.add(
        NotificationDelivery(
            outbox_id=row.id,
            attempt=row.attempts,
            status="EXPIRED",
            error_code=code,
            created_at=now,
        )
    )
    await session.flush()


async def _record(session, row, now, error):
    """记录一次投递尝试；失败按指数退避，用尽次数后进入 DEAD。"""
    row.attempts += 1
    if error is None:
        row.status, row.sent_at, row.last_error = "SENT", now, None
    else:
        row.last_error = error
        row.status = "DEAD" if row.attempts >= row.max_attempts else "RETRY"
        row.next_attempt_at = now + timedelta(seconds=min(300, 2 ** min(row.attempts, 9)))
    session.add(
        NotificationDelivery(
            outbox_id=row.id,
            attempt=row.attempts,
            status="SENT" if error is None else "FAILED",
            error_code=error,
            created_at=now,
        )
    )
    await session.flush()


async def _fan_out(session, row, channels, *, channel_targets=()):
    """为默认外部渠道派生发件箱行；优先按多实例 channel_targets 派生，兼容按类型 channels。"""
    if channel_targets:
        for ctype, cid, cname in channel_targets:
            if ctype not in EXTERNAL_CHANNELS:
                raise ValueError("未知的外部通知渠道")
            await _insert_outbox_row(
                session,
                event_id=row.event_id,
                channel=ctype,
                channel_id=cid,
                channel_name=cname,
                title=row.title,
                body=row.body,
                payload=row.payload,
                next_attempt_at=row.next_attempt_at,
            )
        return
    for channel in channels:
        if channel not in EXTERNAL_CHANNELS:
            raise ValueError("未知的外部通知渠道")
        await _insert_outbox_row(
            session,
            event_id=row.event_id,
            channel=channel,
            title=row.title,
            body=row.body,
            payload=row.payload,
            next_attempt_at=row.next_attempt_at,
        )


async def dispatch_pending(
    session,
    now=None,
    limit=50,
    *,
    adapter: Adapter | None = None,
    channels=(),
    channel_targets=(),
) -> dict:
    """站内写入在调用者事务中执行；Worker提交前再次核对所有权。

    只处理站内行。首次处理某事件时为 channels 中的外部渠道派生发件箱行，
    之后配置变化或人工重试都不再派生。
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError("limit 必须为 1 到 500 的整数")
    supplied_now = now
    now = _time(now)
    await _write_lock(session)
    # channel 相等条件必须保留：配合 ix_alert_outbox_channel_due，
    # 让 FOR UPDATE SKIP LOCKED 只锁定本渠道行。
    rows = (
        await session.scalars(
            select(NotificationOutbox)
            .where(
                NotificationOutbox.channel == IN_APP,
                NotificationOutbox.status.in_(("PENDING", "RETRY")),
                NotificationOutbox.next_attempt_at <= now,
            )
            .order_by(NotificationOutbox.next_attempt_at, NotificationOutbox.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
    ).all()
    result = {"sent": 0, "failed": 0, "pending": 0}
    for row in rows:
        # 生产每条在获得行锁后读取时钟，排队等待不能延长有效窗口。
        now = _time(supplied_now)
        expiry_error = schedule_expiry_error(row.payload, now)
        if expiry_error:
            await _expire(session, row, now, expiry_error)
            continue
        if (
            row.attempts == 0
            and (channel_targets or channels)
            and not row.payload.get("explicit_channels")
        ):
            await _fan_out(session, row, channels, channel_targets=channel_targets)
        error = None
        try:
            async with session.begin_nested():
                await (adapter or deliver_in_app)(session, row, now)
                await session.flush()
        except Exception as exc:
            # 不保留异常正文，避免把驱动参数或敏感内容写入公开接口。
            error = type(exc).__name__[:160]
        await _record(session, row, now, error)
        result["sent" if error is None else "failed"] += 1
    result["pending"] = await session.scalar(
        select(func.count())
        .select_from(NotificationOutbox)
        .where(
            NotificationOutbox.channel == IN_APP,
            NotificationOutbox.status.in_(("PENDING", "RETRY")),
        )
    )
    return result


async def dispatch_channel_one(session, channel, send, now=None) -> str | None:
    """投递一条到期的外部渠道通知，返回 sent / failed / expired；无到期记录返回 None。

    调用者应让每条独占一个事务。外部发送不可回滚：发送成功后若事务未能提交，
    下次会再发一次，所以外部渠道是“至少一次”，可能重复。
    """
    if channel not in EXTERNAL_CHANNELS:
        raise ValueError("未知的外部通知渠道")
    supplied_now = now
    now = _time(now)
    await _write_lock(session)
    # channel 相等条件必须保留：配合 ix_alert_outbox_channel_due，
    # 让 FOR UPDATE SKIP LOCKED 只锁定本渠道行。
    row = await session.scalar(
        select(NotificationOutbox)
        .where(
            NotificationOutbox.channel == channel,
            NotificationOutbox.status.in_(("PENDING", "RETRY")),
            NotificationOutbox.next_attempt_at <= now,
        )
        .order_by(NotificationOutbox.next_attempt_at, NotificationOutbox.id)
        .limit(1)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    if row is None:
        return None
    now = _time(supplied_now)
    expiry_error = schedule_expiry_error(row.payload, now)
    if expiry_error:
        await _expire(session, row, now, expiry_error)
        return "expired"
    error = None
    try:
        if row.channel_id:
            await send(channel, row.title, row.body, row.payload, channel_id=row.channel_id)
        else:
            await send(channel, row.title, row.body, row.payload)
    except Exception as exc:
        # 渠道适配器只给出固定格式的代码；其他异常只保留类型名。
        error = str(getattr(exc, "code", "") or type(exc).__name__)[:160]
    await _record(session, row, now, error)
    return "sent" if error is None else "failed"


async def get_outbox(session, outbox_id, *, lock=False):
    query = select(NotificationOutbox).where(NotificationOutbox.id == outbox_id)
    if lock:
        await _write_lock(session)
        query = query.with_for_update().execution_options(populate_existing=True)
    row = await session.scalar(query)
    if row is None:
        raise AppError(404, "NOTIFICATION_NOT_FOUND", "通知不存在")
    return row


async def retry_outbox(session, outbox_id):
    row = await get_outbox(session, outbox_id, lock=True)
    if row.status not in ("PENDING", "DEAD", "RETRY"):
        raise AppError(409, "NOTIFICATION_RETRY_NOT_ALLOWED", "当前通知不允许重试")
    if schedule_expiry_error(row.payload, utcnow()):
        raise AppError(409, "NOTIFICATION_EXPIRED", "定时提醒已过期或有效期无效，不能重试")
    if row.status == "PENDING":
        return row
    row.status, row.next_attempt_at = "PENDING", utcnow()
    row.max_attempts = row.attempts + 5
    await session.flush()
    return row


async def list_inbox(session, page, page_size, unread_only=False):
    filters = [InboxMessage.read_at.is_(None)] if unread_only else []
    total = await session.scalar(select(func.count()).select_from(InboxMessage).where(*filters))
    unread = await session.scalar(
        select(func.count()).select_from(InboxMessage).where(InboxMessage.read_at.is_(None))
    )
    items = (
        await session.scalars(
            select(InboxMessage)
            .where(*filters)
            .order_by(InboxMessage.created_at.desc(), InboxMessage.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    return dict(items=items, total=total, page=page, page_size=page_size, unread_count=unread)


async def mark_read(session, message_id):
    await _write_lock(session)
    row = await session.scalar(
        select(InboxMessage)
        .where(InboxMessage.id == message_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise AppError(404, "NOTIFICATION_NOT_FOUND", "通知不存在")
    if row.read_at is None:
        row.read_at = utcnow()
        await session.flush()
    return row


async def read_all(session):
    await _write_lock(session)
    result = await session.execute(
        update(InboxMessage).where(InboxMessage.read_at.is_(None)).values(read_at=utcnow())
    )
    return {"updated": result.rowcount}


async def list_outbox(session, page, page_size, status=None, channel=None):
    filters = [NotificationOutbox.status == status] if status else []
    if channel:
        filters.append(NotificationOutbox.channel == channel)
    total = await session.scalar(
        select(func.count()).select_from(NotificationOutbox).where(*filters)
    )
    items = (
        await session.scalars(
            select(NotificationOutbox)
            .where(*filters)
            .order_by(NotificationOutbox.created_at.desc(), NotificationOutbox.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    return dict(items=items, total=total, page=page, page_size=page_size)


async def list_deliveries(session, outbox_id):
    await get_outbox(session, outbox_id)
    items = (
        await session.scalars(
            select(NotificationDelivery)
            .where(NotificationDelivery.outbox_id == outbox_id)
            .order_by(NotificationDelivery.attempt)
        )
    ).all()
    return {"items": items}
