"""兼容旧导入路径：K 线 PNG 渲染已迁移到 `cross_market.shared.kline_image`。

通知渠道与飞书交互机器人共用同一套渲染实现与中文字体。
"""

from __future__ import annotations

from cross_market.shared.kline_image import change_style, render_candlestick_png

__all__ = ["change_style", "render_candlestick_png"]
