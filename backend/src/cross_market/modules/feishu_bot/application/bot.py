"""飞书交互机器人运行时：消息去重、白名单、命令路由、占位卡片 + 异步大模型回复与卡片回调。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

from cross_market.modules.feishu_bot.application import cards
from cross_market.modules.feishu_bot.application.tools import (
    MARKET_STATE_LABELS,
    TOOL_SPECS,
    BotToolExecutor,
)
from cross_market.modules.feishu_bot.infrastructure.feishu_api import FeishuApiError, FeishuBotApi
from cross_market.modules.feishu_bot.infrastructure.llm import LlmError, OllamaClient
from cross_market.shared.kline_image import render_candlestick_png

logger = logging.getLogger(__name__)
BEIJING = ZoneInfo("Asia/Shanghai")
ASK_TTL_SECONDS = 3600
HISTORY_TTL_SECONDS = 6 * 3600
QUESTION_MAX_CHARS = 2000
MAX_CONCURRENT_LLM = 2
HELP_KEYWORDS = frozenset({"help", "帮助", "?", "？"})

COMMAND_ALIASES = {
    "help": ("help", "帮助", "?", "？"),
    "quote": ("quote", "q", "行情"),
    "kline": ("kline", "k", "k线", "形态"),
    "pools": ("pools", "pool", "标的池"),
    "positions": ("positions", "pos", "持仓"),
    "events": ("events", "event", "触发", "历史"),
}

# 需要实时数据的提问：必须在本轮调用工具，避免模型复用历史对话里的旧数字与旧时段。
DATA_INTENT_RE = re.compile(
    r"行情|走势|价格|股价|报价|涨|跌|持仓|标的池|触发|监控|盈亏|成本|现价|合约|"
    r"资金费率|K线|开盘|收盘|盘前|盘后|交易时段|市场状态|大盘|指数|苹果|美光|"
    r"形态|技术面|趋势|均线|MACD|RSI|KDJ|布林|支撑|压力|"
    r"\b[A-Z]{1,12}(?:USDT)?\b"
)
# 需要 K 线与形态分析的提问：必须调用 get_kline_analysis，回答才会附带 K 线图与形态分析。
KLINE_INTENT_RE = re.compile(
    r"走势|形态|技术面|技术分析|K线|k线|趋势|均线|MACD|RSI|KDJ|布林|支撑|压力|"
    r"分析|怎么走|怎么看|后续"
)
# 明确问合约/永续且没给出 USDT 合约代码：必须先 search_symbols 找到合约代码，避免用证券冒充。
CONTRACT_INTENT_RE = re.compile(r"合约|永续|perp|futures", re.IGNORECASE)
CONTRACT_CODE_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{2,12}USDT(?![A-Za-z0-9])")


def needs_live_data(question: str) -> bool:
    return bool(DATA_INTENT_RE.search(question or ""))


def needs_kline(question: str) -> bool:
    return bool(KLINE_INTENT_RE.search(question or ""))


def needs_contract_search(question: str) -> bool:
    text = question or ""
    return bool(CONTRACT_INTENT_RE.search(text)) and not bool(CONTRACT_CODE_RE.search(text))


def _num(value: object) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def fmt_price(value: object) -> str:
    number = _num(value)
    if number is None:
        return "—"
    if abs(number) >= 1000:
        return f"{number:,.2f}"
    if abs(number) >= 1:
        return f"{number:.4f}".rstrip("0").rstrip(".")
    return f"{number:.6f}".rstrip("0").rstrip(".")


def fmt_pct(value: object) -> str:
    number = _num(value)
    if number is None:
        return "—"
    arrow = "▲" if number > 0 else "▼" if number < 0 else ""
    return f"{arrow} {number:+.2f}%".strip()


def _quote_lines(quote: dict) -> list[str]:
    price = fmt_price(quote.get("price"))
    if quote.get("kind") == "EXCHANGE_CONTRACT":
        changes = " · ".join(
            [
                f"5m {fmt_pct(quote.get('change_5m_pct'))}",
                f"1h {fmt_pct(quote.get('change_1h_pct'))}",
                f"24h {fmt_pct(quote.get('change_24h_pct'))}",
                f"7d {fmt_pct(quote.get('change_7d_pct'))}",
            ]
        )
        status = quote.get("quality_status") or "—"
        return [
            f"- 现价：**{price}**",
            f"- {changes}",
            f"- 资金费率：{fmt_pct(quote.get('funding_rate'))} · 数据状态：{status}",
        ]
    if quote.get("kind") == "SECURITY":
        currency = quote.get("currency") or "—"
        source = quote.get("source") or "—"
        time_status = quote.get("source_time_status") or "—"
        state_raw = str(quote.get("market_state") or quote.get("market_status") or "—")
        state = MARKET_STATE_LABELS.get(state_raw, state_raw)
        change = fmt_pct(quote.get("change_percent"))
        return [
            f"- 现价：**{price}**（{currency}）",
            f"- 涨跌幅：{change} · 来源：{source} · 时效：{time_status}",
            f"- 市场状态：{state}",
        ]
    if quote.get("kind") == "CRYPTO_SPOT":
        return [f"- 现价：**{price}** · 24h {fmt_pct(quote.get('change_24h_pct'))}"]
    return []


def _member_label(member: dict) -> str:
    name = member.get("name")
    symbol = member.get("symbol") or "—"
    if name and name != symbol:
        return f"{name}（{symbol}）"
    return symbol


def quote_markdown(quote: dict) -> tuple[str, str]:
    """返回 (标题, 正文 markdown)。"""
    if quote.get("error"):
        return "TickRadar 行情", f"未找到对应行情：{quote.get('message') or quote['error']}"
    if quote.get("kind") == "EXCHANGE_CONTRACT":
        title = f"{quote.get('symbol')} · {quote.get('venue')} 永续"
        body = "\n".join(
            [
                f"**{quote.get('symbol')}**（{quote.get('venue')} USDT 永续合约）",
                *_quote_lines(quote),
                f"数据时间：{quote.get('source_time') or quote.get('received_at') or '—'}",
            ]
        )
        return title, body
    if quote.get("kind") == "SECURITY":
        title = f"{quote.get('name') or quote.get('symbol')}"
        body = "\n".join(
            [
                f"**{quote.get('name') or quote.get('symbol')}**（{quote.get('symbol')}）",
                *_quote_lines(quote),
                f"数据时间：{quote.get('received_at') or '—'}",
            ]
        )
        return title, body
    return "TickRadar 行情", "\n".join(_quote_lines(quote)) or "暂无行情"


def pools_markdown(pools: list[dict]) -> str:
    if not pools:
        return "尚未创建标的池。"
    blocks: list[str] = []
    for pool in pools:
        lines = [f"### {pool.get('name')}"]
        if pool.get("description"):
            lines.append(f"<font color='grey'>{pool['description']}</font>")
        rules = pool.get("rules") or []
        if rules:
            lines.append(
                "规则："
                + "、".join(
                    f"{rule.get('name')}{'（启用）' if rule.get('enabled') else '（停用）'}"
                    for rule in rules
                )
            )
        members = pool.get("members") or []
        if not members:
            lines.append("池内暂无成员。")
        for member in members:
            quote = member.get("quote")
            label = _member_label(member)
            if not quote:
                lines.append(f"- {label}：暂无缓存行情")
                continue
            if quote.get("kind") == "EXCHANGE_CONTRACT":
                changes = " · ".join(
                    [
                        f"5m {fmt_pct(quote.get('change_5m_pct'))}",
                        f"1h {fmt_pct(quote.get('change_1h_pct'))}",
                        f"24h {fmt_pct(quote.get('change_24h_pct'))}",
                    ]
                )
                lines.append(
                    f"- {label}（{quote.get('venue')} 合约）："
                    f"{fmt_price(quote.get('price'))} · {changes}"
                )
            else:
                lines.append(
                    f"- {label}：{fmt_price(quote.get('price'))} · "
                    f"涨跌 {fmt_pct(quote.get('change_percent') or quote.get('change_24h_pct'))}"
                )
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)[:3500]


def positions_markdown(items: list[dict]) -> str:
    if not items:
        return "当前没有非零持仓。"
    lines = []
    for item in items:
        name = item.get("name") or item.get("symbol")
        label = f"{name}（{item.get('symbol')}）" if name != item.get("symbol") else name
        lines.append(
            f"- {label}：数量 {item.get('quantity')} {item.get('currency') or ''} · "
            f"均价 {item.get('average_cost')} · 总成本 {item.get('total_cost')}"
        )
    return "\n".join(lines)[:3500]


def events_markdown(data: dict) -> str:
    if data.get("error"):
        return str(data.get("message") or data["error"])
    items = data.get("items") or []
    if not items:
        return "暂无标的池触发历史。"
    lines = []
    for item in items:
        created = str(item.get("created_at") or "")
        try:
            moment = datetime.fromisoformat(created.replace("Z", "+00:00")).astimezone(BEIJING)
            when = moment.strftime("%m-%d %H:%M")
        except ValueError:
            when = created[:16]
        lines.append(
            f"- **{when}** · {item.get('pool_name')} / {item.get('rule_name')}："
            f"{item.get('symbols_summary')}"
        )
    return "\n".join(lines)[:3500]


class FeishuBotRuntime:
    def __init__(
        self,
        *,
        channel: dict,
        settings,
        redis,
        api: FeishuBotApi,
        llm: OllamaClient,
        provider,
        tool_executor: BotToolExecutor,
    ):
        self.channel = channel
        self.settings = settings
        self.redis = redis
        self.api = api
        self.llm = llm
        self.provider = provider
        self.tools = tool_executor
        raw_allowed = str(getattr(settings, "feishu_bot_allowed_open_ids", "") or "")
        self._allowed = {item.strip() for item in raw_allowed.split(",") if item.strip()}
        self._tasks: set[asyncio.Task] = set()
        self._semaphore = asyncio.Semaphore(MAX_CONCURRENT_LLM)
        self._context_turns = int(getattr(settings, "llm_context_turns", 4) or 0)

    # ---------- 消息入口 ----------

    async def handle_message(self, payload: dict) -> None:
        try:
            await self._handle_message(payload)
        except Exception:  # noqa: BLE001 - 单条消息失败不影响长连接
            logger.exception("", extra={"event": "feishu_bot_message_failed"})

    async def _handle_message(self, payload: dict) -> None:
        if payload.get("sender_type") != "user":
            return
        open_id = str(payload.get("open_id") or "")
        message_id = str(payload.get("message_id") or "")
        if not open_id or not message_id:
            return
        if not self._is_allowed(open_id):
            logger.info("", extra={"event": "feishu_bot_denied", "open_id": open_id})
            return
        if not await self._claim_message(message_id):
            return
        if str(payload.get("chat_type") or "") != "p2p" and not payload.get("mentions"):
            # 群聊只响应 @ 机器人的消息
            return
        if str(payload.get("message_type") or "") != "text":
            await self._safe_reply_text(
                message_id, "目前只支持文本消息，请直接输入问题或发送 /help。"
            )
            return
        text = self._extract_text(payload)
        if not text:
            return
        if self._is_command(text):
            await self._handle_command(message_id, text)
        else:
            await self._start_ask(
                message_id=message_id,
                question=text[:QUESTION_MAX_CHARS],
                chat_id=str(payload.get("chat_id") or ""),
                open_id=open_id,
            )

    async def _claim_message(self, message_id: str) -> bool:
        key = f"feishu_bot:msg:{message_id}"
        try:
            claimed = await self.redis.set(
                key, "1", nx=True, ex=int(self.settings.feishu_bot_dedupe_ttl_seconds)
            )
        except Exception:  # noqa: BLE001 - 去重存储故障时放行，避免丢消息
            logger.warning("", extra={"event": "feishu_bot_dedupe_failed"})
            return True
        return bool(claimed)

    def _is_allowed(self, open_id: str) -> bool:
        return not self._allowed or open_id in self._allowed

    @staticmethod
    def _extract_text(payload: dict) -> str:
        content = payload.get("content") or ""
        try:
            data = json.loads(content)
        except (TypeError, ValueError):
            return ""
        text = str(data.get("text") or "") if isinstance(data, dict) else ""
        for mention in payload.get("mentions") or []:
            key = mention.get("key") if isinstance(mention, dict) else ""
            if key:
                text = text.replace(str(key), " ")
        return " ".join(text.split())

    @staticmethod
    def _is_command(text: str) -> bool:
        stripped = text.strip()
        if stripped.startswith("/"):
            return True
        return stripped.lower() in HELP_KEYWORDS

    # ---------- 命令 ----------

    async def _handle_command(self, message_id: str, text: str) -> None:
        stripped = text.strip()
        body = stripped[1:] if stripped.startswith("/") else stripped
        parts = body.split(maxsplit=1)
        cmd = parts[0].lower() if parts else "help"
        arg = parts[1].strip() if len(parts) > 1 else ""
        try:
            if cmd in COMMAND_ALIASES["help"]:
                card = cards.help_card()
            elif cmd in COMMAND_ALIASES["quote"]:
                title, body_md = quote_markdown(await self.provider.get_quote(arg))
                card = cards.plain_card(title, body_md, footer=cards.DISCLAIMER)
            elif cmd in COMMAND_ALIASES["kline"]:
                card = await self._kline_command_card(arg)
            elif cmd in COMMAND_ALIASES["pools"]:
                pools = await self.provider.list_pools()
                card = cards.plain_card(
                    "TickRadar 标的池", pools_markdown(pools), footer=cards.DISCLAIMER
                )
            elif cmd in COMMAND_ALIASES["positions"]:
                data = await self.provider.list_positions()
                card = cards.plain_card(
                    "TickRadar 持仓",
                    positions_markdown(data.get("items") or []),
                    footer=cards.DISCLAIMER,
                )
            elif cmd in COMMAND_ALIASES["events"]:
                data = await self.provider.get_pool_events(pool_name=arg, limit=5)
                card = cards.plain_card(
                    "TickRadar 触发历史", events_markdown(data), footer=cards.DISCLAIMER
                )
            else:
                card = cards.plain_card(
                    "TickRadar 助手",
                    f"未知命令：`{cmd}`\n\n{cards.HELP_MD}",
                    template="orange",
                    footer=cards.DISCLAIMER,
                )
            await self.api.reply_card(message_id, card)
        except FeishuApiError as exc:
            logger.warning("", extra={"event": "feishu_bot_command_reply_failed", "code": exc.code})
        except Exception:  # noqa: BLE001
            logger.exception("", extra={"event": "feishu_bot_command_failed"})
            await self._safe_reply_text(message_id, "命令执行失败，请稍后重试。")

    async def _safe_reply_text(self, message_id: str, text: str) -> None:
        try:
            await self.api.reply_text(message_id, text)
        except FeishuApiError as exc:
            logger.warning("", extra={"event": "feishu_bot_reply_failed", "code": exc.code})

    async def _kline_command_card(self, arg: str) -> dict:
        parts = arg.split()
        symbol = parts[0] if parts else ""
        interval = parts[1].lower() if len(parts) > 1 else ""
        result = await self.provider.get_kline_analysis(symbol, interval=interval)
        if result.get("error"):
            return cards.plain_card(
                "TickRadar K 线",
                f"未获取到 K 线：{result.get('message') or result['error']}",
                template="orange",
                footer=cards.DISCLAIMER,
            )
        chart = result.get("_chart")
        images, note = await self._build_chart_images([chart] if isinstance(chart, dict) else [])
        analysis = result.get("analysis") or {}
        header = (
            f"**{result.get('name') or result.get('symbol')}**（{result.get('symbol')}）· "
            f"{result.get('interval_label') or '—'} · 来源 {result.get('source') or '—'} · "
            f"数据截至 {result.get('data_as_of') or '—'}"
        )
        body = f"{header}\n\n{analysis.get('summary_text') or 'K 线样本不足，无法做形态分析。'}"
        return cards.plain_card(
            "TickRadar K 线与形态分析",
            body,
            footer=cards.DISCLAIMER,
            images=images,
            chart_note=note,
        )

    # ---------- 自然语言问答 ----------

    async def _start_ask(
        self, *, message_id: str, question: str, chat_id: str, open_id: str
    ) -> None:
        ask_id = uuid4().hex[:16]
        history = await self._load_history(chat_id)
        ask = {
            "question": question,
            "chat_id": chat_id,
            "open_id": open_id,
            "history": history,
        }
        try:
            await self.redis.set(
                self._ask_key(ask_id), json.dumps(ask, ensure_ascii=False), ex=ASK_TTL_SECONDS
            )
        except Exception:  # noqa: BLE001 - 仅影响「重新生成」按钮
            logger.warning("", extra={"event": "feishu_bot_ask_store_failed"})
        try:
            bot_message_id = await self.api.reply_card(message_id, cards.thinking_card(question))
        except FeishuApiError as exc:
            logger.warning("", extra={"event": "feishu_bot_reply_failed", "code": exc.code})
            return
        if not bot_message_id:
            logger.warning("", extra={"event": "feishu_bot_reply_empty_message_id"})
            return
        self._spawn(
            self._generate(
                ask_id=ask_id,
                bot_message_id=bot_message_id,
                question=question,
                history=history,
                chat_id=chat_id,
                record_history=True,
            )
        )

    async def _generate(
        self,
        *,
        ask_id: str,
        bot_message_id: str,
        question: str,
        history: list[dict],
        chat_id: str,
        record_history: bool,
    ) -> None:
        async with self._semaphore:
            card: dict
            # 每次问答使用独立执行器收集 K 线图，避免并发请求互相串图。
            executor = self.tools.fork() if hasattr(self.tools, "fork") else self.tools
            required: list[str] = []
            if needs_contract_search(question):
                required.append("search_symbols")
            if needs_kline(question):
                required.append("get_kline_analysis")
            required_tools = tuple(required)
            try:
                answer = await self.llm.answer(
                    question=question,
                    history=history,
                    tools=TOOL_SPECS,
                    tool_executor=executor,
                    require_tool=needs_live_data(question),
                    required_tools=required_tools,
                )
            except LlmError as exc:
                logger.warning("", extra={"event": "feishu_bot_llm_failed", "code": exc.code})
                card = cards.error_card(question, self._llm_error_text(exc.code), ask_id=ask_id)
            except Exception:  # noqa: BLE001
                logger.exception("", extra={"event": "feishu_bot_llm_failed"})
                card = cards.error_card(question, "内部错误，请稍后重试。", ask_id=ask_id)
            else:
                charts = executor.drain_charts() if hasattr(executor, "drain_charts") else []
                images, chart_note = await self._build_chart_images(charts)
                card = cards.answer_card(
                    question,
                    answer,
                    ask_id=ask_id,
                    model=self.llm.model,
                    images=images,
                    chart_note=chart_note,
                )
                if record_history and chat_id:
                    await self._append_history(chat_id, question, answer)
            try:
                await self.api.patch_card(bot_message_id, card)
            except FeishuApiError as exc:
                logger.warning("", extra={"event": "feishu_bot_patch_failed", "code": exc.code})

    async def _build_chart_images(self, charts: list[dict]) -> tuple[list[dict], str]:
        """把工具收集到的 K 线规格渲染成 PNG 并上传飞书；失败时降级为纯文字回答。"""
        if not charts:
            return [], ""
        images: list[dict] = []
        for chart in charts[:4]:
            try:
                raw_pct = chart.get("change_pct")
                change_pct = (
                    float(raw_pct)
                    if isinstance(raw_pct, (int, float)) and not isinstance(raw_pct, bool)
                    else None
                )
                png = await asyncio.to_thread(
                    render_candlestick_png,
                    str(chart.get("symbol") or ""),
                    str(chart.get("interval") or ""),
                    list(chart.get("bars") or []),
                    title=str(chart.get("title") or "") or None,
                    change_pct=change_pct,
                )
            except Exception:  # noqa: BLE001 - 单张 K 线失败不影响文字回答
                logger.warning("", extra={"event": "feishu_bot_kline_render_failed"})
                continue
            try:
                img_key = await self.api.upload_image(png)
            except FeishuApiError as exc:
                logger.warning(
                    "",
                    extra={"event": "feishu_bot_kline_upload_failed", "code": exc.code},
                )
                continue
            except Exception:  # noqa: BLE001
                logger.warning("", extra={"event": "feishu_bot_kline_upload_failed"})
                continue
            if img_key:
                images.append({"img_key": img_key, "caption": str(chart.get("caption") or "")})
        note = "" if images else "K 线图生成或上传失败，以上为文字版形态分析。"
        return images, note

    @staticmethod
    def _llm_error_text(code: str) -> str:
        if code == "LLM_TIMEOUT":
            return "本地模型响应超时，请稍后重试。"
        if code == "LLM_UNREACHABLE":
            return "无法连接本地大模型服务（Ollama），请确认模型服务已启动。"
        if code == "LLM_EMPTY_CONTENT":
            return "模型没有返回有效内容，请换个说法重试。"
        if code == "LLM_TOOL_ROUNDS_EXCEEDED":
            return "问题需要查询的步骤过多，请描述得更具体一些。"
        return f"本地模型调用失败（{code}）。"

    # ---------- 卡片回调 ----------

    async def handle_card_action(self, payload: dict) -> None:
        try:
            await self._handle_card_action(payload)
        except Exception:  # noqa: BLE001
            logger.exception("", extra={"event": "feishu_bot_card_action_failed"})

    async def _handle_card_action(self, payload: dict) -> None:
        open_id = str(payload.get("open_id") or "")
        if not self._is_allowed(open_id):
            logger.info("", extra={"event": "feishu_bot_denied", "open_id": open_id})
            return
        value = payload.get("value")
        value = value if isinstance(value, dict) else {}
        message_id = str(payload.get("message_id") or "")
        if not message_id:
            return
        if value.get("a") == "regen":
            ask_id = str(value.get("id") or "")
            raw = await self._get_ask(ask_id)
            if not raw:
                await self._safe_patch(
                    message_id, cards.error_card("", "会话已过期，请重新发送问题。")
                )
                return
            question = str(raw.get("question") or "")
            if not question:
                await self._safe_patch(
                    message_id, cards.error_card("", "会话已过期，请重新发送问题。")
                )
                return
            await self._safe_patch(message_id, cards.thinking_card(question))
            self._spawn(
                self._generate(
                    ask_id=ask_id,
                    bot_message_id=message_id,
                    question=question,
                    history=list(raw.get("history") or []),
                    chat_id=str(raw.get("chat_id") or ""),
                    record_history=False,
                )
            )

    async def _safe_patch(self, message_id: str, card: dict) -> None:
        try:
            await self.api.patch_card(message_id, card)
        except FeishuApiError as exc:
            logger.warning("", extra={"event": "feishu_bot_patch_failed", "code": exc.code})

    async def _get_ask(self, ask_id: str) -> dict | None:
        if not ask_id:
            return None
        try:
            raw = await self.redis.get(self._ask_key(ask_id))
        except Exception:  # noqa: BLE001
            return None
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _ask_key(ask_id: str) -> str:
        return f"feishu_bot:ask:{ask_id}"

    # ---------- 会话历史 ----------

    @staticmethod
    def _history_key(chat_id: str) -> str:
        return f"feishu_bot:history:{chat_id}"

    async def _load_history(self, chat_id: str) -> list[dict]:
        if not chat_id or self._context_turns <= 0:
            return []
        try:
            raw_items = await self.redis.lrange(
                self._history_key(chat_id), -2 * self._context_turns, -1
            )
        except Exception:  # noqa: BLE001
            return []
        result: list[dict] = []
        for raw in raw_items or []:
            try:
                item = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if (
                isinstance(item, dict)
                and item.get("role") in ("user", "assistant")
                and isinstance(item.get("content"), str)
            ):
                result.append({"role": item["role"], "content": item["content"]})
        return result

    async def _append_history(self, chat_id: str, question: str, answer: str) -> None:
        if not chat_id or self._context_turns <= 0:
            return
        key = self._history_key(chat_id)
        try:
            await self.redis.rpush(
                key,
                json.dumps({"role": "user", "content": question[:1000]}, ensure_ascii=False),
                json.dumps(
                    {"role": "assistant", "content": cards.clean_answer(answer)[:2000]},
                    ensure_ascii=False,
                ),
            )
            await self.redis.ltrim(key, -2 * self._context_turns, -1)
            await self.redis.expire(key, HISTORY_TTL_SECONDS)
        except Exception:  # noqa: BLE001
            logger.warning("", extra={"event": "feishu_bot_history_failed"})

    # ---------- 后台任务 ----------

    def _spawn(self, coroutine) -> None:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def close(self) -> None:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
