"""交互机器人的只读数据工具：只读取 Redis 缓存与数据库，不触发任何上游刷新或写操作。"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from cross_market.modules.feishu_bot.application.analysis import analyze_bars
from cross_market.modules.market_data.application.schemas import QuoteDTO
from cross_market.modules.market_data.application.service import QuoteService
from cross_market.modules.notifications.application.symbol_names import load_symbol_names
from cross_market.modules.portfolio.application.summary import list_all_positions
from cross_market.modules.symbol_pools.application import service as pool_service
from cross_market.modules.symbol_pools.application.service import list_events

STOCK_PREFIXES = ("US", "HK", "CN")
CONTRACT_VENUES = ("BITGET", "BINANCE")
TRENDS_CACHE_KEY = "exchange_trends:{slug}:v1"
TRENDS_MEMORY_TTL = 5.0
KLINE_MIN_BARS = 20
KLINE_MAX_BARS = 120
KLINE_DEFAULT_BARS = 60
CONTRACT_INTERVALS = ("1h", "1d")
INTERVAL_LABELS = {"1d": "日K", "1h": "1H"}
BEIJING = ZoneInfo("Asia/Shanghai")
MARKET_STATE_LABELS = {
    "REGULAR_SESSION": "常规交易时段（盘中）",
    "LUNCH_BREAK": "午间休市",
    "PRE_MARKET": "盘前",
    "AFTER_HOURS": "盘后",
    "OVERNIGHT_SESSION": "夜盘",
    "OUTSIDE_REGULAR_SESSION": "常规交易时段之外（盘前/盘后/夜盘未区分）",
    "CLOSED": "休市",
    "UNKNOWN": "市场状态未知",
    "ALWAYS_OPEN": "7×24 小时连续交易",
}

TOOL_SPECS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "get_quote",
            "description": (
                "查询 TickRadar 缓存中的最新行情。支持交易所 USDT 永续合约"
                "（如 BTCUSDT、AAPLUSDT、MUUSDT、BITGET:ETHUSDT）与证券"
                "（如 US:AAPL、HK:00700、CN:600519）。"
                "用户问「合约」时必须传 market_type=CONTRACT（股票类合约代码为 AAPLUSDT、"
                "MUUSDT 这种「基础代码+USDT」形式，不知道代码先调用 search_symbols）。"
                "返回的 market_state_label 是时段中文标签，回答时必须原样引用。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol": {
                        "type": "string",
                        "description": "标的代码，如 US:AAPL、AAPLUSDT、BTCUSDT",
                    },
                    "market_type": {
                        "type": "string",
                        "enum": ["AUTO", "SECURITY", "CONTRACT"],
                        "description": "AUTO 自动识别；问合约传 CONTRACT；问股票/证券传 SECURITY",
                    },
                },
                "required": ["symbol"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_symbols",
            "description": (
                "按中文名或代码关键词搜索 TickRadar 已覆盖的标的"
                "（标的池成员、交易所 USDT 永续合约、"
                "缓存证券），返回 kind（SECURITY / EXCHANGE_CONTRACT）、venue、symbol 与中文名。"
                "用户提到「合约」或不确定代码时先调用它，例如搜索「苹果」可找到 AAPLUSDT 合约"
                "与 US:AAPL 证券。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {
                        "type": "string",
                        "description": "中文名或代码关键词，如「苹果」「美光」「AAPL」「BTC」",
                    },
                },
                "required": ["keyword"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_kline_analysis",
            "description": (
                "查询指定标的的 K 线、技术指标与形态分析（趋势、均线、MACD、KDJ、RSI、BOLL、"
                "量价、支撑压力、K 线形态），同时返回最新行情摘要；调用后系统会自动把 K 线图"
                "附在回答卡片下方。支持证券（US:AAPL、HK:00700、CN:600519）与 USDT 永续合约"
                "（BTCUSDT、AAPLUSDT、MUUSDT、BITGET:BTCUSDT）。"
                "用户问「XX 合约」时必须传 market_type=CONTRACT 并使用合约代码（如 AAPLUSDT），"
                "不得用 US:AAPL 等证券代码代替合约；不知道合约代码先调用 search_symbols。"
                "用户询问走势、形态、技术面或 K 线时必须调用。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol": {
                        "type": "string",
                        "description": "标的代码，如 US:AAPL、AAPLUSDT、BTCUSDT",
                    },
                    "market_type": {
                        "type": "string",
                        "enum": ["AUTO", "SECURITY", "CONTRACT"],
                        "description": "AUTO 自动识别；问合约传 CONTRACT；问股票/证券传 SECURITY",
                    },
                    "interval": {
                        "type": "string",
                        "enum": ["1h", "1d"],
                        "description": "K 线周期：证券固定 1d；合约支持 1h 或 1d，默认 1h",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "K 线根数，20-120，默认 60",
                    },
                },
                "required": ["symbol"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_symbol_pools",
            "description": "列出所有标的池、池内成员及其缓存行情与规则名称。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_pool_events",
            "description": "查询标的池最近的阈值触发历史（命中标的、触发条件、时间）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "pool_name": {
                        "type": "string",
                        "description": "标的池名称关键词，留空查询全部标的池",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "返回条数，1-10，默认 5",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_positions",
            "description": "列出当前所有账户的非零持仓（数量、总成本、平均成本）。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value


def _beijing_time(value: Any) -> str | None:
    """把缓存里的 ISO 时间换算成北京时间字符串，避免模型自行做时区换算出错。"""
    if value is None:
        return None
    moment = value
    if isinstance(moment, str):
        try:
            moment = datetime.fromisoformat(moment.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(moment, datetime):
        return None
    if moment.tzinfo is None or moment.utcoffset() is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M:%S GMT+8")


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(str(value))
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


class BotDataProvider:
    """只读数据访问：Redis 行情缓存 + MySQL 业务表。"""

    def __init__(
        self,
        *,
        session_factory,
        redis,
        calendar=None,
        us_session=None,
        clock=None,
        history_service=None,
        candle_service=None,
    ):
        self.session_factory = session_factory
        self.redis = redis
        self._clock = clock or (lambda: datetime.now(UTC))
        self._us_session = us_session
        self.history_service = history_service
        self.candle_service = candle_service
        # 复用 QuoteService.present：与 API 返回同一套市场时段/时效判定口径，
        # 日历在读取时计算，避免把缓存写入瞬间的状态当成现在。
        self._presenter = QuoteService(None, None, None, calendar=calendar, us_session=us_session)
        self._trends_memory: dict[str, tuple[float, dict]] = {}

    async def _us_snapshot(self):
        if self._us_session is None:
            return None
        try:
            return await self._us_session.status()
        except Exception:  # noqa: BLE001 - 时段探针失败退回日历判定
            return None

    async def _read_json(self, key: str) -> dict | None:
        try:
            raw = await self.redis.get(key)
        except Exception:  # noqa: BLE001 - 缓存故障按缺失处理
            return None
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    async def _trends_snapshot(self, venue: str) -> tuple[dict[str, dict], dict]:
        now = time.monotonic()
        cached = self._trends_memory.get(venue)
        if cached is not None and now - cached[0] < TRENDS_MEMORY_TTL:
            return cached[1]["contracts"], cached[1]["meta"]
        data = await self._read_json(TRENDS_CACHE_KEY.format(slug=venue.lower()))
        contracts: dict[str, dict] = {}
        meta: dict = {}
        if data:
            for item in data.get("contracts") or []:
                if isinstance(item, dict) and item.get("symbol"):
                    contracts[str(item["symbol"]).upper()] = item
            meta = {
                "venue": data.get("venue", venue),
                "quality_status": data.get("quality_status"),
                "received_at": data.get("received_at"),
                "cache_age_seconds": data.get("cache_age_seconds"),
            }
        self._trends_memory[venue] = (now, {"contracts": contracts, "meta": meta})
        return contracts, meta

    async def _contract_quote(self, venue: str, symbol: str) -> dict | None:
        contracts, meta = await self._trends_snapshot(venue)
        item = contracts.get(symbol.upper())
        if item is None:
            return None
        return {
            "kind": "EXCHANGE_CONTRACT",
            "venue": venue,
            "symbol": symbol.upper(),
            "price": _text(item.get("last_price")),
            "change_5m_pct": _text(item.get("change_5m_pct")),
            "change_1h_pct": _text(item.get("change_1h_pct")),
            "change_24h_pct": _text(item.get("change_24h_pct")),
            "change_7d_pct": _text(item.get("change_7d_pct")),
            "funding_rate": _text(item.get("funding_rate")),
            "high_24h": _text(item.get("high_24h")),
            "low_24h": _text(item.get("low_24h")),
            "source_time": item.get("source_time_raw"),
            "quality_status": meta.get("quality_status"),
            "received_at": meta.get("received_at"),
            "received_at_beijing": _beijing_time(meta.get("received_at")),
            # 加密永续 7×24 连续交易，不套用证券的盘前/盘中/收盘标签。
            "market_status": "ALWAYS_OPEN",
            "market_state": "ALWAYS_OPEN",
            "market_state_label": MARKET_STATE_LABELS["ALWAYS_OPEN"],
            "market_state_reason": "7×24 小时连续交易，无开收盘概念",
        }

    async def _stock_quote(self, symbol: str) -> dict | None:
        data = await self._read_json(f"market:quote:{symbol.upper()}")
        if not data:
            return None
        try:
            quote = QuoteDTO.model_validate(data)
        except ValueError:
            quote = None
        if quote is not None:
            presented = self._presenter.present(quote, self._clock(), await self._us_snapshot())
            return {
                "kind": "SECURITY",
                "symbol": presented.symbol,
                "name": presented.name,
                "price": _text(presented.price),
                "change": _text(presented.change),
                "change_percent": _text(presented.change_percent),
                "currency": presented.currency,
                "source": presented.source,
                "source_time_status": presented.source_time_status,
                "market_status": presented.market_status,
                "market_state": presented.market_state,
                "market_state_label": MARKET_STATE_LABELS.get(
                    presented.market_state, presented.market_state
                ),
                "market_state_reason": presented.market_state_reason,
                "market_state_basis": presented.market_state_basis,
                "quality_status": presented.quality_status,
                "received_at": (
                    presented.received_at.isoformat() if presented.received_at else None
                ),
                "received_at_beijing": _beijing_time(presented.received_at),
            }
        # 缓存记录不完整（旧格式或测试夹具）时退回原始字段，不让单条脏数据拖垮问答。
        raw_state = data.get("market_state") or data.get("market_status")
        return {
            "kind": "SECURITY",
            "symbol": symbol.upper(),
            "name": data.get("name"),
            "price": _text(data.get("price")),
            "change": _text(data.get("change")),
            "change_percent": _text(data.get("change_percent")),
            "currency": data.get("currency"),
            "source": data.get("source"),
            "source_time_status": data.get("source_time_status"),
            "market_status": data.get("market_status"),
            "market_state": data.get("market_state"),
            "market_state_label": MARKET_STATE_LABELS.get(str(raw_state), raw_state),
            "received_at": data.get("received_at"),
            "received_at_beijing": _beijing_time(data.get("received_at")),
        }

    async def _spot_quote(self, venue: str, symbol: str) -> dict | None:
        data = await self._read_json(f"symbol_pools:spot:{venue}:{symbol}")
        if not data:
            return None
        return {
            "kind": "CRYPTO_SPOT",
            "venue": venue,
            "symbol": symbol,
            "price": _text(data.get("price")),
            "change_24h_pct": _text(data.get("change_24h")),
            "volume_24h": _text(data.get("volume_24h")),
            "market_status": "ALWAYS_OPEN",
            "market_state": "ALWAYS_OPEN",
            "market_state_label": MARKET_STATE_LABELS["ALWAYS_OPEN"],
            "market_state_reason": "7×24 小时连续交易，无开收盘概念",
        }

    # ---------- K 线与形态分析 ----------

    @staticmethod
    def _kline_limit(limit: Any) -> int:
        try:
            count = int(limit)
        except (TypeError, ValueError):
            count = KLINE_DEFAULT_BARS
        return max(KLINE_MIN_BARS, min(count, KLINE_MAX_BARS))

    async def _contract_targets(self, raw: str) -> list[tuple[str, str]]:
        """解析合约查询：显式 `VENUE:SYMBOL` 优先，其余补 USDT 后缀并优先已缓存场所。"""
        text = raw
        if ":" in raw:
            prefix, rest = raw.split(":", 1)
            if prefix in CONTRACT_VENUES and rest:
                return [(prefix, rest)]
            if prefix in STOCK_PREFIXES and rest:
                text = rest
        code = text if text.endswith("USDT") else f"{text}USDT"
        cached = [venue for venue in CONTRACT_VENUES if await self._contract_quote(venue, code)]
        ordered = cached + [venue for venue in CONTRACT_VENUES if venue not in cached]
        return [(venue, code) for venue in ordered]

    async def _security_targets(self, raw: str) -> list[tuple[str, str | None, str]]:
        if ":" in raw:
            prefix, rest = raw.split(":", 1)
            if prefix in STOCK_PREFIXES and rest:
                return [("SECURITY", None, f"{prefix}:{rest}")]
            return []
        for prefix in STOCK_PREFIXES:
            if await self._stock_quote(f"{prefix}:{raw}") is not None:
                return [("SECURITY", None, f"{prefix}:{raw}")]
        if raw.isalpha():
            # 未在缓存中的美股代码：直接尝试历史日线，由数据源决定是否存在。
            return [("SECURITY", None, f"US:{raw}")]
        if raw.isdigit():
            prefix = "CN" if len(raw) == 6 else "HK"
            return [("SECURITY", None, f"{prefix}:{raw}")]
        return []

    async def _kline_targets(
        self, raw: str, market_type: str = "AUTO"
    ) -> list[tuple[str, str | None, str]]:
        """解析 K 线标的：显式前缀 → 缓存命中的合约/证券 → 按代码形态兜底。"""
        mode = (market_type or "AUTO").strip().upper()
        if mode == "CONTRACT":
            return [
                ("EXCHANGE_CONTRACT", venue, code)
                for venue, code in await self._contract_targets(raw)
            ]
        if mode == "SECURITY":
            return await self._security_targets(raw)
        if ":" in raw:
            prefix, rest = raw.split(":", 1)
            if prefix in STOCK_PREFIXES and rest:
                return [("SECURITY", None, f"{prefix}:{rest}")]
            if prefix in CONTRACT_VENUES and rest:
                return [("EXCHANGE_CONTRACT", prefix, rest)]
            return []
        for venue in CONTRACT_VENUES:
            if await self._contract_quote(venue, raw) is not None:
                return [("EXCHANGE_CONTRACT", venue, raw)]
        for prefix in STOCK_PREFIXES:
            if await self._stock_quote(f"{prefix}:{raw}") is not None:
                return [("SECURITY", None, f"{prefix}:{raw}")]
        if not raw.endswith("USDT"):
            for venue in CONTRACT_VENUES:
                if await self._contract_quote(venue, f"{raw}USDT") is not None:
                    return [("EXCHANGE_CONTRACT", venue, f"{raw}USDT")]
        if raw.endswith("USDT"):
            return [("EXCHANGE_CONTRACT", venue, raw) for venue in CONTRACT_VENUES]
        if raw.isalpha():
            # 未在缓存中的美股代码：直接尝试历史日线，由数据源决定是否存在。
            return [("SECURITY", None, f"US:{raw}")]
        if raw.isdigit():
            prefix = "CN" if len(raw) == 6 else "HK"
            return [("SECURITY", None, f"{prefix}:{raw}")]
        return [("EXCHANGE_CONTRACT", venue, f"{raw}USDT") for venue in CONTRACT_VENUES]

    def _kline_payload(
        self,
        *,
        symbol: str,
        name: str,
        kind: str,
        venue: str | None,
        interval: str,
        source: str | None,
        data_as_of: str | None,
        chart_bars: list[dict],
        analysis_bars: list[dict],
        change_pct: float | None,
        quote: dict | None,
        title: str,
        caption: str,
        notes: list[str],
    ) -> dict:
        analysis = analyze_bars(analysis_bars)
        latest = analysis_bars[-1]
        label = INTERVAL_LABELS.get(interval, interval)
        chart = {
            "key": f"BOT:{symbol}:{interval}",
            "symbol": symbol.split(":")[-1],
            "title": title,
            "interval": label,
            "change_pct": change_pct,
            "bars": chart_bars,
            "caption": caption,
        }
        return {
            "symbol": symbol,
            "name": name,
            "kind": kind,
            "venue": venue,
            "interval": interval,
            "interval_label": label,
            "source": source,
            "data_as_of": data_as_of,
            "bar_count": len(chart_bars),
            "latest_bar": {
                "date": latest["date"],
                "open": latest["open"],
                "high": latest["high"],
                "low": latest["low"],
                "close": latest["close"],
                "volume": latest["volume"],
                "change_pct": round(change_pct, 2) if change_pct is not None else None,
            },
            "analysis": analysis,
            "quote": quote,
            "chart_attached": True,
            "chart_note": "K 线图会自动附在本条回答卡片下方，正文无需重复贴图",
            "notes": notes,
            "disclaimer": "技术指标与形态分析仅为历史数据统计，仅供观察，不构成投资建议。",
            "_chart": chart,
        }

    async def _security_kline(self, symbol: str, limit: int, quote: dict | None) -> dict:
        if self.history_service is None:
            return {"error": "KLINE_UNAVAILABLE", "message": "历史 K 线服务未启用"}
        try:
            response = await self.history_service.get_history(symbol, limit, "raw")
        except Exception as exc:  # noqa: BLE001 - 历史源故障按不可用返回，不拖垮问答
            message = getattr(exc, "message", None) or "历史日线数据暂不可用"
            return {"error": "KLINE_UNAVAILABLE", "message": str(message)}
        chart_bars: list[dict] = []
        analysis_bars: list[dict] = []
        for bar in getattr(response, "bars", []) or []:
            opening = _to_float(getattr(bar, "open", None))
            high = _to_float(getattr(bar, "high", None))
            low = _to_float(getattr(bar, "low", None))
            close = _to_float(getattr(bar, "close", None))
            if None in (opening, high, low, close) or close <= 0:
                continue
            volume = _to_float(getattr(bar, "volume", None)) or 0.0
            day = getattr(bar, "date", None)
            label = day.strftime("%m-%d") if day is not None else ""
            chart_bars.append(
                {"t": label, "o": opening, "h": high, "l": low, "c": close, "v": volume}
            )
            analysis_bars.append(
                {
                    "date": day.isoformat() if day is not None else label,
                    "open": opening,
                    "high": high,
                    "low": low,
                    "close": close,
                    "volume": volume,
                }
            )
        if not chart_bars:
            return {"error": "KLINE_UNAVAILABLE", "message": f"未获取到 {symbol} 的历史日线"}
        name = str((quote or {}).get("name") or symbol)
        code = symbol.split(":")[-1]
        source = getattr(response, "source", None)
        data_as_of_raw = getattr(response, "data_as_of", None)
        data_as_of = data_as_of_raw.isoformat() if data_as_of_raw is not None else None
        change_pct = None
        if len(chart_bars) >= 2 and chart_bars[-2]["c"]:
            change_pct = (chart_bars[-1]["c"] - chart_bars[-2]["c"]) / chart_bars[-2]["c"] * 100
        title = f"{name} {code}" if name != symbol else symbol
        caption = (
            f"{name}（{symbol}）· 日K（不复权）· 来源 {source or '—'} · "
            f"数据截至 {data_as_of or '—'}"
        )
        return self._kline_payload(
            symbol=symbol,
            name=name,
            kind="SECURITY",
            venue=None,
            interval="1d",
            source=source,
            data_as_of=data_as_of,
            chart_bars=chart_bars,
            analysis_bars=analysis_bars,
            change_pct=change_pct,
            quote=quote,
            title=title,
            caption=caption,
            notes=[
                "日线为历史日线（不含交易所当地当日），复权口径 raw（不复权）",
                f"数据来源：{source}",
            ],
        )

    async def _contract_kline(
        self,
        venue: str,
        symbol: str,
        interval: str,
        limit: int,
        quote: dict | None,
    ) -> dict:
        if self.candle_service is None:
            return {"error": "KLINE_UNAVAILABLE", "message": "合约 K 线服务未启用"}
        code = interval if interval in CONTRACT_INTERVALS else "1h"
        try:
            response = await self.candle_service.get_candles(
                f"CX:{venue}:PERP:{symbol}", code, limit, refresh=False
            )
        except ValueError:
            return {"error": "KLINE_UNAVAILABLE", "message": "不支持的合约 K 线周期或标的"}
        except Exception:  # noqa: BLE001 - K 线源故障按不可用返回
            return {"error": "KLINE_UNAVAILABLE", "message": "合约 K 线数据暂不可用"}
        chart_bars: list[dict] = []
        analysis_bars: list[dict] = []
        for bar in list(getattr(response, "bars", []) or []):
            opening = _to_float(getattr(bar, "open", None))
            high = _to_float(getattr(bar, "high", None))
            low = _to_float(getattr(bar, "low", None))
            close = _to_float(getattr(bar, "close", None))
            if None in (opening, high, low, close) or close <= 0:
                continue
            volume = _to_float(getattr(bar, "volume", None)) or 0.0
            open_time = getattr(bar, "open_time_utc", None)
            if open_time is not None:
                local = open_time.astimezone(BEIJING)
                label = local.strftime("%m-%d %H:%M") if code == "1h" else local.strftime("%m-%d")
                date_text = local.isoformat()
            else:
                label = ""
                date_text = ""
            chart_bars.append(
                {"t": label, "o": opening, "h": high, "l": low, "c": close, "v": volume}
            )
            analysis_bars.append(
                {
                    "date": date_text,
                    "open": opening,
                    "high": high,
                    "low": low,
                    "close": close,
                    "volume": volume,
                }
            )
        if not chart_bars:
            error = getattr(response, "error", None)
            message = getattr(error, "message", None) or f"未获取到 {venue} {symbol} 的 K 线数据"
            return {"error": "KLINE_UNAVAILABLE", "message": str(message)}
        source = getattr(response, "source", None)
        quality = getattr(response, "quality_status", None)
        received = getattr(response, "received_at", None)
        data_as_of = None
        if received is not None:
            try:
                moment = received if received.tzinfo else received.replace(tzinfo=UTC)
                data_as_of = moment.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M GMT+8")
            except (AttributeError, ValueError):
                data_as_of = str(received)
        change_pct = None
        if len(chart_bars) >= 2 and chart_bars[-2]["c"]:
            change_pct = (chart_bars[-1]["c"] - chart_bars[-2]["c"]) / chart_bars[-2]["c"] * 100
        label = INTERVAL_LABELS.get(code, code)
        caption = (
            f"{symbol}（{venue} 永续）· {label} · 来源 {source or '—'} · "
            f"数据截至 {data_as_of or '—'}"
        )
        return self._kline_payload(
            symbol=f"{venue}:{symbol}",
            name=symbol,
            kind="EXCHANGE_CONTRACT",
            venue=venue,
            interval=code,
            source=source,
            data_as_of=data_as_of,
            chart_bars=chart_bars,
            analysis_bars=analysis_bars,
            change_pct=change_pct,
            quote=quote,
            title=f"{symbol} · {venue}",
            caption=caption,
            notes=[
                "K 线为公开接口观察快照，最后一根可能仍在形成，不推断是否已收盘",
                f"数据来源：{source}，质量状态：{quality or 'UNKNOWN'}",
            ],
        )

    async def get_kline_analysis(
        self,
        symbol: str,
        *,
        interval: str = "",
        limit: Any = KLINE_DEFAULT_BARS,
        market_type: str = "AUTO",
    ) -> dict:
        """获取 K 线、技术指标与形态分析；`_chart` 供执行器取出渲染图片，不进入模型上下文。"""
        raw = "".join((symbol or "").split()).upper()
        if not raw:
            return {"error": "EMPTY_SYMBOL", "message": "请提供标的代码"}
        count = self._kline_limit(limit)
        mode = (market_type or "AUTO").strip().upper()
        targets = await self._kline_targets(raw, mode)
        if not targets:
            return {
                "error": "KLINE_NOT_FOUND",
                "message": (
                    f"未找到 {raw} 对应的标的，可尝试 US:AAPL、HK:00700、CN:600519、"
                    "AAPLUSDT、BTCUSDT，或先用 search_symbols 搜索代码"
                ),
            }
        last_error: dict | None = None
        for kind, venue, target_symbol in targets:
            if kind == "SECURITY":
                quote = await self._stock_quote(target_symbol)
                result = await self._security_kline(target_symbol, count, quote)
            else:
                actual_venue = venue or CONTRACT_VENUES[0]
                quote = await self._contract_quote(actual_venue, target_symbol)
                result = await self._contract_kline(
                    actual_venue, target_symbol, interval, count, quote
                )
            if "error" not in result:
                return result
            last_error = result
        if mode == "CONTRACT" and last_error is not None:
            last_error = {
                **last_error,
                "message": (
                    f"{last_error.get('message') or '合约 K 线不可用'}；"
                    f"若不确定合约代码，请先调用 search_symbols 搜索（{raw} 对应代码形如 "
                    f"{raw.replace('US:', '').replace('HK:', '').replace('CN:', '')}USDT）"
                ),
            }
        return last_error or {"error": "KLINE_UNAVAILABLE", "message": "K 线数据暂不可用"}

    async def get_quote(self, symbol: str, *, market_type: str = "AUTO") -> dict:
        raw = "".join((symbol or "").split()).upper()
        if not raw:
            return {"error": "EMPTY_SYMBOL", "message": "请提供标的代码"}
        mode = (market_type or "AUTO").strip().upper()
        if mode == "CONTRACT":
            for venue, code in await self._contract_targets(raw):
                quote = await self._contract_quote(venue, code)
                if quote:
                    return quote
            return {
                "error": "QUOTE_NOT_FOUND",
                "message": (
                    f"未找到 {raw} 对应的 USDT 永续合约；可先调用 search_symbols 搜索合约代码"
                    "（股票类合约如 AAPLUSDT、MUUSDT）"
                ),
            }
        if mode == "SECURITY":
            targets = await self._security_targets(raw)
            for _, _, target_symbol in targets:
                quote = await self._stock_quote(target_symbol)
                if quote:
                    return quote
            return {
                "error": "QUOTE_NOT_FOUND",
                "message": f"未找到 {raw} 的证券行情，可尝试 US:AAPL、HK:00700、CN:600519",
            }
        if ":" in raw:
            prefix, rest = raw.split(":", 1)
            if prefix in STOCK_PREFIXES and rest:
                quote = await self._stock_quote(f"{prefix}:{rest}")
                if quote:
                    return quote
            elif prefix in CONTRACT_VENUES and rest:
                quote = await self._contract_quote(prefix, rest)
                if quote:
                    return quote
            return {
                "error": "QUOTE_NOT_FOUND",
                "message": f"未找到 {raw} 的缓存行情",
            }
        # 精确匹配合约代码（如 BTCUSDT），再匹配证券，最后补 USDT 后缀再找合约。
        for venue in CONTRACT_VENUES:
            quote = await self._contract_quote(venue, raw)
            if quote:
                return quote
        for prefix in STOCK_PREFIXES:
            quote = await self._stock_quote(f"{prefix}:{raw}")
            if quote:
                return quote
        if not raw.endswith("USDT"):
            for venue in CONTRACT_VENUES:
                quote = await self._contract_quote(venue, f"{raw}USDT")
                if quote:
                    return quote
        return {
            "error": "QUOTE_NOT_FOUND",
            "message": (
                f"未找到 {raw} 的缓存行情，可尝试 US:AAPL、HK:00700、CN:600519、"
                "BTCUSDT 或 BITGET:BTCUSDT"
            ),
        }

    @staticmethod
    def _contract_base(symbol: str) -> str:
        upper = symbol.upper()
        for suffix in ("USDT", "USDC", "BUSD", "USD"):
            if upper.endswith(suffix) and len(upper) > len(suffix):
                return upper[: -len(suffix)]
        return upper

    async def search_symbols(self, keyword: str, *, limit: int = 12) -> dict:
        """按中文名或代码关键词搜索标的池成员、合约快照与缓存证券，返回可用的代码与场所。"""
        text = "".join((keyword or "").split())
        if not text:
            return {"error": "EMPTY_KEYWORD", "message": "请提供标的名称或代码关键词"}
        upper = text.upper()
        try:
            count = max(1, min(int(limit), 30))
        except (TypeError, ValueError):
            count = 12
        if self.session_factory is not None:
            async with self.session_factory() as session:
                names = await load_symbol_names(session)
        else:
            names = await load_symbol_names(None)
        items: list[dict] = []
        seen: set[tuple] = set()

        def add(item: dict) -> None:
            key = (item.get("kind"), item.get("venue"), item.get("symbol"))
            if key not in seen and len(items) < count:
                seen.add(key)
                items.append(item)

        # 1) 标的池成员（带中文展示名，最贴近用户语境）
        if self.session_factory is not None:
            try:
                for pool in await self.list_pools():
                    for member in pool.get("members") or []:
                        name = str(member.get("name") or "")
                        symbol = str(member.get("symbol") or "")
                        if text in name or (upper.isascii() and upper in symbol.upper()):
                            entry = {
                                "kind": member.get("kind"),
                                "venue": member.get("venue"),
                                "symbol": symbol,
                                "name": name or names.get(self._contract_base(symbol), symbol),
                                "in_pool": pool.get("name"),
                            }
                            quote = member.get("quote") or {}
                            if quote.get("price") is not None:
                                entry["price"] = quote.get("price")
                            add(entry)
            except Exception:  # noqa: BLE001 - 标的池查询失败不影响全局搜索
                pass
        # 2) 中文名/基础代码匹配到的合约与证券
        matched_bases = {
            base.upper()
            for base, name in names.items()
            if text in str(name) or (upper.isascii() and upper in base.upper())
        }
        for venue in CONTRACT_VENUES:
            contracts, _meta = await self._trends_snapshot(venue)
            ranked: list[tuple[int, str]] = []
            for symbol in contracts:
                sym = symbol.upper()
                base = self._contract_base(sym)
                if upper.isascii() and upper in sym:
                    if base == upper or base in matched_bases:
                        priority = 0
                    elif base.startswith(upper):
                        priority = 1
                    else:
                        priority = 2
                elif base in matched_bases:
                    priority = 0
                else:
                    continue
                ranked.append((priority, sym))
            for _priority, sym in sorted(ranked)[:count]:
                item = contracts.get(sym) or {}
                add(
                    {
                        "kind": "EXCHANGE_CONTRACT",
                        "venue": venue,
                        "symbol": sym,
                        "name": names.get(self._contract_base(sym)) or sym,
                        "price": _text(item.get("last_price")),
                        "change_24h_pct": _text(item.get("change_24h_pct")),
                    }
                )
        if self.redis is not None:
            try:
                keys = sorted([key async for key in self.redis.scan_iter(match="market:quote:*")])
            except Exception:  # noqa: BLE001
                keys = []
            for key in keys:
                symbol = str(key).split("market:quote:", 1)[-1]
                data = await self._read_json(str(key)) or {}
                name = str(data.get("name") or "")
                base = symbol.split(":")[-1].upper()
                if not (
                    text in name
                    or (upper.isascii() and upper in symbol.upper())
                    or base in matched_bases
                ):
                    continue
                add(
                    {
                        "kind": "SECURITY",
                        "symbol": symbol,
                        "name": name or names.get(base) or symbol,
                        "price": _text(data.get("price")),
                        "change_percent": _text(data.get("change_percent")),
                    }
                )
        if not items:
            return {
                "error": "SYMBOL_NOT_FOUND",
                "message": (
                    f"未找到与「{text}」匹配的标的，可尝试代码（如 AAPL、AAPLUSDT、BTCUSDT）"
                ),
            }
        return {"items": items[:count]}

    async def _member_quote(self, member) -> dict | None:
        if member.kind == "EXCHANGE_CONTRACT" and member.venue:
            return await self._contract_quote(member.venue, member.symbol)
        if member.kind == "SECURITY":
            return await self._stock_quote(member.symbol)
        if member.kind == "CRYPTO_SPOT" and member.venue:
            return await self._spot_quote(member.venue, member.symbol)
        return None

    async def list_pools(self) -> list[dict]:
        async with self.session_factory() as session:
            pools = await pool_service.list_pools(session)
            names = await load_symbol_names(session)
            result: list[dict] = []
            for pool in pools.items:
                members = await pool_service.list_members(session, pool.id)
                rules = await pool_service.list_rules(session, pool.id)
                pool_members: list[dict] = []
                for member in members.items:
                    entry: dict[str, Any] = {
                        "kind": member.kind,
                        "venue": member.venue,
                        "symbol": member.symbol,
                    }
                    if member.kind == "SECURITY":
                        entry["name"] = names.get(member.symbol) or member.display_name
                    else:
                        entry["name"] = member.display_name
                    quote = await self._member_quote(member)
                    if quote:
                        entry["quote"] = quote
                    pool_members.append(entry)
                result.append(
                    {
                        "name": pool.name,
                        "description": pool.description or "",
                        "rules": [
                            {
                                "name": rule.name,
                                "enabled": rule.enabled,
                                "match_mode": rule.match_mode,
                            }
                            for rule in rules.items
                        ],
                        "members": pool_members,
                    }
                )
        return result

    async def get_pool_events(self, pool_name: str = "", limit: int = 5) -> dict:
        try:
            count = max(1, min(int(limit or 5), 10))
        except (TypeError, ValueError):
            count = 5
        keyword = (pool_name or "").strip().lower()
        async with self.session_factory() as session:
            pools = await pool_service.list_pools(session)
            matched = [pool for pool in pools.items if not keyword or keyword in pool.name.lower()]
            if keyword and not matched:
                return {
                    "error": "POOL_NOT_FOUND",
                    "message": f"未找到名称包含「{pool_name}」的标的池",
                }
            events = []
            for pool in matched[:5]:
                response = await list_events(session, pool_id=pool.id, page=1, page_size=count)
                events.extend(response.items)
        events.sort(key=lambda item: item.created_at, reverse=True)
        return {
            "items": [
                {
                    "title": event.title,
                    "pool_name": event.pool_name,
                    "rule_name": event.rule_name,
                    "symbols_summary": event.symbols_summary,
                    "body": (event.body or "")[:600],
                    "created_at": event.created_at.isoformat(),
                }
                for event in events[:count]
            ]
        }

    async def list_positions(self) -> dict:
        async with self.session_factory() as session:
            rows = await list_all_positions(session, limit=50)
        return {"items": _plain(rows)}


class BotToolExecutor:
    def __init__(self, provider: BotDataProvider, *, max_charts: int = 4):
        self.provider = provider
        self.charts: list[dict] = []
        self._max_charts = max(1, int(max_charts))

    def fork(self) -> BotToolExecutor:
        """每次问答使用独立执行器，避免并发请求之间混用 K 线图。"""
        return BotToolExecutor(self.provider, max_charts=self._max_charts)

    def drain_charts(self) -> list[dict]:
        charts = list(self.charts)
        self.charts.clear()
        return charts

    async def execute(self, name: str, arguments: dict) -> dict:
        args = arguments if isinstance(arguments, dict) else {}
        market_type = str(args.get("market_type") or "AUTO")
        if name == "get_quote":
            return await self.provider.get_quote(
                str(args.get("symbol") or ""), market_type=market_type
            )
        if name == "search_symbols":
            return await self.provider.search_symbols(
                str(args.get("keyword") or ""), limit=args.get("limit", 12)
            )
        if name == "get_kline_analysis":
            result = await self.provider.get_kline_analysis(
                str(args.get("symbol") or ""),
                interval=str(args.get("interval") or ""),
                limit=args.get("limit", KLINE_DEFAULT_BARS),
                market_type=market_type,
            )
            chart = result.pop("_chart", None) if isinstance(result, dict) else None
            if isinstance(chart, dict):
                key = str(chart.get("key") or "")
                known = {str(item.get("key") or "") for item in self.charts}
                if key and key not in known and len(self.charts) < self._max_charts:
                    self.charts.append(chart)
            return result
        if name == "list_symbol_pools":
            return {"pools": await self.provider.list_pools()}
        if name == "get_pool_events":
            return await self.provider.get_pool_events(
                pool_name=str(args.get("pool_name") or ""),
                limit=args.get("limit", 5),
            )
        if name == "list_positions":
            return await self.provider.list_positions()
        return {"error": "UNKNOWN_TOOL", "name": name}
