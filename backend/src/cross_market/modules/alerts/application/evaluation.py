import hashlib
import json
from datetime import UTC, datetime
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation, localcontext
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError

from cross_market.modules.alerts.domain.engine import (
    SIGNAL_RULE_TYPES,
    Rule,
    Sample,
    evaluate,
)
from cross_market.modules.alerts.domain.smart_engine import (
    IndicatorSnapshot,
    eval_composite,
    eval_indicator_signal,
)
from cross_market.modules.alerts.infrastructure import repository as repo
from cross_market.modules.alerts.infrastructure.models import AlertEvent
from cross_market.modules.exchange_quotes.application.schemas import ExchangeQuoteDTO
from cross_market.modules.market_data.application.schemas import QuoteDTO
from cross_market.modules.market_data.application.service import source_time_age
from cross_market.modules.portfolio.application.summary import position_basis
from cross_market.modules.securities.application.service import get_security
from cross_market.shared.exceptions import AppError

_BEIJING = ZoneInfo("Asia/Shanghai")


def domain_rule(row):
    return Rule(
        row.rule_type,
        Decimal(row.threshold),
        Decimal(row.reset_threshold),
        row.cooldown_seconds,
        row.enabled,
        row.mode,
        quiet_start=getattr(row, "quiet_start", None),
        quiet_end=getattr(row, "quiet_end", None),
        max_triggers_per_day=getattr(row, "max_triggers_per_day", 0) or 0,
        once=bool(getattr(row, "once", False)),
    )


def beijing_day_start(now: datetime) -> datetime:
    """北京自然日零点转 UTC，用于统计「今日已触发次数」。"""
    local = now.astimezone(_BEIJING)
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


def trigger_bucket(now: datetime) -> str:
    """北京时间秒级桶：只拦截同一秒并发重复落库，不承担限频职责。"""
    return now.astimezone(_BEIJING).strftime("%Y%m%d%H%M%S")


def position_snapshot(account_id, position):
    """持仓成本摘要：随触发事件留存，均价按总成本除以数量的八位舍入展示。"""
    if position is None:
        return None
    quantity, total_cost = position
    with localcontext() as context:
        context.prec = 80
        average = (total_cost / quantity).quantize(Decimal("0.00000001"), rounding=ROUND_HALF_EVEN)
    return {
        "account_id": account_id,
        "quantity": format(quantity, "f"),
        "total_cost": format(total_cost, "f"),
        "average_cost": format(average, "f"),
    }


def _cx_sample_for(quote, security, rule_type, now, *, stale_seconds: int = 180):
    """CX 标的仅支持永续价格穿越观察；按接收龄与独立缓存质量判定，不查股票交易日历。"""
    if getattr(security, "security_type", None) != "STOCK_PERP":
        return None, "代币化现货公开端点尚未实测，跳过评估"
    if not rule_type.startswith("PRICE_CROSS_"):
        return None, "加密平台标的不支持日涨跌幅或持仓盈亏规则"
    if quote is None:
        return None, "独立缓存快照缺少币股报价"
    if not isinstance(quote, ExchangeQuoteDTO):
        return None, "币股规则只接受独立币股观察报价"
    if (
        quote.symbol != security.symbol
        or quote.venue != security.exchange
        or quote.asset_class != security.asset_class
        or quote.venue_symbol != getattr(security, "venue_symbol", None)
    ):
        return None, "币股报价身份或场所不匹配"
    if quote.error or quote.quality_status != "UNKNOWN":
        return None, "币股报价错误、过期或不可用"
    received = quote.received_at
    if received is None or received.tzinfo is None or received.utcoffset() is None:
        return None, "币股报价缺少有效接收时间"
    received = received.astimezone(UTC)
    age = (now - received).total_seconds()
    if not 0 <= age <= stale_seconds:
        return None, f"币股报价接收时间在未来或超过{stale_seconds}秒"
    try:
        price = Decimal(quote.price or "NaN")
        if not price.is_finite() or price <= 0:
            return None, "价格必须有限且大于零"
    except (InvalidOperation, ValueError, OverflowError):
        return None, "报价数值无效"
    identity = [quote.symbol, quote.source, quote.source_time_raw, quote.price]
    canonical = json.dumps(identity, ensure_ascii=False, separators=(",", ":"))
    return Sample(price, hashlib.sha256(canonical.encode()).hexdigest(), received), ""


