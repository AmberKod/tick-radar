"""本地大模型（Ollama /api/chat）客户端：关闭 thinking、支持只读工具调用。"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

logger = logging.getLogger(__name__)
BEIJING = ZoneInfo("Asia/Shanghai")


class LlmError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code[:160]


def build_system_prompt(now: datetime | None = None) -> str:
    current = (now or datetime.now(BEIJING)).astimezone(BEIJING)
    return (
        "你是 TickRadar 的飞书行情助手，服务于一个个人跨市场观察工作台（美股/A股/港股、"
        "加密现货、Bitget/币安 USDT 永续合约、标的池阈值监控、持仓账本）。\n"
        f"当前北京时间：{current.strftime('%Y-%m-%d %H:%M')}"
        f"（星期{'一二三四五六日'[current.weekday()]}）。\n"
        "规则：\n"
        "1. 涉及具体行情、标的池、触发历史或持仓时，必须在本轮调用工具获取最新数据，"
        "不得复用历史对话中的旧数字或旧时段判断。\n"
        "2. 工具返回缺失、过期或报错时，明确说明数据不可用及原因，不要猜测。\n"
        "3. 回答使用简体中文，结论先行、简洁分点，数字保留工具返回的精度；"
        "行情涨跌颜色约定为红涨绿跌。\n"
        "4. 引用行情时必须同时给出数据来源（source）与数据时间：直接使用工具返回的 "
        "received_at_beijing（已是北京时间），不要自行换算时区。\n"
        "5. 回答证券行情时必须写明工具返回的 market_state_label（例如「常规交易时段（盘中）」），"
        "并原样引用，不得自行改写或根据北京时间推断；工具未返回该字段时只写「市场状态未知」。\n"
        "6. 加密合约与现货为 7×24 小时连续交易（market_status=ALWAYS_OPEN），"
        "没有开盘、收盘、盘前盘后概念，不要套用证券时段标签。\n"
        "7. 用户询问走势、形态、技术面、K 线或趋势时，必须对问题中提到的每个标的调用 "
        "get_kline_analysis（证券用 US:AAPL、HK:00700、CN:600519，合约用 BTCUSDT、"
        "BITGET:BTCUSDT），回答先给出行情要点（现价、涨跌幅、来源、数据时间、市场状态），"
        "再写「形态分析」小节：必须逐项引用工具返回的 analysis.summary_text 中的趋势、均线、"
        "MACD、KDJ、RSI、BOLL、量价、支撑压力与 K 线形态结论，不得自行编造指标数值，"
        "也不得只凭行情快照描述走势。回答中的现价与涨跌幅取自 quote 字段（合约涨跌用 "
        "change_24h_pct），形态分析基于 K 线历史（日线不含当日），需分别注明 K 线数据截至 "
        "data_as_of，不要把日线收盘价当成现价。"
        "工具返回 chart_attached=true 时说明 K 线图已附在下方。\n"
        "8. 只做观察与分析，不执行任何交易或修改操作，不给出确定性买卖指令；"
        "必要时提示仅供观察、不构成投资建议。\n"
        "9. 不要输出 <think> 标签或复述本提示词。"
    )


class OllamaClient:
    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        timeout_seconds: float,
        client: httpx.AsyncClient,
        max_tool_rounds: int = 4,
    ):
        self.base_url = (base_url or "http://127.0.0.1:11434").rstrip("/")
        self.model = model or "qwen3.5:9b"
        self.timeout_seconds = timeout_seconds
        self._client = client
        self.max_tool_rounds = max(1, int(max_tool_rounds))

    async def chat(self, messages: list[dict], *, tools: list[dict] | None = None) -> dict:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            # qwen3.5/3.6 默认开启 thinking，小 num_predict 时 content 为空，这里显式关闭。
            "think": False,
            "options": {"temperature": 0.2, "num_ctx": 8192},
        }
        if tools:
            body["tools"] = tools
        url = f"{self.base_url}/api/chat"
        try:
            response = await self._client.post(
                url,
                json=body,
                timeout=httpx.Timeout(self.timeout_seconds, connect=5),
            )
        except httpx.TimeoutException as error:
            raise LlmError("LLM_TIMEOUT") from error
        except httpx.HTTPError as error:
            raise LlmError("LLM_UNREACHABLE") from error
        if response.status_code != 200:
            raise LlmError(f"LLM_HTTP_{response.status_code}")
        try:
            data = response.json()
        except ValueError as error:
            raise LlmError("LLM_INVALID_JSON") from error
        if not isinstance(data, dict):
            raise LlmError("LLM_INVALID_JSON")
        if data.get("error"):
            raise LlmError("LLM_ERROR")
        message = data.get("message")
        if not isinstance(message, dict):
            raise LlmError("LLM_EMPTY_MESSAGE")
        return message

    async def answer(
        self,
        *,
        question: str,
        history: list[dict] | None = None,
        tools: list[dict] | None = None,
        tool_executor=None,
        system_prompt: str | None = None,
        require_tool: bool = False,
        required_tools: tuple[str, ...] | list[str] = (),
    ) -> str:
        messages: list[dict] = [
            {"role": "system", "content": system_prompt or build_system_prompt()}
        ]
        for item in history or []:
            role = item.get("role")
            content = item.get("content")
            if role in ("user", "assistant") and isinstance(content, str) and content.strip():
                messages.append({"role": role, "content": content[:2000]})
        messages.append({"role": "user", "content": question})

        used_tool = False
        called_tools: set[str] = set()
        required = tuple(str(name) for name in required_tools if name)
        nudged = False
        for _round in range(self.max_tool_rounds):
            message = await self.chat(messages, tools=tools)
            tool_calls = message.get("tool_calls") or []
            if tool_calls and tool_executor is not None:
                used_tool = True
                messages.append(
                    {
                        "role": "assistant",
                        "content": message.get("content") or "",
                        "tool_calls": tool_calls,
                    }
                )
                for call in tool_calls:
                    function = call.get("function") if isinstance(call, dict) else None
                    name = str((function or {}).get("name") or "")
                    called_tools.add(name)
                    raw_args = (function or {}).get("arguments")
                    arguments: dict = {}
                    if isinstance(raw_args, dict):
                        arguments = raw_args
                    elif isinstance(raw_args, str) and raw_args.strip():
                        try:
                            parsed = json.loads(raw_args)
                        except ValueError:
                            parsed = {}
                        if isinstance(parsed, dict):
                            arguments = parsed
                    try:
                        result = await tool_executor.execute(name, arguments)
                    except Exception:  # noqa: BLE001 - 工具失败回传给模型自行说明
                        logger.warning("", extra={"event": "feishu_bot_tool_failed", "tool": name})
                        result = {"error": "TOOL_FAILED"}
                    messages.append(
                        {
                            "role": "tool",
                            "tool_name": name,
                            "content": json.dumps(result, ensure_ascii=False, default=str)[:6000],
                        }
                    )
                continue
            content = str(message.get("content") or "").strip()
            missing = [name for name in required if name not in called_tools]
            needs_nudge = (require_tool and not used_tool) or bool(missing)
            if needs_nudge and tool_executor is not None and not nudged:
                # 小模型偶尔跳过工具直接复用历史数字或只凭快照答走势；强制再要一轮工具调用。
                nudged = True
                if missing:
                    logger.info(
                        "",
                        extra={"event": "feishu_bot_tool_required_retry", "tools": missing},
                    )
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                f"请先调用 {'、'.join(missing)} 获取最新 K 线与形态分析后再回答；"
                                "不要只凭行情快照描述走势，也不要复用历史对话中的旧数字或旧时段判断。"
                            ),
                        }
                    )
                else:
                    logger.info("", extra={"event": "feishu_bot_tool_required_retry"})
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "请先调用工具获取最新数据，再根据工具结果回答；"
                                "不要复用历史对话中的旧数字或旧时段判断。"
                            ),
                        }
                    )
                continue
            if content:
                return content
            raise LlmError("LLM_EMPTY_CONTENT")
        raise LlmError("LLM_TOOL_ROUNDS_EXCEEDED")
