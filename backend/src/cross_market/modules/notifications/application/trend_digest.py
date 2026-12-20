"""持仓与候选定时趋势播报：聚合两所合约 + 股票缓存快照，生成飞书卡片 / 长文本 / 简报。

职责边界：
1. 纯读各业务模块已维护的 Redis 缓存与主数据，不向交易所/券商发起额外上游请求；
2. 在 Redis 为每条播报规则记录上一次播报的资产与价格基线，自动计算较上次播报的 ΔPnL 与周期涨跌；
3. 按规则勾选的 channels 显式写入 t_alert_outbox（确定性 UUID5 幂等），复用既有重试与投递日志。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from uuid import NAMESPACE_URL, uuid4, uuid5
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from cross_market.modules.exchange_trends.application.candidates import list_candidates
from cross_market.modules.notifications.application.service import (
    enqueue_for_channel_ids,
    enqueue_for_channels,
)
from cross_market.modules.portfolio.application.summary import list_all_positions
from cross_market.modules.system.application.trend_digest_settings import (
    TrendDigestRule,
    get_trend_digest,
    list_trend_digests,
    mark_trend_digest_run,
)
from cross_market.modules.watchlist.application.service import (
    list_quote_targets as list_watchlist_targets,
)

BEIJING = ZoneInfo("Asia/Shanghai")
BASELINE_PREFIX = "notifications:trend_digest:prev:"
BASELINE_TTL_SECONDS = 7 * 86400
INTERVAL_LABELS = {5: "5分钟", 15: "15分钟", 30: "30分钟", 60: "1小时"}


class TrendDigestPreviewResponse(BaseModel):
    rule_id: str
    rule_name: str
    slot: str
    title: str
    short_body: str
    full_text: str
    feishu_card: dict
    item_count: int
    max_abs_change_pct: str | None = None
    triggered_threshold: bool


class TrendDigestSendNowResponse(BaseModel):
    rule_id: str
    event_id: str
    channels: list[str]
    channel_ids: list[str] = []
    outbox_ids: list[str]
    title: str
    item_count: int


@dataclass(slots=True)
class DigestServices:
    exchange_account_bitget: object | None = None
    exchange_account_binance: object | None = None
    exchange_trends_bitget: object | None = None
    exchange_trends_binance: object | None = None
    quote_service: object | None = None
    redis: object | None = None


def current_slot(interval_minutes: int, now: datetime) -> str:
    """按北京时间把当前时刻向下对齐到 5/15/30/60 分钟槽位。"""
    local = now.astimezone(BEIJING)
    floored = (local.minute // interval_minutes) * interval_minutes
    aligned = local.replace(minute=floored, second=0, microsecond=0)
    return aligned.strftime("%Y-%m-%dT%H:%M+08:00")


def in_quiet_window(now: datetime, quiet_start: str | None, quiet_end: str | None) -> bool:
    if not quiet_start or not quiet_end or quiet_start == quiet_end:
        return False
    sh, sm = (int(part) for part in quiet_start.split(":"))
    eh, em = (int(part) for part in quiet_end.split(":"))
    start_min, end_min = sh * 60 + sm, eh * 60 + em
    local = now.astimezone(BEIJING)
    cur = local.hour * 60 + local.minute
    if start_min < end_min:
        return start_min <= cur < end_min
    return cur >= start_min or cur < end_min


def _dec(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _fmt_pct(value: Decimal | None) -> str:
    if value is None:
        return "—"
    rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if rounded == 0:
        return "0.00%"
    sign = "+" if rounded > 0 else ""
    return f"{sign}{rounded:.2f}%"


def _fmt_signed(value: Decimal | None, suffix: str = "") -> str:
    if value is None:
        return "—"
    rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if rounded == 0:
        return f"0.00{suffix}"
    sign = "+" if rounded > 0 else ""
    return f"{sign}{rounded:.2f}{suffix}"


def _fmt_price(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return "—"
    num = _dec(text)
    if num is None:
        return text
    normalized = format(num.normalize(), "f")
    return normalized


def _feishu_pct(value: Decimal | None) -> str:
    text = _fmt_pct(value)
    if value is None or value == 0:
        return text
    # 按中国市场红涨绿跌配色
    color = "red" if value > 0 else "green"
    return f"<font color='{color}'>{text}</font>"


def _feishu_signed(value: Decimal | None, suffix: str = "") -> str:
    text = _fmt_signed(value, suffix)
    if value is None or value == 0:
        return text
    color = "red" if value > 0 else "green"
    return f"<font color='{color}'>{text}</font>"


def _pct_delta(now_price: Decimal | None, prev_price: Decimal | None) -> Decimal | None:
    if now_price is None or prev_price is None or prev_price <= 0:
        return None
    return (now_price - prev_price) / prev_price * Decimal("100")


async def _read_baseline(redis, rule_id: str) -> dict:
    if redis is None:
        return {}
    try:
        raw = await redis.get(f"{BASELINE_PREFIX}{rule_id}")
        data = json.loads(raw) if raw else {}
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


async def _write_baseline(redis, rule_id: str, baseline: dict) -> None:
    if redis is None:
        return
    try:
        await redis.set(
            f"{BASELINE_PREFIX}{rule_id}",
            json.dumps(baseline, ensure_ascii=False),
            ex=BASELINE_TTL_SECONDS,
        )
    except Exception:  # noqa: BLE001
        pass


def _pick_contract_window_pct(
    contract, interval_minutes: int, fallback_delta: Decimal | None
) -> Decimal | None:
    if contract is None:
        return fallback_delta
    if interval_minutes <= 15:
        primary = _dec(getattr(contract, "change_5m_pct", None))
        if primary is not None:
            return primary
        if fallback_delta is not None:
            return fallback_delta
        return _dec(getattr(contract, "change_1h_pct", None))
    primary = _dec(getattr(contract, "change_1h_pct", None))
    if primary is not None:
        return primary
    return fallback_delta


async def build_trend_digest(
    session,
    rule: TrendDigestRule,
    services: DigestServices,
    *,
    now: datetime | None = None,
    record_baseline: bool = False,
) -> TrendDigestPreviewResponse:
    now = (now or datetime.now(UTC)).astimezone(UTC)
    local_now = now.astimezone(BEIJING)
    slot = current_slot(rule.interval_minutes, now)
    window_label = INTERVAL_LABELS.get(rule.interval_minutes, f"{rule.interval_minutes}分钟")
    prev = await _read_baseline(services.redis, rule.id)
    prev_prices: dict[str, str] = prev.get("prices") if isinstance(prev.get("prices"), dict) else {}
    prev_pnl: dict[str, str] = prev.get("pnl") if isinstance(prev.get("pnl"), dict) else {}
    prev_equity: dict[str, str] = prev.get("equity") if isinstance(prev.get("equity"), dict) else {}

    next_prices: dict[str, str] = {}
    next_pnl: dict[str, str] = {}
    next_equity: dict[str, str] = {}

    scopes = set(rule.scopes)
    text_sections: list[str] = []
    short_lines: list[str] = []
    card_elements: list[dict] = []

    total_items = 0
    total_contract_pos = 0
    total_candidates = 0
    total_stock_items = 0
    total_contract_pnl = Decimal(0)
    has_contract_pnl = False
    max_abs_change: Decimal | None = None
    up_count = 0
    down_count = 0

    def track_change(pct: Decimal | None) -> None:
        nonlocal max_abs_change, up_count, down_count
        if pct is None:
            return
        magnitude = abs(pct)
        if max_abs_change is None or magnitude > max_abs_change:
            max_abs_change = magnitude
        if pct > 0:
            up_count += 1
        elif pct < 0:
            down_count += 1

    # 1. Bitget & 币安合约持仓 + 候选
    venue_specs = [
        (
            "BITGET",
            "Bitget",
            "BITGET_POSITIONS",
            "BITGET_CANDIDATES",
            services.exchange_account_bitget,
            services.exchange_trends_bitget,
        ),
        (
            "BINANCE",
            "币安",
            "BINANCE_POSITIONS",
            "BINANCE_CANDIDATES",
            services.exchange_account_binance,
            services.exchange_trends_binance,
        ),
    ]
    for venue, label, pos_scope, cand_scope, acc_svc, trend_svc in venue_specs:
        need_pos = pos_scope in scopes
        need_cand = cand_scope in scopes
        if not (need_pos or need_cand):
            continue
        contract_map: dict[str, object] = {}
        if trend_svc is not None:
            try:
                trends_resp = await trend_svc.get_trends(refresh=False)
                for c in getattr(trends_resp, "contracts", []) or []:
                    contract_map[c.symbol] = c
            except Exception:  # noqa: BLE001
                pass

        if need_pos and acc_svc is not None:
            try:
                acc_resp = await acc_svc.get_positions(refresh=False)
            except Exception:  # noqa: BLE001
                acc_resp = None
            positions = list(getattr(acc_resp, "positions", []) or []) if acc_resp else []
            account = getattr(acc_resp, "account", None) if acc_resp else None
            equity_val = _dec(getattr(account, "account_equity", None)) if account else None
            acc_upl = _dec(getattr(account, "unrealized_pl", None)) if account else None
            if equity_val is not None:
                next_equity[venue] = format(equity_val, "f")
            equity_delta = (
                equity_val - _dec(prev_equity.get(venue))
                if equity_val is not None and _dec(prev_equity.get(venue)) is not None
                else None
            )

            rows = []
            venue_pnl = Decimal(0)
            for pos in positions:
                sym = pos.symbol
                contract = contract_map.get(sym)
                price_str = getattr(contract, "last_price", None) or pos.mark_price
                price_num = _dec(price_str)
                key = f"{venue}:{sym}"
                if price_num is not None:
                    next_prices[key] = format(price_num, "f")
                fallback_delta = _pct_delta(price_num, _dec(prev_prices.get(key)))
                win_pct = _pick_contract_window_pct(contract, rule.interval_minutes, fallback_delta)
                c1h = _dec(getattr(contract, "change_1h_pct", None)) if contract else None
                c24h = _dec(getattr(contract, "change_24h_pct", None)) if contract else None
                upl = _dec(pos.unrealized_pl)
                pnl_key = f"{venue}:{sym}:{pos.hold_side}"
                if upl is not None:
                    next_pnl[pnl_key] = format(upl, "f")
                    venue_pnl += upl
                    total_contract_pnl += upl
                    has_contract_pnl = True
                pnl_delta = (
                    upl - _dec(prev_pnl.get(pnl_key))
                    if upl is not None and _dec(prev_pnl.get(pnl_key)) is not None
                    else None
                )
                track_change(win_pct)
                rows.append((pos, price_str, win_pct, c1h, c24h, upl, pnl_delta))

            if rows:
                total_items += len(rows)
                total_contract_pos += len(rows)
                rows.sort(
                    key=lambda item: (
                        abs(item[2]) if item[2] is not None else Decimal(-1),
                        abs(item[5]) if item[5] is not None else Decimal(-1),
                    ),
                    reverse=True,
                )
                shown = rows[: rule.top_n]
                eq_text = (
                    f"权益 {_fmt_price(equity_val)}U"
                    + (f"（Δ{_fmt_signed(equity_delta, 'U')}）" if equity_delta is not None else "")
                    if equity_val is not None
                    else ""
                )
                upl_summary = acc_upl if acc_upl is not None else venue_pnl
                header_txt = (
                    f"【{label} 合约持仓（{len(rows)}条）】"
                    f"{eq_text + ' · ' if eq_text else ''}"
                    f"未实现盈亏 {_fmt_signed(upl_summary, 'U')}"
                )
                plain_lines = [header_txt]
                md_lines = [
                    f"**{label} 合约持仓（{len(rows)}条）**  "
                    f"{eq_text + ' · ' if eq_text else ''}浮盈亏 {_feishu_signed(upl_summary, 'U')}"
                ]
                for pos, price_str, win_pct, c1h, c24h, upl, pnl_delta in shown:
                    side = "多" if pos.hold_side == "long" else "空"
                    lev = f"{pos.leverage}x" if pos.leverage else ""
                    delta_str = (
                        f" Δ{_fmt_signed(pnl_delta)}" if pnl_delta is not None else ""
                    )
                    plain_lines.append(
                        f"- {pos.symbol} [{side}{lev}] 现价 {_fmt_price(price_str)} | "
                        f"{window_label} {_fmt_pct(win_pct)} | 1h {_fmt_pct(c1h)} | "
                        f"24h {_fmt_pct(c24h)} | 盈亏 {_fmt_signed(upl, 'U')}{delta_str}"
                    )
                    md_lines.append(
                        f"- **{pos.symbol}** `{side}{lev}` 现价 `{_fmt_price(price_str)}` · "
                        f"{window_label} {_feishu_pct(win_pct)} · 1h {_feishu_pct(c1h)} · "
                        f"盈亏 {_feishu_signed(upl, 'U')}{delta_str}"
                    )
                if len(rows) > rule.top_n:
                    rest = len(rows) - rule.top_n
                    plain_lines.append(f"  （其余 {rest} 条持仓已省略，按异动幅度排序）")
                    md_lines.append(f"*其余 {rest} 条持仓已省略（按异动幅度排序）*")
                text_sections.append("\n".join(plain_lines))
                short_lines.append(
                    f"{label}持仓 {len(rows)}条 浮盈亏{_fmt_signed(upl_summary, 'U')}："
                    + "，".join(
                        f"{pos.symbol}({_fmt_pct(win_pct)})" for pos, _, win_pct, *_ in shown[:3]
                    )
                )
                card_elements.append(
                    {"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(md_lines)}}
                )

        if need_cand:
            cand_resp = await list_candidates(session, venue=venue)
            cands = cand_resp.candidates
            if cands:
                cand_rows = []
                for cand in cands:
                    sym = cand.symbol
                    contract = contract_map.get(sym)
                    price_str = getattr(contract, "last_price", None)
                    price_num = _dec(price_str)
                    key = f"{venue}:{sym}"
                    if price_num is not None:
                        next_prices[key] = format(price_num, "f")
                    fallback_delta = _pct_delta(price_num, _dec(prev_prices.get(key)))
                    win_pct = _pick_contract_window_pct(
                        contract, rule.interval_minutes, fallback_delta
                    )
                    c1h = _dec(getattr(contract, "change_1h_pct", None)) if contract else None
                    c24h = _dec(getattr(contract, "change_24h_pct", None)) if contract else None
                    c7d = _dec(getattr(contract, "change_7d_pct", None)) if contract else None
                    track_change(win_pct)
                    cand_rows.append((sym, price_str, win_pct, c1h, c24h, c7d))
                total_items += len(cand_rows)
                total_candidates += len(cand_rows)
                cand_rows.sort(
                    key=lambda item: abs(item[2]) if item[2] is not None else Decimal(-1),
                    reverse=True,
                )
                shown = cand_rows[: rule.top_n]
                plain_lines = [f"【{label} 合约候选（{len(cand_rows)}只）】"]
                md_lines = [f"**{label} 合约候选（{len(cand_rows)}只）**"]
                for sym, price_str, win_pct, c1h, c24h, c7d in shown:
                    plain_lines.append(
                        f"- {sym} 现价 {_fmt_price(price_str)} | "
                        f"{window_label} {_fmt_pct(win_pct)} | "
                        f"1h {_fmt_pct(c1h)} | 24h {_fmt_pct(c24h)} | 7d {_fmt_pct(c7d)}"
                    )
                    md_lines.append(
                        f"- **{sym}** 现价 `{_fmt_price(price_str)}` · "
                        f"{window_label} {_feishu_pct(win_pct)} · 1h {_feishu_pct(c1h)} · "
                        f"24h {_feishu_pct(c24h)}"
                    )
                text_sections.append("\n".join(plain_lines))
                short_lines.append(
                    f"{label}候选 {len(cand_rows)}只："
                    + "，".join(f"{sym}({_fmt_pct(win_pct)})" for sym, _, win_pct, *_ in shown[:3])
                )
                card_elements.append(
                    {"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(md_lines)}}
                )

    # 2. 股票持仓与股票自选
    need_stock_pos = "STOCK_POSITIONS" in scopes
    need_stock_wl = "STOCK_WATCHLIST" in scopes
    if (need_stock_pos or need_stock_wl) and services.quote_service is not None:
        stock_positions = await list_all_positions(session, limit=50) if need_stock_pos else []
        watchlist_symbols = (
            await list_watchlist_targets(session, limit=50) if need_stock_wl else []
        )
        pos_symbols = {item["symbol"] for item in stock_positions}
        all_stock_symbols = list(dict.fromkeys([*pos_symbols, *watchlist_symbols]))[:50]
        quote_map: dict[str, object] = {}
        if all_stock_symbols:
            try:
                snap = await services.quote_service.snapshot(all_stock_symbols)
                for q in getattr(snap, "quotes", []) or []:
                    quote_map[q.symbol] = q
            except Exception:  # noqa: BLE001
                pass

        if stock_positions:
            rows = []
            for item in stock_positions:
                sym = item["symbol"]
                q = quote_map.get(sym)
                price_str = getattr(q, "price", None)
                price_num = _dec(price_str)
                avg_cost = _dec(item["average_cost"])
                day_pct = _dec(getattr(q, "change_percent", None))
                key = f"STOCK:{sym}"
                if price_num is not None:
                    next_prices[key] = format(price_num, "f")
                win_pct = _pct_delta(price_num, _dec(prev_prices.get(key)))
                pnl_pct = _pct_delta(price_num, avg_cost)
                track_change(win_pct if win_pct is not None else day_pct)
                rows.append((item, price_str, win_pct, day_pct, pnl_pct))
            total_items += len(rows)
            total_stock_items += len(rows)
            rows.sort(
                key=lambda r: abs(r[2] if r[2] is not None else (r[3] or Decimal(0))),
                reverse=True,
            )
            shown = rows[: rule.top_n]
            plain_lines = [f"【股票持仓（{len(rows)}只）】"]
            md_lines = [f"**股票持仓（{len(rows)}只）**"]
            for item, price_str, win_pct, day_pct, pnl_pct in shown:
                plain_lines.append(
                    f"- {item['symbol']} {item['name']} 现价 {_fmt_price(price_str)} "
                    f"{item['currency']} | {window_label} {_fmt_pct(win_pct)} | "
                    f"日涨跌 {_fmt_pct(day_pct)} | 浮盈亏 {_fmt_pct(pnl_pct)}"
                )
                md_lines.append(
                    f"- **{item['symbol']}** {item['name']} `{_fmt_price(price_str)}` · "
                    f"{window_label} {_feishu_pct(win_pct)} · "
                    f"日 {_feishu_pct(day_pct)} · 浮盈亏 {_feishu_pct(pnl_pct)}"
                )
            text_sections.append("\n".join(plain_lines))
            short_lines.append(f"股票持仓 {len(rows)}只")
            card_elements.append(
                {"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(md_lines)}}
            )

        wl_only = [sym for sym in watchlist_symbols if sym not in pos_symbols]
        if wl_only:
            rows = []
            for sym in wl_only:
                q = quote_map.get(sym)
                price_str = getattr(q, "price", None)
                price_num = _dec(price_str)
                day_pct = _dec(getattr(q, "change_percent", None))
                name = getattr(q, "name", None) or ""
                key = f"STOCK:{sym}"
                if price_num is not None:
                    next_prices[key] = format(price_num, "f")
                win_pct = _pct_delta(price_num, _dec(prev_prices.get(key)))
                track_change(win_pct if win_pct is not None else day_pct)
                rows.append((sym, name, price_str, win_pct, day_pct))
            total_items += len(rows)
            total_stock_items += len(rows)
            rows.sort(
                key=lambda r: abs(r[3] if r[3] is not None else (r[4] or Decimal(0))),
                reverse=True,
            )
            shown = rows[: rule.top_n]
            plain_lines = [f"【股票自选（{len(rows)}只）】"]
            md_lines = [f"**股票自选（{len(rows)}只）**"]
            for sym, name, price_str, win_pct, day_pct in shown:
                plain_lines.append(
                    f"- {sym} {name} 现价 {_fmt_price(price_str)} | "
                    f"{window_label} {_fmt_pct(win_pct)} | 日涨跌 {_fmt_pct(day_pct)}"
                )
                md_lines.append(
                    f"- **{sym}** {name} `{_fmt_price(price_str)}` · "
                    f"{window_label} {_feishu_pct(win_pct)} · 日 {_feishu_pct(day_pct)}"
                )
            text_sections.append("\n".join(plain_lines))
            short_lines.append(
                f"股票自选 {len(rows)}只："
                + "，".join(f"{sym}({_fmt_pct(day_pct)})" for sym, _, _, _, day_pct in shown[:3])
            )
            card_elements.append(
                {"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(md_lines)}}
            )

    if record_baseline and (next_prices or next_pnl or next_equity):
        await _write_baseline(
            services.redis,
            rule.id,
            {
                "slot": slot,
                "prices": next_prices,
                "pnl": next_pnl,
                "equity": next_equity,
            },
        )

    threshold = Decimal(rule.min_change_pct)
    triggered = total_items > 0 and (
        threshold == 0 or (max_abs_change is not None and max_abs_change >= threshold)
    )

    summary_parts = []
    if total_contract_pos:
        summary_parts.append(f"合约持仓{total_contract_pos}")
    if total_candidates:
        summary_parts.append(f"候选{total_candidates}")
    if total_stock_items:
        summary_parts.append(f"股票{total_stock_items}")
    if has_contract_pnl:
        summary_parts.append(f"浮盈亏{_fmt_signed(total_contract_pnl, 'U')}")
    summary_tag = " · ".join(summary_parts) if summary_parts else "暂无监控标的"
    title = f"【TickRadar {window_label}趋势】{rule.name}（{summary_tag}）"[:160]

    local_ts = local_now.strftime("%Y-%m-%d %H:%M")
    time_line = (
        f"播报时间：{local_ts} GMT+8 | 周期：{window_label} | 涨 {up_count} / 跌 {down_count}"
    )
    if not text_sections:
        full_text = f"{title}\n{time_line}\n当前所选监控范围内暂无持仓或候选标的。"
        short_body = f"{time_line}\n当前所选监控范围内暂无持仓或候选标的。"
        card_elements.append(
            {
                "tag": "div",
                "text": {"tag": "lark_md", "content": "当前所选监控范围内暂无持仓或候选标的。"},
            }
        )
    else:
        full_text = (
            f"{title}\n{time_line}\n\n"
            + "\n\n".join(text_sections)
            + "\n\n注：数据来自只读观察快照，不构成投资建议。"
        )
        short_body = (f"{time_line}\n" + "\n".join(short_lines))[:1800]

    # 飞书交互卡片（红涨绿跌头部色条 + 分割线 + Markdown 明细 + 脚注）
    header_template = "blue"
    if up_count > down_count:
        header_template = "red"
    elif down_count > up_count:
        header_template = "green"
    spaced_elements: list[dict] = [
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": (
                    f"**时间**：`{local_ts} GMT+8`  |  **周期**：`{window_label}`  |  "
                    f"涨 **{up_count}** / 跌 **{down_count}**"
                ),
            },
        }
    ]
    for elem in card_elements:
        spaced_elements.append({"tag": "hr"})
        spaced_elements.append(elem)
    spaced_elements.append({"tag": "hr"})
    spaced_elements.append(
        {
            "tag": "note",
            "elements": [
                {
                    "tag": "plain_text",
                    "content": "TickRadar 只读观察快照 · 仅供监控，不构成投资建议",
                }
            ],
        }
    )
    feishu_card = {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": title},
            "template": header_template,
        },
        "elements": spaced_elements,
    }

    return TrendDigestPreviewResponse(
        rule_id=rule.id,
        rule_name=rule.name,
        slot=slot,
        title=title,
        short_body=short_body,
        full_text=full_text[:12000],
        feishu_card=feishu_card,
        item_count=total_items,
        max_abs_change_pct=_fmt_pct(max_abs_change) if max_abs_change is not None else None,
        triggered_threshold=triggered,
    )


async def send_trend_digest_now(
    session,
    rule_id: str,
    services: DigestServices,
    *,
    now: datetime | None = None,
) -> TrendDigestSendNowResponse:
    now = (now or datetime.now(UTC)).astimezone(UTC)
    rule = await get_trend_digest(session, rule_id)
    preview = await build_trend_digest(
        session, rule, services, now=now, record_baseline=True
    )
    event_id = str(uuid4())
    payload = {
        "kind": "TREND_DIGEST",
        "rule_id": rule.id,
        "slot": preview.slot,
        "manual": True,
        "full_text": preview.full_text,
        "feishu_card": preview.feishu_card,
    }
    if rule.channel_ids or rule.include_in_app:
        outbox_ids = await enqueue_for_channel_ids(
            session,
            event_id,
            preview.title,
            preview.short_body,
            payload,
            channel_ids=rule.channel_ids,
            include_in_app=rule.include_in_app,
        )
    else:
        outbox_ids = await enqueue_for_channels(
            session, event_id, preview.title, preview.short_body, payload, rule.channels
        )
    return TrendDigestSendNowResponse(
        rule_id=rule.id,
        event_id=event_id,
        channels=list(rule.channels),
        channel_ids=list(rule.channel_ids),
        outbox_ids=outbox_ids,
        title=preview.title,
        item_count=preview.item_count,
    )


async def run_due_trend_digests(
    session,
    services: DigestServices,
    *,
    now: datetime | None = None,
) -> dict:
    """扫描所有已启用的定时趋势播报规则；每个对齐槽位至多执行一次（UUID5 幂等）。"""
    now = (now or datetime.now(UTC)).astimezone(UTC)
    rules = (await list_trend_digests(session)).items
    enabled = [rule for rule in rules if rule.enabled]
    if not enabled:
        return {"enqueued": 0, "skipped": 0, "enabled": 0}
    enqueued = 0
    skipped = 0
    for rule in enabled:
        slot = current_slot(rule.interval_minutes, now)
        if rule.last_slot == slot:
            continue
        if in_quiet_window(now, rule.quiet_start, rule.quiet_end):
            await mark_trend_digest_run(session, rule.id, slot=slot, status="SKIPPED_QUIET")
            skipped += 1
            continue
        preview = await build_trend_digest(
            session, rule, services, now=now, record_baseline=True
        )
        if preview.item_count == 0:
            await mark_trend_digest_run(session, rule.id, slot=slot, status="SKIPPED_EMPTY")
            skipped += 1
            continue
        if not preview.triggered_threshold:
            await mark_trend_digest_run(
                session, rule.id, slot=slot, status="SKIPPED_THRESHOLD"
            )
            skipped += 1
            continue
        event_id = str(uuid5(NAMESPACE_URL, f"tickradar:trend-digest:{rule.id}:{slot}"))
        payload = {
            "kind": "TREND_DIGEST",
            "rule_id": rule.id,
            "slot": slot,
            "full_text": preview.full_text,
            "feishu_card": preview.feishu_card,
        }
        if rule.channel_ids or rule.include_in_app:
            await enqueue_for_channel_ids(
                session,
                event_id,
                preview.title,
                preview.short_body,
                payload,
                channel_ids=rule.channel_ids,
                include_in_app=rule.include_in_app,
            )
        else:
            await enqueue_for_channels(
                session, event_id, preview.title, preview.short_body, payload, rule.channels
            )
        await mark_trend_digest_run(
            session, rule.id, slot=slot, status="SENT", sent_at=now.isoformat()
        )
        enqueued += 1
    return {"enqueued": enqueued, "skipped": skipped, "enabled": len(enabled)}