def sample_for(
    quote, security, rule_type, now, position=None, *, exchange_stale_seconds: int = 180
):
    if getattr(security, "status", "ACTIVE") != "ACTIVE":
        return None, "证券已停用"
    if getattr(security, "asset_class", "EQUITY") != "EQUITY":
        return _cx_sample_for(quote, security, rule_type, now, stale_seconds=exchange_stale_seconds)
    held = rule_type.startswith("POSITION")
    if held and position is None:
        return None, "账户当前没有该证券持仓"
    if held and position[1] <= 0:
        return None, "持仓成本必须大于零"
    if quote is None:
        return None, "缓存快照缺少报价"
    if isinstance(quote, ExchangeQuoteDTO):
        return None, "股票规则不接受加密平台报价"
    if (
        quote.symbol != security.symbol
        or quote.currency != security.currency
        or quote.market != security.market
        or (quote.provider_exchange and quote.provider_exchange != security.exchange)
    ):
        return None, "报价证券身份或币种不匹配"
    if quote.error or quote.quality_status not in {"UNKNOWN", "MARKET_CLOSED"}:
        return None, "报价错误、过期或不可用"
    source_age = source_time_age(
        quote.market,
        quote.market_timestamp,
        now,
        timezone_basis=quote.timestamp_timezone_basis,
    )
    if (
        quote.market_state == "REGULAR_SESSION"
        and source_age is not None
        and (source_age > 180 or source_age < -5)
    ):
        return None, "来源时间超过180秒或超前5秒，常规交易时段拒绝报价"
    received = quote.received_at
    if received is None or received.tzinfo is None or received.utcoffset() is None:
        return None, "报价缺少有效接收时间"
    received = received.astimezone(UTC)
    age = (now - received).total_seconds()
    if not 0 <= age <= 180:
        return None, "报价接收时间在未来或超过180秒"
    try:
        price = Decimal(quote.price or "NaN")
        if not price.is_finite() or price <= 0:
            return None, "价格必须有限且大于零"
        value = price
        if rule_type.startswith("DAY_CHANGE"):
            previous = Decimal(quote.prev_close or "NaN")
            if not previous.is_finite() or previous <= 0:
                return None, "昨收必须有限且大于零"
            with localcontext() as context:
                context.prec = 80
                value = ((price - previous) / previous * 100).quantize(
                    Decimal("0.00000001"), rounding=ROUND_HALF_EVEN
                )
        if held:
            # 浮动盈亏百分比按总成本计算，不用舍入后的均价反推。
            quantity, total_cost = position
            with localcontext() as context:
                context.prec = 80
                value = ((price * quantity - total_cost) / total_cost * 100).quantize(
                    Decimal("0.00000001"), rounding=ROUND_HALF_EVEN
                )
    except (InvalidOperation, ValueError, OverflowError):
        return None, "报价数值无效"
    identity = [quote.symbol, quote.source, quote.source_time_raw, quote.price, quote.prev_close]
    if held:
        # 成本或数量变化也构成新样本，否则补录流水后要等报价变动才重新评估。
        identity += [format(position[0], "f"), format(position[1], "f")]
    canonical = json.dumps(identity, ensure_ascii=False, separators=(",", ":"))
    return Sample(value, hashlib.sha256(canonical.encode()).hexdigest(), received), ""


