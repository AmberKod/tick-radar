"""飞书交互机器人的卡片构造（卡片 JSON 2.0）。

只构造与业务无关的通用卡片：思考中、回答、错误、帮助与命令结果。
按钮回调统一通过 `behaviors: [{"type": "callback", "value": {...}}]` 传参。
"""

from __future__ import annotations

import re
from datetime import datetime
from zoneinfo import ZoneInfo

BEIJING = ZoneInfo("Asia/Shanghai")
ANSWER_LIMIT = 3600
QUESTION_LIMIT = 300
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)

DISCLAIMER = "数据来自 TickRadar 只读观察快照与本地模型生成，仅供观察，不构成投资建议。"


def _md(content: str) -> dict:
    return {"tag": "markdown", "content": content}


def _footer(text: str) -> dict:
    return {"tag": "markdown", "content": f"<font color='grey'>{text}</font>"}


def _button(label: str, value: dict, *, button_type: str = "default") -> dict:
    return {
        "tag": "button",
        "text": {"tag": "plain_text", "content": label},
        "type": button_type,
        "behaviors": [{"type": "callback", "value": value}],
    }


def _card(title: str, template: str, elements: list[dict]) -> dict:
    return {
        "schema": "2.0",
        "config": {"width_mode": "fill"},
        "header": {
            "title": {"tag": "plain_text", "content": title[:120]},
            "template": template,
        },
        "body": {"elements": elements},
    }


def beijing_time(value: datetime | None = None) -> str:
    return (value or datetime.now(BEIJING)).astimezone(BEIJING).strftime("%m-%d %H:%M")


def clean_answer(text: str, limit: int = ANSWER_LIMIT) -> str:
    cleaned = _THINK_RE.sub("", text or "").strip()
    # 个别小模型会在开头误输出字面量 /n 代替换行，展示前清掉。
    cleaned = re.sub(r"^(?:/n\s*)+", "", cleaned).strip()
    if len(cleaned) > limit:
        cleaned = cleaned[:limit].rstrip() + "\n\n…（回答过长，已截断）"
    return cleaned or "模型没有返回有效内容。"


def short_question(question: str) -> str:
    text = " ".join((question or "").split())
    if len(text) > QUESTION_LIMIT:
        text = text[:QUESTION_LIMIT].rstrip() + "…"
    return text or "（空）"


def thinking_card(question: str) -> dict:
    return _card(
        "TickRadar 助手",
        "blue",
        [
            _md(f"**问题**：{short_question(question)}"),
            _md("正在思考…"),
            _footer("本地模型推理中，完成后自动更新本卡片"),
        ],
    )


def _image_elements(images: list[dict] | None) -> list[dict]:
    elements: list[dict] = []
    for image in images or []:
        img_key = str(image.get("img_key") or "")
        if not img_key:
            continue
        caption = str(image.get("caption") or "")[:200]
        if caption:
            elements.append(_md(f"<font color='grey'>{caption}</font>"))
        elements.append(
            {
                "tag": "img",
                "img_key": img_key,
                "alt": {"tag": "plain_text", "content": caption[:120] or "K线图"},
                "scale_type": "fit_horizontal",
                "corner_radius": "6px",
                "preview": True,
                "margin": "0px",
            }
        )
    return elements


def answer_card(
    question: str,
    answer: str,
    *,
    ask_id: str,
    model: str,
    images: list[dict] | None = None,
    chart_note: str = "",
    now: datetime | None = None,
) -> dict:
    elements: list[dict] = [
        _md(f"**问题**：{short_question(question)}"),
        {"tag": "hr"},
        _md(clean_answer(answer)),
    ]
    elements.extend(_image_elements(images))
    if chart_note:
        elements.append(_md(f"<font color='grey'>{chart_note}</font>"))
    elements.extend(
        [
            {"tag": "hr"},
            _button("重新生成", {"a": "regen", "id": ask_id}),
            _footer(f"模型：{model} · {beijing_time(now)} GMT+8 · {DISCLAIMER}"),
        ]
    )
    return _card("TickRadar 助手", "blue", elements)


def error_card(question: str, message: str, *, ask_id: str = "") -> dict:
    elements = [
        _md(f"**问题**：{short_question(question)}"),
        _md(f"生成失败：{message}"),
    ]
    if ask_id:
        elements.append(_button("重试", {"a": "regen", "id": ask_id}))
    elements.append(_footer(DISCLAIMER))
    return _card("TickRadar 助手", "orange", elements)


def plain_card(
    title: str,
    body_md: str,
    *,
    template: str = "blue",
    footer: str = "",
    images: list[dict] | None = None,
    chart_note: str = "",
) -> dict:
    elements: list[dict] = [_md(body_md)]
    elements.extend(_image_elements(images))
    if chart_note:
        elements.append(_md(f"<font color='grey'>{chart_note}</font>"))
    if footer:
        elements.append(_footer(footer))
    return _card(title, template, elements)


HELP_MD = "\n".join(
    [
        "**可用命令**",
        "- `/help` 查看帮助",
        "- `/quote 标的` 查询缓存行情，例如 `/quote BTCUSDT`、`/quote US:AAPL`、`/quote HK:00700`",
        "- `/kline 标的 [1h|1d]` 查询 K 线图与形态分析，例如 `/kline US:AAPL`、`/kline BTCUSDT 1h`",
        "- `/pools` 查看标的池与成员行情",
        "- `/positions` 查看当前持仓",
        "- `/events [池名]` 查看最近触发历史",
        "",
        "**自然语言**",
        "直接发送问题即可，例如「苹果和美光现在什么走势？」「我的持仓今天怎么样？」",
        "问走势、形态、技术面或 K 线时，回答会附带 K 线图与形态分析"
        "（趋势、均线、MACD、KDJ、RSI、BOLL、量价、支撑压力）。",
        "模型会调用 TickRadar 的只读行情/标的池/持仓数据后回答，不会执行任何交易或修改操作。",
    ]
)


def help_card() -> dict:
    return plain_card("TickRadar 助手 · 帮助", HELP_MD, template="blue", footer=DISCLAIMER)
