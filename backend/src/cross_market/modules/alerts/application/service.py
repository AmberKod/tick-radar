from dataclasses import asdict, replace
from datetime import UTC, datetime

from cross_market.modules.alerts.application.evaluation import (
    evaluate_quote,
    position_snapshot,
    rule_position,
)
from cross_market.modules.alerts.application.schemas import (
    AlertEventPage,
    AlertEventResponse,
    AlertPreviewResponse,
    AlertRuleResponse,
    AlertStateResponse,
)
from cross_market.modules.alerts.application.smart_indicators import (
    fetch_indicator_snapshot,
    rule_needs_indicators,
)
from cross_market.modules.alerts.domain.engine import State, clear_baseline
from cross_market.modules.alerts.infrastructure import repository as repo
from cross_market.modules.alerts.infrastructure.models import AlertRule, AlertRuleState
from cross_market.modules.notifications.application.channels_registry import validate_channel_ids
from cross_market.modules.portfolio.application.accounts import get_account
from cross_market.modules.securities.application.service import get_securities, get_security
from cross_market.shared.exceptions import AppError


def verify_mode(body):
    if body.mode == "REALTIME" and body.enabled:
        raise AppError(422, "REALTIME_NOT_VERIFIED", "来源时效未经验证，不能启用实时提醒")


def verify_asset_class(body, security):
    """CX 标的规则准入校验：仅允许永续价格穿越观察规则，禁止日涨跌幅、持仓盈亏与未实测 SPOT。"""
    if getattr(security, "asset_class", "EQUITY") == "EQUITY":
        return
    if security.security_type != "STOCK_PERP" or security.asset_class != "EXCHANGE_DERIVATIVE":
        raise AppError(
            422,
            "CX_RULE_UNSUPPORTED",
            "代币化现货公开端点尚未实测，暂不支持创建或启用观察规则",
        )
    if not body.rule_type.startswith("PRICE_CROSS_"):
        raise AppError(
            422,
            "CX_RULE_TYPE_UNSUPPORTED",
            "加密平台标的为7×24且不进账本，仅支持价格上穿/下穿观察规则，不支持日涨跌幅与持仓盈亏规则",
        )


async def verify_account(session, body, security):
    """持仓盈亏规则要求账户存在且记账币种与证券一致；不要求当前已有持仓。"""
    if body.account_id is None:
        return
    owner = await get_account(session, body.account_id)
    if owner.currency != security.currency:
        raise AppError(422, "ALERT_ACCOUNT_CURRENCY_MISMATCH", "账户币种与证券币种不一致")


async def serialize_rule(session, row, *, security=None):
    security = security or await get_security(session, row.security_id)
    stored = await repo.state(session, row.id)
    values = {column.name: getattr(row, column.name) for column in AlertRule.__table__.columns}
    return AlertRuleResponse(
        **values,
        symbol=security.symbol,
        security_name=security.name,
        state=AlertStateResponse.model_validate(stored),
    )


async def list_rule_security_ids(session, *, limit: int = 200) -> list[str]:
    """已启用观察规则指向的证券 ID（去重，保持规则创建顺序）。

    只查本模块的规则表，不联表取证券字段——证券侧的筛选走 `securities.application`。
    """
    rows = await repo.rules(session, active=True, limit=limit)
    return list(dict.fromkeys(row.security_id for row in rows))


async def list_quote_targets(session, limit=50, *, asset_class: str | None = None):
    security_ids = await list_rule_security_ids(session)
    securities = await get_securities(session, security_ids)
    symbols = list(
        dict.fromkeys(
            securities[security_id].symbol
            for security_id in security_ids
            if security_id in securities
            and (
                asset_class is None
                or getattr(securities[security_id], "asset_class", "EQUITY") == asset_class
            )
        )
    )
    return symbols[: max(0, min(limit, 200))]


async def get_rule(session, rule_id):
    return await serialize_rule(session, await repo.rule(session, rule_id))


async def list_rules(session):
    return {"items": [await serialize_rule(session, row) for row in await repo.rules(session)]}


async def count_rules_using_channel(session, channel_id: str) -> int:
    """统计未归档预警规则中显式绑定了该通知渠道的数量，用于删除前引用保护。"""
    rows = await repo.rules(session)
    return sum(
        1
        for row in rows
        if isinstance(row.channel_ids, list) and channel_id in row.channel_ids
    )


async def create_rule(session, body):
    verify_mode(body)
    await repo.lock_writes(session)
    await repo.ensure_capacity(session)
    security = await get_security(session, body.security_id)
    if security.status != "ACTIVE":
        raise AppError(422, "SECURITY_INACTIVE", "证券已停用，不能创建观察规则")
    verify_asset_class(body, security)
    await verify_account(session, body, security)
    channel_ids = await validate_channel_ids(session, body.channel_ids)
    row = AlertRule(**{**body.model_dump(), "channel_ids": channel_ids})
    session.add(row)
    await session.flush()
    state = State(phase="ARMED" if row.enabled else "DISABLED")
    session.add(AlertRuleState(rule_id=row.id, **asdict(state)))
    await session.flush()
    return await serialize_rule(session, row)


async def locked_version(session, rule_id, version):
    await repo.lock_writes(session)
    row = await repo.rule(session, rule_id, lock=True)
    if row.version != version:
        raise AppError(409, "ALERT_VERSION_CONFLICT", "提醒规则已变更，请重新加载")
    stored = await repo.state(session, row.id, lock=True)
    return row, stored