def _smart_sample_for(
    row,
    quote,
    security,
    now: datetime,
    indicator_snap: IndicatorSnapshot | None,
) -> tuple[Sample | None, str]:
    """为 INDICATOR_SIGNAL / COMPOSITE 构造布尔化 Sample（1 满足 / 0 不满足）。"""
    if getattr(security, "status", "ACTIVE") != "ACTIVE":
        return None, "证券已停用"
    if getattr(security, "asset_class", "EQUITY") != "EQUITY":
        return None, "加密平台标的不支持技术指标或复合观察规则"
    config = getattr(row, "rule_config", None)
    if not isinstance(config, dict):
        return None, "智能规则配置缺失"

    price: Decimal | None = None
    day_change_pct: Decimal | None = None
    quote_key: list[object] = []
    received = now
    if quote is not None and not isinstance(quote, ExchangeQuoteDTO):
        if (
            quote.symbol == security.symbol
            and not quote.error
            and quote.quality_status in {"UNKNOWN", "MARKET_CLOSED"}
            and quote.received_at is not None
            and quote.received_at.utcoffset() is not None
        ):
            rec = quote.received_at.astimezone(UTC)
            if 0 <= (now - rec).total_seconds() <= 180:
                try:
                    p = Decimal(quote.price or "NaN")
                    if p.is_finite() and p > 0:
                        price = p
                        received = rec
                        quote_key = [quote.source, quote.source_time_raw, quote.price]
                        prev = Decimal(quote.prev_close or "NaN")
                        if prev.is_finite() and prev > 0:
                            with localcontext() as context:
                                context.prec = 80
                                day_change_pct = ((p - prev) / prev * 100).quantize(
                                    Decimal("0.00000001"), rounding=ROUND_HALF_EVEN
                                )
                except (InvalidOperation, ValueError, OverflowError):
                    pass

    if row.rule_type == "INDICATOR_SIGNAL":
        signal = str(config.get("signal") or "")
        level_raw = config.get("level")
        level = Decimal(level_raw) if isinstance(level_raw, str) else None
        hit, reading, detail = eval_indicator_signal(signal, indicator_snap, level=level)
        if hit is None:
            return None, detail
        key_parts = [
            security.symbol,
            row.rule_type,
            signal,
            indicator_snap.bar_key if indicator_snap else None,
            "1" if hit else "0",
        ]
        canonical = json.dumps(key_parts, ensure_ascii=False, separators=(",", ":"))
        return (
            Sample(
                Decimal("1") if hit else Decimal("0"),
                hashlib.sha256(canonical.encode()).hexdigest(),
                # 纯指标规则不依赖实时报价，用当前求值时刻避免报价未刷新时新 K 线被判 OLD_SAMPLE。
                now,
                display_value=reading or ("满足" if hit else "未满足"),
                detail=detail,
            ),
            "",
        )

    # COMPOSITE
    operator = str(config.get("operator") or "")
    conditions = config.get("conditions") or []
    hit, reading, detail = eval_composite(
        operator,
        conditions,
        price=price,
        day_change_pct=day_change_pct,
        indicator_snap=indicator_snap,
    )
    if hit is None:
        return None, detail
    key_parts = [
        security.symbol,
        row.rule_type,
        operator,
        indicator_snap.bar_key if indicator_snap else None,
        quote_key,
        "1" if hit else "0",
    ]
    canonical = json.dumps(key_parts, ensure_ascii=False, separators=(",", ":"))
    return (
        Sample(
            Decimal("1") if hit else Decimal("0"),
            hashlib.sha256(canonical.encode()).hexdigest(),
            received,
            display_value=reading or ("满足" if hit else "未满足"),
            detail=detail,
        ),
        "",
    )


def evaluate_quote(
    row,
    state,
    quote,
    security,
    now,
    position=None,
    *,
    exchange_stale_seconds: int = 180,
    indicator_snap: IndicatorSnapshot | None = None,
    triggers_today: int = 0,
):
    if row.rule_type in SIGNAL_RULE_TYPES:
        sample, reason = _smart_sample_for(row, quote, security, now, indicator_snap)
    else:
        sample, reason = sample_for(
            quote,
            security,
            row.rule_type,
            now,
            position,
            exchange_stale_seconds=exchange_stale_seconds,
        )
    return evaluate(
        domain_rule(row), state, sample, now, reason, triggers_today=triggers_today
    )


async def rule_position(session, row):
    if row.account_id is None:
        return None
    return await position_basis(session, row.account_id, row.security_id)


