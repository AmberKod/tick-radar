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

from pydantic import BaseModel, PrivateAttr

from cross_market.modules.exchange_trends.application.candidates import list_candidates
from cross_market.modules.notifications.application.service import (
    enqueue_for_channel_ids,
    enqueue_for_channels,
)
from cross_market.modules.notifications.application.symbol_names import (
    display_symbol,
    load_symbol_names,
    short_symbol,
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
# 飞书 K 线图使用的蜡烛周期（30 分钟规则复用 15m 数据）与图内 ASCII 周期标签。
KLINE_INTERVALS = {5: ("5m", "5M"), 15: ("15m", "15M"), 30: ("15m", "15M"), 60: ("1h", "1H")}
KLINE_BARS = 48
KLINE_MAX_CHARTS = 2
KLINE_IMG_PREFIX = "__kline__:"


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
    # K 线图渲染规格（含 OHLCV 数据）；不随预览接口序列化，仅入队时写入 payload 供发送端渲染上传。
    _kline_charts: list[dict] = PrivateAttr(default_factory=list)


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
    candle_service: object | None = None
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


def _fmt_amount(value: Decimal | None, suffix: str = "") -> str:
    """金额统一保留两位小数并带千分位，避免账户权益出现超长小数。"""
    if value is None:
        return "—"
    rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{rounded:,.2f}{suffix}"


def _non_zero(value: Decimal | None) -> bool:
    return value is not None and abs(value) >= Decimal("0.005")


def _feishu_pct(value: Decimal | None) -> str:
    text = _fmt_pct(value)
    if value is None or value == 0:
        return text
    # 按中国市场红涨绿跌配色，并加 ▲/▼ 指向三角形
    color = "red" if value > 0 else "green"
    arrow = "▲" if value > 0 else "▼"
    return f"<font color='{color}'>{arrow} {text}</font>"


def _feishu_signed(value: Decimal | None, suffix: str = "") -> str:
    text = _fmt_signed(value, suffix)
    if value is None or value == 0:
        return text
    color = "red" if value > 0 else "green"
    arrow = "▲" if value > 0 else "▼"
    return f"<font color='{color}'>{arrow} {text}</font>"


def _pct_delta(now_price: Decimal | None, prev_price: Decimal | None) -> Decimal | None:
    if now_price is None or prev_price is None or prev_price <= 0:
        return None
    return (now_price - prev_price) / prev_price * Decimal("100")


def _window_change_md(
    window_pct: Decimal | None,
    window_label: str,
    interval_minutes: int,
    one_hour: Decimal | None,
) -> str:
    """周期涨跌展示；1 小时周期与 1h 同值，不再重复展示 1h 列。"""
    text = f"{window_label} {_feishu_pct(window_pct)}"
    if interval_minutes != 60 and one_hour is not None:
        text += f" · 1h {_feishu_pct(one_hour)}"
    return text


def _window_change_plain(
    window_pct: Decimal | None,
    window_label: str,
    interval_minutes: int,
    one_hour: Decimal | None,
) -> str:
    text = f"{window_label} {_fmt_pct(window_pct)}"
    if interval_minutes != 60 and one_hour is not None:
        text += f" · 1h {_fmt_pct(one_hour)}"
    return text


TABLE_PAGE_SIZE = 10
MAX_CARD_TABLES = 5


def _option(text: str, color: str) -> list[dict]:
    return [{"text": text, "color": color}]


def _col(name: str, display_name: str, data_type: str, width: str) -> dict:
    """表格列定义；统一左对齐（表头与单元格对齐方式保持一致）。"""
    return {
        "name": name,
        "display_name": display_name,
        "data_type": data_type,
        "width": width,
    }


def _pct_option(value: Decimal | None) -> list[dict]:
    """飞书表格 options 单元格：红涨绿跌 + ▲/▼，0/缺失用蓝色默认标签。"""
    if value is None or value == 0:
        return _option(_fmt_pct(value), "blue")
    arrow = "▲" if value > 0 else "▼"
    return _option(f"{arrow} {_fmt_pct(value)}", "red" if value > 0 else "green")


def _signed_option(value: Decimal | None, suffix: str = "") -> list[dict]:
    if value is None or value == 0:
        return _option(_fmt_signed(value, suffix), "blue")
    arrow = "▲" if value > 0 else "▼"
    return _option(f"{arrow} {_fmt_signed(value, suffix)}", "red" if value > 0 else "green")


def _arrow_value(value: Decimal | None, text: str) -> str:
    """为数值文本加 ▲/▼ 前缀；0 或缺失不加。"""
    if value is None or value == 0:
        return text
    return f"{'▲' if value > 0 else '▼'} {text}"


def _append_tables(
    elements: list[dict],
    columns: list[dict],
    rows: list[dict],
    budget: list[int],
) -> int:
    """写入一张飞书 2.0 原生表格，返回已写入的行数。

    行数超过 page_size 时由飞书客户端自动分页（避免拆成多张表重复表头、撑高卡片触发「展开」）；
    卡片 2.0 单卡最多 5 个表格组件，预算用尽后由调用方把剩余行退回 Markdown。
    """
    if not rows or budget[0] <= 0:
        return 0
    budget[0] -= 1
    elements.append(
        {
            "tag": "table",
            "page_size": TABLE_PAGE_SIZE,
            "row_height": "low",
            "header_style": {
                "background_style": "grey",
                "bold": True,
                "lines": 1,
                "text_align": "left",
            },
            "columns": columns,
            "rows": rows,
        }
    )
    return len(rows)


def _metric_tile(label: str, value: str, sub: str = "", sub_color: str = "grey") -> dict:
    """灰底指标块：上方灰色标签、中间大号数值、下方可选说明。"""
    elements: list[dict] = [
        {
            "tag": "div",
            "text": {
                "tag": "plain_text",
                "content": label,
                "text_size": "normal",
                "text_align": "left",
                "text_color": "grey",
            },
        },
        {
            "tag": "div",
            "text": {
                "tag": "plain_text",
                "content": value,
                "text_size": "heading",
                "text_align": "left",
                "text_color": "default",
            },
        },
    ]
    if sub:
        elements.append(
            {
                "tag": "markdown",
                "content": f"<font color='{sub_color}'>{sub}</font>",
                "text_align": "left",
                "text_size": "normal",
            }
        )
    return {
        "tag": "column",
        "width": "weighted",
        "weight": 1,
        "vertical_align": "top",
        "vertical_spacing": "4px",
        "background_style": "grey",
        "padding": "8px",
        "elements": elements,
    }


def _metric_grid(tiles: list[dict]) -> list[dict]:
    """每行两列等分排布指标块。"""
    grids: list[dict] = []
    for start in range(0, len(tiles), 2):
        chunk = tiles[start : start + 2]
        grids.append(
            {
                "tag": "column_set",
                "flex_mode": "bisect" if len(chunk) == 2 else "none",
                "horizontal_spacing": "8px",
                "columns": chunk,
            }
        )
    return grids


def _movers_md(rows: list[dict]) -> str | None:
    """涨跌幅 TOP3 彩色标签摘要；rows 已按周期涨跌幅从高到低排序。"""
    positive = [r for r in rows if r["win_pct"] is not None and r["win_pct"] > 0]
    negative = [r for r in rows if r["win_pct"] is not None and r["win_pct"] < 0]
    lines: list[str] = []
    if positive:
        tags = " ".join(
            f"<text_tag color='red'>▲ {r.get('name') or r['symbol']} "
            f"{_fmt_pct(r['win_pct'])}</text_tag>"
            for r in positive[:3]
        )
        lines.append(f"**涨幅 TOP** {tags}")
    if negative:
        worst = sorted(negative, key=lambda r: r["win_pct"])[:3]
        tags = " ".join(
            f"<text_tag color='green'>▼ {r.get('name') or r['symbol']} "
            f"{_fmt_pct(r['win_pct'])}</text_tag>"
            for r in worst
        )
        lines.append(f"**跌幅 TOP** {tags}")
    return "\n".join(lines) if lines else None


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


async def _load_kline_charts(
    candle_service,
    venue: str,
    rows: list[dict],
    interval_minutes: int,
    budget: list[int],
) -> tuple[list[dict], list[dict]]:
    """为持仓涨幅/跌幅第一名各取一段 K 线，返回 (飞书 img 元素, payload 图表规格)。"""
    if candle_service is None or budget[0] <= 0 or not rows:
        return [], []
    positive = [e for e in rows if e["win_pct"] is not None and e["win_pct"] > 0]
    negative = [e for e in rows if e["win_pct"] is not None and e["win_pct"] < 0]
    targets: list[dict] = []
    if positive:
        targets.append(positive[0])
    if negative:
        targets.append(min(negative, key=lambda e: e["win_pct"]))
    interval_code, interval_label = KLINE_INTERVALS.get(interval_minutes, ("1h", "1H"))
    elements: list[dict] = []
    specs: list[dict] = []
    for entry in targets:
        if budget[0] <= 0:
            break
        cx_symbol = f"CX:{venue}:PERP:{entry['symbol']}"
        try:
            response = await candle_service.get_candles(
                cx_symbol, interval_code, KLINE_BARS, refresh=False
            )
        except Exception:  # noqa: BLE001 - K 线失败不影响播报主体
            continue
        bars = list(getattr(response, "bars", []) or [])
        if not bars:
            continue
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
        budget[0] -= 1
        key = f"{venue}:{entry['symbol']}"
        chart_title = entry.get("display") or entry["symbol"]
        specs.append(
            {
                "key": key,
                "symbol": entry["symbol"],
                "title": chart_title,
                "interval": interval_label,
                "change_pct": (
                    float(entry["win_pct"]) if entry["win_pct"] is not None else None
                ),
                "bars": chart_bars,
            }
        )
        elements.append(
            {
                "tag": "img",
                "img_key": f"{KLINE_IMG_PREFIX}{key}",
                "alt": {
                    "tag": "plain_text",
                    "content": f"{chart_title} {interval_label}",
                },
                "scale_type": "fit_horizontal",
                "corner_radius": "6px",
                "preview": True,
                "margin": "0px",
            }
        )
    return elements, specs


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
    symbol_names = await load_symbol_names(session)
    text_sections: list[str] = []
    short_lines: list[str] = []
    card_elements: list[dict | list[dict]] = []
    table_budget = [MAX_CARD_TABLES]
    kline_charts: list[dict] = []
    kline_budget = [KLINE_MAX_CHARTS]

    total_items = 0
    total_contract_pos = 0
    total_candidates = 0
    total_stock_items = 0
    total_contract_pnl = Decimal(0)
    has_contract_pnl = False
    total_display_pnl = Decimal(0)
    has_display_pnl = False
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

            grouped: dict[str, dict] = {}
            venue_pnl = Decimal(0)
            long_count = sum(1 for pos in positions if pos.hold_side == "long")
            short_count = sum(1 for pos in positions if pos.hold_side == "short")
            local_up = 0
            local_down = 0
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
                side = "多" if pos.hold_side == "long" else "空"
                lev = f"{pos.leverage}x" if pos.leverage else ""
                entry = grouped.get(sym)
                if entry is None:
                    entry = {
                        "symbol": sym,
                        "name": short_symbol(sym, symbol_names),
                        "display": display_symbol(sym, symbol_names),
                        "price_str": price_str,
                        "win_pct": win_pct,
                        "c1h": c1h,
                        "c24h": c24h,
                        "upl": Decimal(0),
                        "has_upl": False,
                        "pnl_delta": Decimal(0),
                        "has_delta": False,
                        "sides": [],
                    }
                    grouped[sym] = entry
                # 同合约双向持仓（多 + 空）合并为一行：方向标签并列展示，盈亏取净额
                entry["sides"].append((side, lev))
                if upl is not None:
                    entry["upl"] += upl
                    entry["has_upl"] = True
                if pnl_delta is not None:
                    entry["pnl_delta"] += pnl_delta
                    entry["has_delta"] = True

            rows = list(grouped.values())
            for entry in rows:
                win_pct = entry["win_pct"]
                track_change(win_pct)
                if win_pct is not None and win_pct > 0:
                    local_up += 1
                elif win_pct is not None and win_pct < 0:
                    local_down += 1

            if rows:
                position_total = len(positions)
                total_items += position_total
                total_contract_pos += position_total
                # 按周期涨跌幅从高到低排序（涨幅在前、跌幅在后），便于一眼看出强弱顺序。
                rows.sort(
                    key=lambda item: (
                        item["win_pct"] is not None,
                        item["win_pct"] if item["win_pct"] is not None else Decimal(0),
                        item["upl"] if item["has_upl"] else Decimal(0),
                    ),
                    reverse=True,
                )
                shown = rows[: rule.top_n]
                upl_summary = acc_upl if acc_upl is not None else venue_pnl
                total_display_pnl += upl_summary
                has_display_pnl = True
                plain_lines = [
                    f"【{label} 合约持仓（{len(rows)}个合约/{position_total}笔）】"
                    + (
                        f"权益 {_fmt_amount(equity_val, 'U')}"
                        + (
                            f"（Δ{_fmt_signed(equity_delta, 'U')}）"
                            if _non_zero(equity_delta)
                            else ""
                        )
                        + " · "
                        if equity_val is not None
                        else ""
                    )
                    + f"浮盈亏 {_fmt_signed(upl_summary, 'U')} · 多 {long_count} / 空 {short_count}"
                    + f" · 涨 {local_up} / 跌 {local_down}"
                    + f"（按{window_label}涨跌幅从高到低排序）"
                ]
                section_md = (
                    f"**{label} 合约持仓** · {len(rows)} 个合约（{position_total} 笔）"
                    f" · 按 {window_label} 涨跌幅从高到低排序"
                )
                if _non_zero(equity_delta):
                    delta_text = _arrow_value(equity_delta, _fmt_signed(equity_delta, " U"))
                    delta_sub = f"较上次 {delta_text}"
                    delta_color = "red" if equity_delta > 0 else "green"
                else:
                    delta_sub = "较上次持平" if equity_val is not None else ""
                    delta_color = "grey"
                metric_tiles = [
                    _metric_tile(
                        "账户权益",
                        _fmt_amount(equity_val, " U") if equity_val is not None else "—",
                        delta_sub,
                        delta_color,
                    ),
                    _metric_tile(
                        "持仓浮盈亏",
                        _arrow_value(upl_summary, _fmt_signed(upl_summary, " U")),
                        f"多 {long_count} · 空 {short_count}",
                        "grey",
                    ),
                    _metric_tile(
                        "持仓笔数",
                        f"{position_total} 笔",
                        f"{len(rows)} 个合约",
                        "grey",
                    ),
                    _metric_tile(
                        "涨跌分布",
                        f"▲ {local_up} · ▼ {local_down}",
                        f"{window_label}周期",
                        "grey",
                    ),
                ]
                has_one_hour = rule.interval_minutes != 60
                table_columns = [
                    _col("symbol", "合约", "lark_md", "20%" if has_one_hour else "22%"),
                    _col("side", "方向", "options", "15%" if has_one_hour else "16%"),
                    _col("price", "现价", "text", "13%" if has_one_hour else "15%"),
                    _col(
                        "window",
                        window_label,
                        "options",
                        "14%" if has_one_hour else "15%",
                    ),
                ]
                if has_one_hour:
                    table_columns.append(_col("one_hour", "1h", "options", "11%"))
                table_columns.extend(
                    [
                        _col("day24", "24h", "lark_md", "11%" if has_one_hour else "14%"),
                        _col(
                            "pnl",
                            "盈亏",
                            "options",
                            "16%" if has_one_hour else "18%",
                        ),
                    ]
                )
                md_lines = []
                table_rows = []
                for rank, entry in enumerate(shown, 1):
                    sym = entry["symbol"]
                    price_str = entry["price_str"]
                    win_pct = entry["win_pct"]
                    c1h = entry["c1h"]
                    c24h = entry["c24h"]
                    upl_val = entry["upl"] if entry["has_upl"] else None
                    delta_val = entry["pnl_delta"] if entry["has_delta"] else None
                    sides = sorted(entry["sides"], key=lambda item: 0 if item[0] == "多" else 1)
                    side_desc = " / ".join(f"{side}{lev}" for side, lev in sides)
                    delta_str = f" Δ{_fmt_signed(delta_val)}" if _non_zero(delta_val) else ""
                    change_plain = _window_change_plain(
                        win_pct, window_label, rule.interval_minutes, c1h
                    )
                    change_md = _window_change_md(
                        win_pct, window_label, rule.interval_minutes, c1h
                    )
                    display = entry["display"]
                    plain_lines.append(
                        f"{rank}. {display} [{side_desc}] 现价 {_fmt_price(price_str)} | "
                        f"{change_plain} | "
                        f"24h {_fmt_pct(c24h)} | 盈亏 {_fmt_signed(upl_val, 'U')}{delta_str}"
                    )
                    md_lines.append(
                        f"**{rank}. {display}** `{side_desc}` · `{_fmt_price(price_str)}` · "
                        f"{change_md} · "
                        f"24h {_feishu_pct(c24h)} · 盈亏 {_feishu_signed(upl_val, 'U')}{delta_str}"
                    )
                    side_tags = [
                        {"text": f"{side}{lev}", "color": "blue" if side == "多" else "orange"}
                        for side, lev in sides
                    ]
                    table_row = {
                        "symbol": f"**{display}**",
                        "side": side_tags,
                        "price": _fmt_price(price_str),
                        "window": _pct_option(win_pct),
                        "day24": _feishu_pct(c24h),
                        "pnl": _signed_option(upl_val, "U"),
                    }
                    if has_one_hour:
                        table_row["one_hour"] = _pct_option(c1h)
                    table_rows.append(table_row)
                if len(rows) > rule.top_n:
                    rest = len(rows) - rule.top_n
                    plain_lines.append(f"  （其余 {rest} 个合约已省略，按涨跌幅排序）")
                text_sections.append("\n".join(plain_lines))
                short_lines.append(
                    f"{label}持仓 {len(rows)}个合约/{position_total}笔 "
                    f"浮盈亏{_fmt_signed(upl_summary, 'U')}："
                    + "，".join(
                        f"{entry['name']}({_fmt_pct(entry['win_pct'])})"
                        for entry in shown[:3]
                    )
                )
                section_elements: list[dict] = [
                    {"tag": "markdown", "content": section_md}
                ]
                section_elements.extend(_metric_grid(metric_tiles))
                movers_md = _movers_md(rows)
                if movers_md:
                    section_elements.append({"tag": "markdown", "content": movers_md})
                kline_elements, new_specs = await _load_kline_charts(
                    services.candle_service,
                    venue,
                    rows,
                    rule.interval_minutes,
                    kline_budget,
                )
                if new_specs:
                    kline_charts.extend(new_specs)
                if len(kline_elements) == 1:
                    section_elements.append(kline_elements[0])
                elif kline_elements:
                    section_elements.append(
                        {
                            "tag": "column_set",
                            "flex_mode": "bisect",
                            "horizontal_spacing": "8px",
                            "columns": [
                                {
                                    "tag": "column",
                                    "width": "weighted",
                                    "weight": 1,
                                    "elements": [element],
                                }
                                for element in kline_elements
                            ],
                        }
                    )
                consumed = _append_tables(
                    section_elements, table_columns, table_rows, table_budget
                )
                if consumed < len(table_rows):
                    section_elements.append(
                        {"tag": "markdown", "content": "\n".join(md_lines[consumed:])}
                    )
                if len(rows) > rule.top_n:
                    section_elements.append(
                        {
                            "tag": "markdown",
                            "content": f"*其余 {rest} 个合约已省略（按涨跌幅排序）*",
                        }
                    )
                card_elements.append(section_elements)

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
                    cand_rows.append(
                        (
                            sym,
                            display_symbol(sym, symbol_names),
                            short_symbol(sym, symbol_names),
                            price_str,
                            win_pct,
                            c1h,
                            c24h,
                            c7d,
                        )
                    )
                total_items += len(cand_rows)
                total_candidates += len(cand_rows)
                cand_rows.sort(
                    key=lambda item: (
                        item[4] is not None,
                        item[4] if item[4] is not None else Decimal(0),
                    ),
                    reverse=True,
                )
                shown = cand_rows[: rule.top_n]
                plain_lines = [
                    f"【{label} 合约候选（{len(cand_rows)}只）】按{window_label}涨跌幅从高到低排序"
                ]
                summary_md = (
                    f"**{label} 合约候选（{len(cand_rows)} 只）** · "
                    f"按{window_label}涨跌幅从高到低排序"
                )
                has_one_hour = rule.interval_minutes != 60
                table_columns = [
                    _col("symbol", "合约", "lark_md", "24%" if has_one_hour else "28%"),
                    _col("price", "现价", "text", "16%" if has_one_hour else "20%"),
                    _col(
                        "window",
                        window_label,
                        "options",
                        "14%" if has_one_hour else "18%",
                    ),
                ]
                if has_one_hour:
                    table_columns.append(_col("one_hour", "1h", "options", "12%"))
                table_columns.extend(
                    [
                        _col("day24", "24h", "lark_md", "16%" if has_one_hour else "17%"),
                        _col("day7", "7d", "lark_md", "18%" if has_one_hour else "17%"),
                    ]
                )
                md_lines = []
                table_rows = []
                for rank, (
                    _sym,
                    display,
                    _short,
                    price_str,
                    win_pct,
                    c1h,
                    c24h,
                    c7d,
                ) in enumerate(shown, 1):
                    change_plain = _window_change_plain(
                        win_pct, window_label, rule.interval_minutes, c1h
                    )
                    change_md = _window_change_md(
                        win_pct, window_label, rule.interval_minutes, c1h
                    )
                    plain_lines.append(
                        f"{rank}. {display} 现价 {_fmt_price(price_str)} | "
                        f"{change_plain} | "
                        f"24h {_fmt_pct(c24h)} | 7d {_fmt_pct(c7d)}"
                    )
                    md_lines.append(
                        f"**{rank}. {display}** · `{_fmt_price(price_str)}` · "
                        f"{change_md} · "
                        f"24h {_feishu_pct(c24h)} · 7d {_feishu_pct(c7d)}"
                    )
                    table_row = {
                        "symbol": f"**{display}**",
                        "price": _fmt_price(price_str),
                        "window": _pct_option(win_pct),
                        "day24": _feishu_pct(c24h),
                        "day7": _feishu_pct(c7d),
                    }
                    if has_one_hour:
                        table_row["one_hour"] = _pct_option(c1h)
                    table_rows.append(table_row)
                text_sections.append("\n".join(plain_lines))
                short_lines.append(
                    f"{label}候选 {len(cand_rows)}只："
                    + "，".join(
                        f"{item[2]}({_fmt_pct(item[4])})" for item in shown[:3]
                    )
                )
                card_elements.append({"tag": "markdown", "content": summary_md})
                consumed = _append_tables(
                    card_elements, table_columns, table_rows, table_budget
                )
                if consumed < len(table_rows):
                    card_elements.append(
                        {"tag": "markdown", "content": "\n".join(md_lines[consumed:])}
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
                key=lambda r: r[2] if r[2] is not None else (r[3] or Decimal(0)),
                reverse=True,
            )
            shown = rows[: rule.top_n]
            plain_lines = [f"【股票持仓（{len(rows)}只）】按{window_label}涨跌幅从高到低排序"]
            summary_md = (
                f"**股票持仓（{len(rows)} 只）** · 按{window_label}涨跌幅从高到低排序"
            )
            table_columns = [
                _col("symbol", "代码", "lark_md", "16%"),
                _col("name", "名称", "text", "20%"),
                _col("price", "现价", "text", "16%"),
                _col("window", window_label, "options", "16%"),
                _col("day", "日涨跌", "options", "15%"),
                _col("pnl", "浮盈亏", "options", "17%"),
            ]
            md_lines = []
            table_rows = []
            for rank, (item, price_str, win_pct, day_pct, pnl_pct) in enumerate(shown, 1):
                plain_lines.append(
                    f"{rank}. {item['symbol']} {item['name']} 现价 {_fmt_price(price_str)} "
                    f"{item['currency']} | {window_label} {_fmt_pct(win_pct)} | "
                    f"日涨跌 {_fmt_pct(day_pct)} | 浮盈亏 {_fmt_pct(pnl_pct)}"
                )
                md_lines.append(
                    f"**{rank}. {item['symbol']}** {item['name']} `{_fmt_price(price_str)}` · "
                    f"{window_label} {_feishu_pct(win_pct)} · "
                    f"日 {_feishu_pct(day_pct)} · 浮盈亏 {_feishu_pct(pnl_pct)}"
                )
                table_rows.append(
                    {
                        "symbol": f"**{item['symbol']}**",
                        "name": f"{item['name']} {item['currency']}".strip(),
                        "price": _fmt_price(price_str),
                        "window": _pct_option(win_pct),
                        "day": _pct_option(day_pct),
                        "pnl": _pct_option(pnl_pct),
                    }
                )
            text_sections.append("\n".join(plain_lines))
            short_lines.append(f"股票持仓 {len(rows)}只")
            card_elements.append({"tag": "markdown", "content": summary_md})
            consumed = _append_tables(
                card_elements, table_columns, table_rows, table_budget
            )
            if consumed < len(table_rows):
                card_elements.append(
                    {"tag": "markdown", "content": "\n".join(md_lines[consumed:])}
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
                key=lambda r: r[3] if r[3] is not None else (r[4] or Decimal(0)),
                reverse=True,
            )
            shown = rows[: rule.top_n]
            plain_lines = [f"【股票自选（{len(rows)}只）】按{window_label}涨跌幅从高到低排序"]
            summary_md = (
                f"**股票自选（{len(rows)} 只）** · 按{window_label}涨跌幅从高到低排序"
            )
            table_columns = [
                _col("symbol", "代码", "lark_md", "20%"),
                _col("name", "名称", "text", "26%"),
                _col("price", "现价", "text", "18%"),
                _col("window", window_label, "options", "18%"),
                _col("day", "日涨跌", "options", "18%"),
            ]
            md_lines = []
            table_rows = []
            for rank, (sym, name, price_str, win_pct, day_pct) in enumerate(shown, 1):
                plain_lines.append(
                    f"{rank}. {sym} {name} 现价 {_fmt_price(price_str)} | "
                    f"{window_label} {_fmt_pct(win_pct)} | 日涨跌 {_fmt_pct(day_pct)}"
                )
                md_lines.append(
                    f"**{rank}. {sym}** {name} `{_fmt_price(price_str)}` · "
                    f"{window_label} {_feishu_pct(win_pct)} · 日 {_feishu_pct(day_pct)}"
                )
                table_rows.append(
                    {
                        "symbol": f"**{sym}**",
                        "name": name or "—",
                        "price": _fmt_price(price_str),
                        "window": _pct_option(win_pct),
                        "day": _pct_option(day_pct),
                    }
                )
            text_sections.append("\n".join(plain_lines))
            short_lines.append(
                f"股票自选 {len(rows)}只："
                + "，".join(f"{sym}({_fmt_pct(day_pct)})" for sym, _, _, _, day_pct in shown[:3])
            )
            card_elements.append({"tag": "markdown", "content": summary_md})
            consumed = _append_tables(
                card_elements, table_columns, table_rows, table_budget
            )
            if consumed < len(table_rows):
                card_elements.append(
                    {"tag": "markdown", "content": "\n".join(md_lines[consumed:])}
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
    if has_display_pnl or has_contract_pnl:
        pnl_for_title = total_display_pnl if has_display_pnl else total_contract_pnl
        summary_parts.append(f"浮盈亏{_fmt_signed(pnl_for_title, 'U')}")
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
                "tag": "markdown",
                "content": "当前所选监控范围内暂无持仓或候选标的。",
            }
        )
    else:
        full_text = (
            f"{title}\n{time_line}\n\n"
            + "\n\n".join(text_sections)
            + "\n\n注：数据来自只读观察快照，不构成投资建议。"
        )
        short_body = (f"{time_line}\n" + "\n".join(short_lines))[:1800]

    # 飞书卡片 JSON 2.0：红涨绿跌头部色条 + 时间摘要 + 原生表格 + 脚注
    header_template = "blue"
    if up_count > down_count:
        header_template = "red"
    elif down_count > up_count:
        header_template = "green"
    spaced_elements: list[dict] = [
        {
            "tag": "markdown",
            "content": (
                f"**时间**：{local_ts} GMT+8 · **周期**：{window_label} · "
                f"涨 **{up_count}** / 跌 **{down_count}**"
            ),
        }
    ]
    for elem in card_elements:
        spaced_elements.append({"tag": "hr"})
        if isinstance(elem, list):
            spaced_elements.extend(elem)
        else:
            spaced_elements.append(elem)
    spaced_elements.append({"tag": "hr"})
    spaced_elements.append(
        {
            "tag": "markdown",
            "content": (
                "<font color='grey'>TickRadar 只读观察快照 · 仅供监控，不构成投资建议</font>"
            ),
        }
    )
    feishu_card = {
        "schema": "2.0",
        "config": {"width_mode": "fill"},
        "header": {
            "title": {"tag": "plain_text", "content": title},
            "template": header_template,
        },
        "body": {"elements": spaced_elements},
    }

    response = TrendDigestPreviewResponse(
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
    response._kline_charts = kline_charts
    return response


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
    if preview._kline_charts:
        payload["feishu_kline_charts"] = preview._kline_charts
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
        if preview._kline_charts:
            payload["feishu_kline_charts"] = preview._kline_charts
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