async def update_rule(session, rule_id, body):
    verify_mode(body)
    row, stored = await locked_version(session, rule_id, body.version)
    security = await get_security(session, body.security_id)
    if body.enabled and security.status != "ACTIVE":
        raise AppError(422, "SECURITY_INACTIVE", "证券已停用，不能启用观察规则")
    verify_asset_class(body, security)
    await verify_account(session, body, security)
    channel_ids = await validate_channel_ids(session, body.channel_ids)
    now = datetime.now(UTC)
    await repo.versioned_change(
        session,
        row,
        body.version,
        {**body.model_dump(exclude={"version"}), "channel_ids": channel_ids, "updated_at": now},
    )
    state = clear_baseline(repo.state_value(stored), phase="ARMED" if row.enabled else "DISABLED")
    repo.save_state(stored, replace(state, evaluation_status="PENDING", checked_at=None))
    await session.flush()
    return await serialize_rule(session, row)


async def delete_rule(session, rule_id, version):
    row, stored = await locked_version(session, rule_id, version)
    await repo.versioned_change(
        session,
        row,
        version,
        {"is_deleted": True, "enabled": False, "updated_at": datetime.now(UTC)},
    )
    repo.save_state(
        stored,
        replace(
            clear_baseline(repo.state_value(stored), phase="DISABLED"), evaluation_status="DISABLED"
        ),
    )
    await session.flush()


async def reset_rule(session, rule_id, version):
    row, stored = await locked_version(session, rule_id, version)
    now = datetime.now(UTC)
    await repo.versioned_change(session, row, version, {"updated_at": now})
    state = clear_baseline(repo.state_value(stored), phase="ARMED" if row.enabled else "DISABLED")
    repo.save_state(
        stored, replace(state, last_reset_at=now, evaluation_status="RESET", checked_at=None)
    )
    await session.flush()
    return await serialize_rule(session, row)


async def list_indicator_targets(session, limit: int = 200) -> list[tuple[str, str, str, dict]]:
    """列出启用中且需要拉取指标数据的规则清单：(rule_id, symbol, rule_type, rule_config)。"""
    rows = await repo.rules(session, active=True, limit=limit)
    needed = [row for row in rows if rule_needs_indicators(row.rule_type, row.rule_config)]
    if not needed:
        return []
    securities = await get_securities(session, [row.security_id for row in needed])
    result: list[tuple[str, str, str, dict]] = []
    for row in needed:
        sec = securities.get(row.security_id)
        if sec is None or getattr(sec, "asset_class", "EQUITY") != "EQUITY":
            continue
        if isinstance(row.rule_config, dict):
            result.append((row.id, sec.symbol, row.rule_type, row.rule_config))
    return result


async def preview_rule(
    session,
    rule_id,
    quote_service,
    exchange_quote_service=None,
    *,
    indicator_service=None,
    minute_indicator_service=None,
):
    row = await repo.rule(session, rule_id)
    stored = await repo.state(session, rule_id)
    before = repo.state_value(stored)
    security = await get_security(session, row.security_id)
    is_cx = getattr(security, "asset_class", "EQUITY") != "EQUITY"
    now = datetime.now(UTC)
    quote = None
    try:
        if is_cx:
            if exchange_quote_service is not None:
                snapshot = await exchange_quote_service.snapshot([security.symbol])
                quote = next(
                    (item for item in snapshot.quotes if item.symbol == security.symbol), None
                )
        else:
            snapshot = await quote_service.snapshot([security.symbol])
            quote = next((item for item in snapshot.quotes if item.symbol == security.symbol), None)
    except Exception:
        # 缓存故障只模拟中断基线，不写入状态，也不回退到网络取价。
        pass
    indicator_snap = None
    if (
        not is_cx
        and rule_needs_indicators(row.rule_type, row.rule_config)
        and isinstance(row.rule_config, dict)
    ):
        indicator_snap = await fetch_indicator_snapshot(
            security.symbol,
            row.rule_type,
            row.rule_config,
            indicator_service=indicator_service,
            minute_indicator_service=minute_indicator_service,
        )
    now = datetime.now(UTC)
    position = await rule_position(session, row)
    stale_seconds = getattr(exchange_quote_service, "stale_seconds", 180)
    # 试算也要反映「今日已触发次数」与只提醒一次，避免预览与线上判定不一致。
    from cross_market.modules.alerts.application.evaluation import beijing_day_start

    today_counts = await repo.trigger_counts_since(session, beijing_day_start(now))
    result = evaluate_quote(
        row,
        before,
        quote,
        security,
        now,
        position,
        exchange_stale_seconds=stale_seconds,
        indicator_snap=indicator_snap,
        triggers_today=today_counts.get(row.id, 0),
    )
    return AlertPreviewResponse(
        rule_id=row.id,
        eligible=result.eligible,
        would_trigger=result.triggered,
        value=result.value,
        status=result.state.evaluation_status,
        reason=result.state.evaluation_reason,
        quote=quote,
        position=position_snapshot(row.account_id, position),
        state_before=AlertStateResponse(**asdict(before)),
        state_after=AlertStateResponse(**asdict(result.state)),
    )


async def list_events(session, *, rule_id=None, page=1, page_size=20):
    rows, total = await repo.events(session, rule_id, page, page_size)
    return AlertEventPage(
        items=[AlertEventResponse.model_validate(row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
    )
