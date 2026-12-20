"""服务端渲染 K 线蜡烛图 PNG（供飞书 img 组件上传展示）。

只做纯绘图，不发起网络请求；图内文案保持 ASCII，使用 Pillow 内置可缩放字体。
红涨绿跌（中国市场习惯），含 MA5/MA10、成交量与最新价标线。
"""

from __future__ import annotations

import io
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

# 内置中文字体（Noto Sans SC 子集），用于在标题栏渲染中文标的名称。
FONT_PATH = Path(__file__).resolve().parent / "fonts" / "NotoSansSC-Regular.otf"

SCALE = 2
DEFAULT_WIDTH = 600
DEFAULT_HEIGHT = 380

BG = "#FFFFFF"
GRID = "#EEF0F4"
TEXT = "#1D2129"
MUTED = "#86909C"
UP = "#F53F3F"
DOWN = "#00B42A"
UP_VOL = "#FFC9C9"
DOWN_VOL = "#B7EBC6"
MA5_COLOR = "#FF7D00"
MA10_COLOR = "#722ED1"
FLAT = "#86909C"


@lru_cache(maxsize=16)
def _font(size: int) -> ImageFont.FreeTypeFont:
    pixel_size = size * SCALE
    if FONT_PATH.exists():
        try:
            return ImageFont.truetype(str(FONT_PATH), pixel_size)
        except OSError:
            pass
    return ImageFont.load_default(size=pixel_size)


def _moving_average(values: list[float], period: int) -> list[float | None]:
    result: list[float | None] = []
    running = 0.0
    for idx, value in enumerate(values):
        running += value
        if idx >= period:
            running -= values[idx - period]
        result.append(running / period if idx >= period - 1 else None)
    return result


def _fmt_price(value: float) -> str:
    if abs(value) >= 1000:
        return f"{value:,.2f}" if value != int(value) else f"{value:,.0f}"
    if abs(value) >= 1:
        return f"{value:.2f}"
    return f"{value:.4f}"


def change_style(pct: float) -> tuple[str, str, int]:
    """涨跌幅文案、颜色与方向（1 涨 / -1 跌 / 0 平），四舍五入到 0.01%。"""
    value = round(float(pct), 2)
    if value > 0:
        return f"{value:+.2f}%", UP, 1
    if value < 0:
        return f"{value:+.2f}%", DOWN, -1
    return "0.00%", FLAT, 0