async def evaluate_rules(
    session,
    quotes: list[QuoteDTO | ExchangeQuoteDTO],
    now: datetime,
    *,
    exchange_stale_seconds: int = 180,
    indicator_snapshots: dict[str, IndicatorSnapshot | None] | None = None,
) -> dict:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now 必须带时区")
    now = now.astimezone(UTC)
    await repo.lock_writes(session)
    targets = await repo.rules(session, active=True, limit=200)
    # 每轮一次分组统计「今日已触发次数」，避免逐规则查询。
    triggers_today = await repo.trigger_counts_since(session, beijing_day_start(now))
    # 同一标的只接受最新接收样本，避免输入次序决定业务结果。
    by_symbol = {}
    for quote in quotes:
        prior = by_symbol.get(quote.symbol)
        if prior is None or (repo.utc(quote.received_at) or datetime.min.replace(tzinfo=UTC)) > (
            repo.utc(prior.received_at) or datetime.min.replace(tzinfo=UTC)
        ):
            by_symbol[quote.symbol] = quote
    snapshots = indicator_snapshots or {}
    counts = {"evaluated": 0, "triggered": 0, "skipped": 0}
    for target in targets:
        try:
            row = await repo.rule(session, target.id, lock=True)
        except AppError as error:
            # MySQL 候选读取后可能被另一事务归档，锁定重读以最新规则为准。
            if error.code != "ALERT_NOT_FOUND":
                raise
            counts["skipped"] += 1
            continue
        if not row.enabled or row.mode != "OBSERVATION":
            counts["skipped"] += 1
            continue
        stored = await repo.state(session, row.id, lock=True)
        before = repo.state_value(stored)
        security = await get_security(session, row.security_id)
        quote = by_symbol.get(security.symbol)
        position = await rule_position(session, row)
        result = evaluate_quote(
            row,
            before,
            quote,
            security,
            now,
            position,
            exchange_stale_seconds=exchange_stale_seconds,
            indicator_snap=snapshots.get(row.id),
            triggers_today=triggers_today.get(row.id, 0),
        )
        counts["evaluated"] += 1
        if not result.eligible:
            counts["skipped"] += 1
        if result.triggered and not await repo.event_exists(
            session, row.id, result.state.trigger_count
        ):
            from cross_market.modules.alerts.application.service import serialize_rule
            from cross_market.modules.notifications.application.service import enqueue

            snapshot = await serialize_rule(session, row, security=security)
            quote_payload = (
                quote.model_dump(mode="json")
                if quote is not None
                else {
                    "symbol": security.symbol,
                    "market": security.market,
                    "currency": security.currency,
                    "source": "tencent_public",
                    "provider_symbol": security.symbol,
                    "quality_status": "UNKNOWN",
                    "observation_only": True,
                }
            )
            bucket = trigger_bucket(now)
            if await repo.bucket_exists(session, row.id, bucket):
                # 同一秒已落库（并发重复评估）：只推进状态，不再重复写事件与通知。
                counts["skipped"] += 1
            else:
                event = AlertEvent(
                    rule_id=row.id,
                    rule_version=row.version,
                    trigger_number=result.state.trigger_count,
                    rule_name=row.name,
                    security_id=row.security_id,
                    symbol=security.symbol,
                    rule_type=row.rule_type,
                    mode=row.mode,
                    value=result.value,
                    threshold=row.threshold,
                    reason=result.state.evaluation_reason,
                    sample_key=result.state.last_sample_key,
                    trigger_bucket=bucket,
                    rule_snapshot=snapshot.model_dump(mode="json"),
                    quote=quote_payload,
                    position=position_snapshot(row.account_id, position),
                    created_at=now,
                )
                try:
                    # 唯一键兜底并发：冲突只回滚本条事件，不影响本轮其它规则。
                    async with session.begin_nested():
                        session.add(event)
                        await session.flush()
                        event.outbox_id = await enqueue(
                            session,
                            event.id,
                            f"观察提醒：{row.name}",
                            event.reason,
                            {
                                "event_id": event.id,
                                "rule_id": row.id,
                                "symbol": security.symbol,
                                "value": result.value,
                                "observation_only": True,
                            },
                            channel_ids=row.channel_ids,
                        )
                except IntegrityError:
                    session.expunge(event)
                    counts["skipped"] += 1
                else:
                    counts["triggered"] += 1
        repo.save_state(stored, result.state)
        await session.flush()
    return counts
