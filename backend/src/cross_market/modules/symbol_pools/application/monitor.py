"""标的池实时阈值评估与飞书卡片生成。"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import select

from cross_market.modules.notifications.application import trend_digest as digest
from cross_market.modules.notifications.application.service import enqueue_for_channel_ids
from cross_market.modules.notifications.application.symbol_names import (
    load_symbol_names,
    normalize_symbol_code,
)
from cross_market.modules.symbol_pools.application.quotes import PoolQuote, collect_quotes
from cross_market.modules.symbol_pools.application.schemas import (
    CONDITION_LABELS,
    KIND_LABELS,
    WINDOW_LABELS,
)
from cross_market.modules.symbol_pools.infrastructure.models import (
    SymbolPool,
    SymbolPoolEvent,
    SymbolPoolMember,
    SymbolPoolRule,
    SymbolPoolState,
)
from cross_market.shared.exceptions import AppError

BEIJING = ZoneInfo("Asia/Shanghai")
KLINE_BARS = 48
KLINE_MAX_ITEMS = 10
RELATED_MAX_ITEMS = 6
_KLINE_INTERVALS = {"5m": ("5m", "5M"), "1h": ("1h", "1H"), "24h": ("1h", "1H"), "7d": ("1h", "1H")}


def _condition_metric(quote: PoolQuote, condition: dict) -> Decimal | None:
    kind = condition.get("type")
    if kind == "PRICE_ABOVE" or kind == "PRICE_BELOW":
        return quote.price
    if kind == "FUNDING_RATE_ABOVE" or kind == "FUNDING_RATE_BELOW":
        return quote.funding_rate
    if kind == "VOLUME24H_ABOVE":
        return quote.volume_24h
    window = condition.get("window")
    return {
        "5m": quote.change_5m,
        "1h": quote.change_1h,
        "24h": quote.change_24h,
        "7d": quote.change_7d,
    }.get(window or "")


def _matches(quote: PoolQuote, condition: dict) -> bool:
    metric = _condition_metric(quote, condition)
    if metric is None:
        return False
    threshold = Decimal(str(condition.get("threshold") or "0"))
    kind = condition.get("type")
    if kind in {"PRICE_ABOVE", "CHANGE_ABOVE", "FUNDING_RATE_ABOVE", "VOLUME24H_ABOVE"}:
        return metric > threshold
    return metric < threshold


def _condition_value_text(condition: dict, quote: PoolQuote) -> str:
    metric = _condition_metric(quote, condition)
    kind = condition.get("type") or ""
    if kind in {"PRICE_ABOVE", "PRICE_BELOW"}:
        return f"现价 {digest._fmt_price(metric)}"
    if kind in {"FUNDING_RATE_ABOVE", "FUNDING_RATE_BELOW"}:
        return f"资金费率 {digest._fmt_pct(metric)}"
    if kind == "VOLUME24H_ABOVE":
        return f"24h成交额 {digest._fmt_amount(metric, ' U')}"
    window = WINDOW_LABELS.get(condition.get("window") or "", condition.get("window") or "")
    return f"{window}涨跌幅 {digest._fmt_pct(metric)}"


def condition_summary(condition: dict, quote: PoolQuote) -> str:
    kind = condition.get("type") or ""
    label = CONDITION_LABELS.get(kind, kind)
    threshold = condition.get("threshold") or "0"
    window = WINDOW_LABELS.get(condition.get("window") or "", "")
    if kind.startswith("CHANGE_"):
        target = f"{window}{label} {threshold}%"
    elif kind.startswith("FUNDING_RATE"):
        target = f"{label} {threshold}%"
    elif kind == "VOLUME24H_ABOVE":
        target = f"{label} {threshold} U"
    else:
        target = f"{label} {threshold}"
    return f"{_condition_value_text(condition, quote)}（{target}）"


def evaluate_rule_for_quote(rule: SymbolPoolRule, quote: PoolQuote) -> list[dict] | None:
    """返回命中的条件列表；未命中返回 None。"""
    conditions = [c for c in (rule.conditions or []) if isinstance(c, dict)]
    if not conditions:
        return None
    matched: list[dict] = []
    for condition in conditions:
        if _matches(quote, condition):
            matched.append(
                {
                    **condition,
                    "value": _condition_value_text(condition, quote),
                    "text": condition_summary(condition, quote),
                }
            )
    if rule.match_mode == "ALL":
        return matched if len(matched) == len(conditions) else None
    return matched or None


def _item_payload(quote: PoolQuote, matched: list[dict]) -> dict:
    return {
        "item_key": quote.item_key,
        "kind": quote.kind,
        "venue": quote.venue,
        "symbol": quote.symbol,
        "display_name": quote.display_name,
        "price": digest._fmt_price(quote.price),
        "change_5m": digest._fmt_pct(quote.change_5m),
        "change_1h": digest._fmt_pct(quote.change_1h),
        "change_24h": digest._fmt_pct(quote.change_24h),
        "change_7d": digest._fmt_pct(quote.change_7d),
        "funding_rate": digest._fmt_pct(quote.funding_rate),
        "volume_24h": digest._fmt_amount(quote.volume_24h, " U"),
        "matched": matched,
    }


def _primary_change(quote: PoolQuote, matched: list[dict]) -> Decimal | None:
    for condition in matched:
        if str(condition.get("type", "")).startswith("CHANGE_"):
            return _condition_metric(quote, condition)
    return quote.change_24h if quote.change_24h is not None else quote.change_1h


async def _kline_spec(
    event_id: str,
    quote: PoolQuote,
    rule: SymbolPoolRule,
    candle_service,
) -> tuple[dict | None, dict | None]:
    """为交易所合约生成 K 线规格与 img 占位；股票/现货/无服务时返回 (None, None)。"""
    if quote.kind != "EXCHANGE_CONTRACT" or not quote.venue or candle_service is None:
        return None, None
    interval_code, interval_label = "1h", "1H"
    for condition in rule.conditions or []:
        window = condition.get("window") if isinstance(condition, dict) else None
        if window in _KLINE_INTERVALS:
            interval_code, interval_label = _KLINE_INTERVALS[window]
            break
    try:
        response = await candle_service.get_candles(
            f"CX:{quote.venue}:PERP:{quote.symbol}",
            interval_code,
            KLINE_BARS,
            refresh=False,
        )
    except Exception:  # noqa: BLE001 - K 线失败不影响通知主体
        return None, None
    bars = list(getattr(response, "bars", []) or [])
    if not bars:
        return None, None
    chart_bars = []
    for bar in bars:
        open_time = getattr(bar, "open_time_utc", None)
        label = (
            open_time.astimezone(BEIJING).strftime("%m-%d %H:%M")
            if open_time is not None
            else ""
        )
        chart_bars.append(
            {
                "t": label,
                "o": float(bar.open),
                "h": float(bar.high),
                "l": float(bar.low),
                "c": float(bar.close),
                "v": float(bar.volume or 0),
            }
        )
    change = quote.change_1h if interval_label == "1H" else quote.change_5m
    key = f"POOL:{event_id}:{quote.venue}:{quote.symbol}"
    spec = {
        "key": key,
        "symbol": quote.symbol,
        "title": quote.display_name,
        "interval": interval_label,
        "change_pct": float(change) if change is not None else None,
        "bars": chart_bars,
    }
    element = {
        "tag": "img",
        "img_key": f"__kline__:{key}",
        "alt": {"tag": "plain_text", "content": f"{quote.display_name} {interval_label}"},
        "scale_type": "fit_horizontal",
        "corner_radius": "6px",
        "preview": True,
        "margin": "0px",
    }
    return spec, element


def _base_symbol(quote: PoolQuote) -> str:
    """提取标的的基础代码：US:MU / MUUSDT / MUUSDC 都归一到 MU，用于匹配关联标的。"""
    symbol = str(quote.symbol or "")
    if quote.kind == "SECURITY":
        return symbol.split(":")[-1].strip().upper()
    return normalize_symbol_code(symbol)


def select_related_quotes(
    members: list[SymbolPoolMember],
    quotes: dict[str, PoolQuote],
    triggered: list[PoolQuote],
) -> list[PoolQuote]:
    """找出池内与触发标的同基础代码、但未触发规则的成员行情（如美股触发时附带对应合约）。"""
    triggered_keys = {quote.item_key for quote in triggered}
    bases = {_base_symbol(quote) for quote in triggered if _base_symbol(quote)}
    if not bases:
        return []
    related: list[PoolQuote] = []
    seen: set[str] = set()
    for member in members:
        if member.item_key in triggered_keys or member.item_key in seen:
            continue
        quote = quotes.get(member.item_key)
        if quote is None or quote.price is None or _base_symbol(quote) not in bases:
            continue
        related.append(quote)
        seen.add(member.item_key)
    related.sort(key=lambda item: 0 if item.kind == "EXCHANGE_CONTRACT" else 1)
    return related[:RELATED_MAX_ITEMS]


async def build_pool_event_notification(
    *,
    event_id: str,
    rule: SymbolPoolRule,
    pool: SymbolPool,
    triggered: list[tuple[PoolQuote, list[dict]]],
    related: list[PoolQuote] | None = None,
    now: datetime,
    candle_service=None,
) -> dict:
    related = list(related or [])
    local_ts = now.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M")
    first_quote, first_matched = triggered[0]
    count = len(triggered)
    summary_name = first_quote.display_name
    if count > 1:
        summary_name = f"{summary_name} 等 {count} 个"
    title = f"【TickRadar 标的池触发】{rule.name}（{summary_name}）"[:160]

    items_payload = [
        _item_payload(quote, matched) for quote, matched in triggered[:KLINE_MAX_ITEMS]
    ]

    # 头部色条按触发标的涨跌方向：有涨为红、全跌为绿、其余蓝。
    changes = [
        _primary_change(quote, matched) for quote, matched in triggered
    ]
    if any(value is not None and value > 0 for value in changes):
        header_template = "red"
    elif any(value is not None and value < 0 for value in changes):
        header_template = "green"
    else:
        header_template = "blue"

    card_elements: list[dict] = [
        {
            "tag": "markdown",
            "content": (
                f"**触发时间**：{local_ts} GMT+8 · **标的池**：{pool.name} · "
                f"**规则**：{rule.name}"
            ),
        }
    ]

    first_change = _primary_change(first_quote, first_matched)
    change_text = digest._arrow_value(
        first_change,
        digest._fmt_pct(first_change) if first_change is not None else "—",
    )
    change_color = (
        "red" if first_change is not None and first_change > 0
        else "green" if first_change is not None and first_change < 0
        else "grey"
    )
    kind_label = KIND_LABELS.get(first_quote.kind, "")
    tiles = [
        digest._metric_tile("触发标的", first_quote.display_name, kind_label),
        digest._metric_tile("现价", digest._fmt_price(first_quote.price)),
        digest._metric_tile("触发涨跌", change_text, first_matched[0]["text"], change_color),
        digest._metric_tile("触发标的数", f"{count} 个", f"池内规则：{rule.name}"),
    ]
    card_elements.extend(digest._metric_grid(tiles))

    table_columns = [
        digest._col("symbol", "标的", "lark_md", "24%"),
        digest._col("price", "现价", "text", "13%"),
        digest._col("change_5m", "5m", "options", "10%"),
        digest._col("change_1h", "1h", "options", "10%"),
        digest._col("change_24h", "24h", "options", "11%"),
        digest._col("condition", "触发条件", "lark_md", "32%"),
    ]
    table_rows = []
    for quote, matched in triggered[:KLINE_MAX_ITEMS]:
        table_rows.append(
            {
                "symbol": f"**{quote.display_name}**",
                "price": digest._fmt_price(quote.price),
                "change_5m": digest._pct_option(quote.change_5m),
                "change_1h": digest._pct_option(quote.change_1h),
                "change_24h": digest._pct_option(quote.change_24h),
                "condition": "；".join(item["text"] for item in matched[:2]),
            }
        )
    digest._append_tables(card_elements, table_columns, table_rows, [1])

    if related:
        related_columns = [
            digest._col("symbol", "关联标的（未触发）", "lark_md", "27%"),
            digest._col("price", "现价", "text", "15%"),
            digest._col("change_5m", "5m", "options", "10%"),
            digest._col("change_1h", "1h", "options", "10%"),
            digest._col("change_24h", "24h", "options", "11%"),
            digest._col("funding_rate", "资金费率", "options", "13%"),
            digest._col("kind", "类型", "text", "14%"),
        ]
        related_rows = []
        for quote in related:
            related_rows.append(
                {
                    "symbol": f"**{quote.display_name}**",
                    "price": digest._fmt_price(quote.price),
                    "change_5m": digest._pct_option(quote.change_5m),
                    "change_1h": digest._pct_option(quote.change_1h),
                    "change_24h": digest._pct_option(quote.change_24h),
                    "funding_rate": digest._pct_option(quote.funding_rate),
                    "kind": KIND_LABELS.get(quote.kind, quote.kind),
                }
            )
        digest._append_tables(card_elements, related_columns, related_rows, [1])

    kline_charts: list[dict] = []
    # 优先为命中的交易所合约出 K 线图；仅有股票触发时，为同基础代码的关联合约出图（最多 2 张）。
    chart_quotes: list[PoolQuote] = []
    seen_chart_keys: set[str] = set()
    for quote, _ in triggered:
        if quote.kind == "EXCHANGE_CONTRACT" and quote.item_key not in seen_chart_keys:
            chart_quotes.append(quote)
            seen_chart_keys.add(quote.item_key)
    for quote in related:
        if quote.kind == "EXCHANGE_CONTRACT" and quote.item_key not in seen_chart_keys:
            chart_quotes.append(quote)
            seen_chart_keys.add(quote.item_key)
    chart_quotes = chart_quotes[:2]
    for chart_quote in chart_quotes:
        spec, element = await _kline_spec(event_id, chart_quote, rule, candle_service)
        if spec is not None and element is not None:
            kline_charts.append(spec)
            card_elements.append(element)

    card_elements.append(
        {
            "tag": "markdown",
            "content": (
                "<font color='grey'>TickRadar 标的池实时监控 · "
                "仅供观察，不构成投资建议</font>"
            ),
        }
    )
    spaced: list[dict] = []
    for index, element in enumerate(card_elements):
        if index:
            spaced.append({"tag": "hr"})
        spaced.append(element)

    card = {
        "schema": "2.0",
        "config": {"width_mode": "fill"},
        "header": {
            "title": {"tag": "plain_text", "content": title},
            "template": header_template,
        },
        "body": {"elements": spaced},
    }

    lines = [
        f"标的池触发：{rule.name}",
        f"时间：{local_ts} GMT+8 | 标的池：{pool.name} | 命中 {count} 个标的",
    ]
    for index, (quote, matched) in enumerate(triggered[:10], 1):
        lines.append(
            f"{index}. {quote.display_name} 现价 {digest._fmt_price(quote.price)} | "
            + "；".join(item["text"] for item in matched[:2])
        )
    if related:
        lines.append("关联合约/标的行情（未触发）：")
        for quote in related:
            lines.append(
                f"- {quote.display_name} 现价 {digest._fmt_price(quote.price)} | "
                f"1h {digest._fmt_pct(quote.change_1h)} | "
                f"24h {digest._fmt_pct(quote.change_24h)}"
            )
    lines.append("注：数据来自只读观察快照，不构成投资建议。")
    body = "\n".join(lines)[:1800]

    return {
        "title": title,
        "body": body,
        "card": card,
        "kline_charts": kline_charts,
        "items": items_payload,
    }


async def _load_enabled_rules(session, *, rule_id: str | None = None) -> list[SymbolPoolRule]:
    statement = select(SymbolPoolRule).where(SymbolPoolRule.enabled.is_(True))
    if rule_id is not None:
        statement = select(SymbolPoolRule).where(SymbolPoolRule.id == rule_id)
    return list(await session.scalars(statement.order_by(SymbolPoolRule.created_at)))


async def evaluate_pool_rules(
    session,
    quotes: dict[str, PoolQuote],
    *,
    now: datetime | None = None,
    candle_service=None,
    force_rule_id: str | None = None,
    ignore_cooldown: bool = False,
) -> dict:
    """评估启用中的规则：命中且不在静默/冷却期时聚合成一条通知入队。"""
    now = (now or datetime.now(UTC)).astimezone(UTC)
    rules = await _load_enabled_rules(session, rule_id=force_rule_id)
    if not rules:
        return {"evaluated": 0, "triggered": 0, "events": 0, "skipped": 0}
    pool_ids = {rule.pool_id for rule in rules}
    pools = {
        row.id: row
        for row in await session.scalars(select(SymbolPool).where(SymbolPool.id.in_(pool_ids)))
    }
    members_by_pool: dict[str, list[SymbolPoolMember]] = {}
    for member in await session.scalars(
        select(SymbolPoolMember)
        .where(SymbolPoolMember.pool_id.in_(pool_ids))
        .order_by(SymbolPoolMember.created_at, SymbolPoolMember.id)
    ):
        members_by_pool.setdefault(member.pool_id, []).append(member)

    counts = {"evaluated": 0, "triggered": 0, "events": 0, "skipped": 0}
    for rule in rules:
        pool = pools.get(rule.pool_id)
        members = members_by_pool.get(rule.pool_id, [])
        if pool is None or not members:
            counts["skipped"] += 1
            continue
        counts["evaluated"] += 1
        candidates: list[tuple[PoolQuote, list[dict], SymbolPoolState | None]] = []
        for member in members:
            quote = quotes.get(member.item_key)
            if quote is None or quote.price is None:
                continue
            matched = evaluate_rule_for_quote(rule, quote)
            if not matched:
                continue
            state = await session.scalar(
                select(SymbolPoolState)
                .where(
                    SymbolPoolState.rule_id == rule.id,
                    SymbolPoolState.item_key == member.item_key,
                )
                .with_for_update()
            )
            if not ignore_cooldown and state is not None and state.last_triggered_at is not None:
                last = state.last_triggered_at
                if last.tzinfo is None:
                    last = last.replace(tzinfo=UTC)
                elapsed = (now - last).total_seconds()
                if rule.cooldown_seconds > 0 and elapsed < rule.cooldown_seconds:
                    counts["skipped"] += 1
                    continue
            candidates.append((quote, matched, state))
        if not candidates:
            continue
        if digest.in_quiet_window(now, rule.quiet_start, rule.quiet_end):
            rule.last_status = "SKIPPED_QUIET"
            counts["skipped"] += len(candidates)
            continue
        event_id = str(uuid4())
        triggered = [(quote, matched) for quote, matched, _ in candidates]
        related = select_related_quotes(
            members, quotes, [quote for quote, _ in triggered]
        )
        try:
            notification = await build_pool_event_notification(
                event_id=event_id,
                rule=rule,
                pool=pool,
                triggered=triggered,
                related=related,
                now=now,
                candle_service=candle_service,
            )
        except Exception:  # noqa: BLE001 - 卡片构建失败不写状态，下轮重试
            rule.last_status = "CARD_BUILD_FAILED"
            counts["skipped"] += len(candidates)
            continue
        payload = {
            "kind": "SYMBOL_POOL_TRIGGER",
            "event_id": event_id,
            "pool_id": pool.id,
            "pool_name": pool.name,
            "rule_id": rule.id,
            "rule_name": rule.name,
            "items": notification["items"],
            "feishu_card": notification["card"],
        }
        if notification["kline_charts"]:
            payload["feishu_kline_charts"] = notification["kline_charts"]
        symbols_summary = "、".join(
            quote.display_name for quote, _ in triggered[:3]
        ) + (f" 等{len(triggered)}个" if len(triggered) > 3 else "")
        event = SymbolPoolEvent(
            id=event_id,
            pool_id=pool.id,
            pool_name=pool.name,
            rule_id=rule.id,
            rule_name=rule.name,
            item_count=len(triggered),
            symbols_summary=symbols_summary[:200],
            title=notification["title"],
            body=notification["body"],
            items=notification["items"],
            created_at=now,
        )
        try:
            async with session.begin_nested():
                session.add(event)
                await session.flush()
                await enqueue_for_channel_ids(
                    session,
                    event.id,
                    notification["title"],
                    notification["body"],
                    payload,
                    channel_ids=list(rule.channel_ids or []),
                    include_in_app=rule.include_in_app,
                )
        except AppError:
            rule.last_status = "CHANNEL_UNAVAILABLE"
            counts["skipped"] += len(candidates)
            continue
        for quote, _matched, state in candidates:
            if state is None:
                state = SymbolPoolState(
                    rule_id=rule.id,
                    item_key=quote.item_key,
                    last_triggered_at=now,
                    trigger_count=1,
                )
                session.add(state)
            else:
                state.last_triggered_at = now
                state.trigger_count = int(state.trigger_count or 0) + 1
                state.updated_at = now
        rule.last_triggered_at = now
        rule.last_status = "TRIGGERED"
        counts["triggered"] += len(candidates)
        counts["events"] += 1
    await session.flush()
    return counts


async def preview_rule(
    session,
    rule: SymbolPoolRule,
    *,
    services: dict,
    now: datetime | None = None,
) -> dict:
    """按当前行情检查规则会命中哪些标的（不写状态、不发通知）。"""
    now = (now or datetime.now(UTC)).astimezone(UTC)
    members = list(
        await session.scalars(
            select(SymbolPoolMember)
            .where(SymbolPoolMember.pool_id == rule.pool_id)
            .order_by(SymbolPoolMember.created_at, SymbolPoolMember.id)
        )
    )
    names = await load_symbol_names(session)
    quotes = await collect_quotes(members, names=names, **services)
    matched_items = []
    for member in members:
        quote = quotes.get(member.item_key)
        if quote is None or quote.price is None:
            continue
        matched = evaluate_rule_for_quote(rule, quote)
        if matched:
            matched_items.append(_item_payload(quote, matched))
    return {
        "rule_id": rule.id,
        "checked_at": now.isoformat(),
        "member_count": len(members),
        "matched_count": len(matched_items),
        "items": matched_items,
    }


async def preview_rule_by_id(
    session,
    rule_id: str,
    *,
    services: dict,
    now: datetime | None = None,
) -> dict:
    """按规则 ID 即时检查当前行情命中情况（不写状态、不发通知）。"""
    from cross_market.modules.symbol_pools.application.service import get_rule_row

    rule = await get_rule_row(session, rule_id)
    return await preview_rule(session, rule, services=services, now=now)