def render_candlestick_png(
    symbol: str,
    interval_label: str,
    bars: list[dict],
    *,
    title: str | None = None,
    change_pct: float | None = None,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
) -> bytes:
    """把时间正序的 OHLCV bars 渲染成 PNG 字节。

    bars 每项: {"t": 时间标签, "o": 开, "h": 高, "l": 低, "c": 收, "v": 成交量}。
    title 为标题栏左侧展示的标的名称（如「智谱 ZHIPUUSDT」），缺省用 symbol。
    change_pct 为标题栏展示的涨跌幅（由调用方按表格同口径传入）；缺省时取最后两根收盘价差。
    """
    if not bars:
        raise ValueError("bars 不能为空")
    w, h = width * SCALE, height * SCALE
    img = Image.new("RGB", (w, h), BG)
    draw = ImageDraw.Draw(img)

    f_title = _font(17)
    f_small = _font(10)
    f_axis = _font(11)
    f_tag = _font(11)

    left = 12 * SCALE
    right = w - 58 * SCALE
    top = 48 * SCALE
    bottom = h - 20 * SCALE
    vol_h = 44 * SCALE
    vol_top = bottom - vol_h
    price_bottom = vol_top - 10 * SCALE
    plot_w = right - left
    plot_h = price_bottom - top

    closes = [float(b["c"]) for b in bars]
    highs = [float(b["h"]) for b in bars]
    lows = [float(b["l"]) for b in bars]
    volumes = [float(b.get("v") or 0) for b in bars]
    p_min, p_max = min(lows), max(highs)
    if p_max <= p_min:
        p_max = p_min + 1.0
    pad = (p_max - p_min) * 0.06
    p_min -= pad
    p_max += pad
    p_range = p_max - p_min

    def py(price: float) -> float:
        return top + (p_max - price) / p_range * plot_h

    # 标题：左侧 标的名称 + 周期，右侧 最新价 + 涨跌三角与百分比
    last_close = closes[-1]
    if change_pct is None:
        prev_close = closes[-2] if len(closes) > 1 else closes[0]
        pct = (last_close - prev_close) / prev_close * 100 if prev_close else 0.0
    else:
        pct = float(change_pct)
    pct_text, color, direction = change_style(pct)
    price_text = _fmt_price(last_close)
    right_x = w - 12 * SCALE
    pct_w = draw.textlength(pct_text, font=f_title)
    price_w = draw.textlength(price_text, font=f_title)
    draw.text((right_x - pct_w, 8 * SCALE), pct_text, fill=color, font=f_title)
    price_x = right_x - pct_w - 14 * SCALE - price_w
    draw.text((price_x, 8 * SCALE), price_text, fill=TEXT, font=f_title)
    title_text = f"{title or symbol}  {interval_label}"
    title_font = f_title
    title_max_w = max(60 * SCALE, price_x - left - 12 * SCALE)
    for size in (17, 16, 15, 14, 13, 12, 11):
        candidate = _font(size)
        if draw.textlength(title_text, font=candidate) <= title_max_w:
            title_font = candidate
            break
        title_font = candidate
    while len(title_text) > 4 and draw.textlength(title_text, font=title_font) > title_max_w:
        title_text = title_text[:-2].rstrip() + ".."
    draw.text((left, 8 * SCALE), title_text, fill=TEXT, font=title_font)
    tri_x = right_x - pct_w - 11 * SCALE
    if direction > 0:
        draw.polygon(
            [
                (tri_x, 27 * SCALE),
                (tri_x + 9 * SCALE, 27 * SCALE),
                (tri_x + 4.5 * SCALE, 17 * SCALE),
            ],
            fill=color,
        )
    elif direction < 0:
        draw.polygon(
            [
                (tri_x, 17 * SCALE),
                (tri_x + 9 * SCALE, 17 * SCALE),
                (tri_x + 4.5 * SCALE, 27 * SCALE),
            ],
            fill=color,
        )

    # 均线图例
    lx = left
    legend_y = 31 * SCALE
    for label, legend_color in (("MA5", MA5_COLOR), ("MA10", MA10_COLOR)):
        draw.line(
            [(lx, legend_y + 6 * SCALE), (lx + 14 * SCALE, legend_y + 6 * SCALE)],
            fill=legend_color,
            width=2 * SCALE,
        )
        draw.text((lx + 18 * SCALE, legend_y), label, fill=MUTED, font=f_small)
        lx += 50 * SCALE

    # 水平网格与右侧价格刻度
    for idx in range(5):
        price = p_min + p_range * idx / 4
        y = py(price)
        draw.line([(left, y), (right, y)], fill=GRID, width=SCALE)
        draw.text((right + 6 * SCALE, y - 8 * SCALE), _fmt_price(price), fill=MUTED, font=f_axis)

    # 蜡烛与成交量
    n = len(bars)
    slot = plot_w / n
    body_w = max(2 * SCALE, int(slot * 0.62))
    v_max = max(volumes) or 1.0
    for i, bar in enumerate(bars):
        cx = left + slot * (i + 0.5)
        o, high, low, c = (
            float(bar["o"]),
            float(bar["h"]),
            float(bar["l"]),
            float(bar["c"]),
        )
        up = c >= o
        candle_color = UP if up else DOWN
        wick_w = max(SCALE, int(slot * 0.12))
        draw.line([(cx, py(high)), (cx, py(low))], fill=candle_color, width=wick_w)
        y_top, y_bot = py(max(o, c)), py(min(o, c))
        if y_bot - y_top < SCALE:
            y_bot = y_top + SCALE
        draw.rectangle(
            [cx - body_w / 2, y_top, cx + body_w / 2, y_bot],
            fill=candle_color,
        )
        vol_h_px = max(SCALE, volumes[i] / v_max * vol_h)
        draw.rectangle(
            [cx - body_w / 2, bottom - vol_h_px, cx + body_w / 2, bottom],
            fill=UP_VOL if up else DOWN_VOL,
        )

    # MA5 / MA10
    for period, ma_color in ((5, MA5_COLOR), (10, MA10_COLOR)):
        points = [
            (left + slot * (i + 0.5), py(value))
            for i, value in enumerate(_moving_average(closes, period))
            if value is not None
        ]
        if len(points) > 1:
            draw.line(points, fill=ma_color, width=SCALE + 1)

    # 最新价虚线
    last_y = py(last_close)
    x = left
    dash, gap = 6 * SCALE, 4 * SCALE
    while x < right:
        draw.line([(x, last_y), (min(x + dash, right), last_y)], fill=color, width=SCALE)
        x += dash + gap
    tag_w = max(46 * SCALE, int(draw.textlength(price_text, font=f_tag)) + 10 * SCALE)
    tag_x0 = right + 2 * SCALE
    tag_x1 = min(w - 2 * SCALE, tag_x0 + tag_w)
    draw.rounded_rectangle(
        [tag_x0, last_y - 9 * SCALE, tag_x1, last_y + 9 * SCALE],
        radius=3 * SCALE,
        fill=color,
    )
    draw.text(
        ((tag_x0 + tag_x1) / 2, last_y),
        price_text,
        fill="#FFFFFF",
        font=f_tag,
        anchor="mm",
    )

    # 时间刻度
    tick_idx = sorted({0, n // 3, (2 * n) // 3, n - 1})
    for i in tick_idx:
        label = str(bars[i].get("t") or "")
        if not label:
            continue
        text_w = draw.textlength(label, font=f_axis)
        cx = left + slot * (i + 0.5)
        tx = min(max(cx - text_w / 2, left), right - text_w)
        draw.text((tx, bottom + 5 * SCALE), label, fill=MUTED, font=f_axis)

    out = img.resize((width, height), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    out.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()
