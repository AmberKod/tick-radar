"""RSI/BOLL 的应用层辅助：预热长度、参数摘要与计算调用，日线和分钟共用。"""

import hashlib
import json
from decimal import Decimal

from cross_market.modules.indicators.domain.calculations import ExtraParams, calculate_extras

FORMULA_NOTES = [
    "RSI：收盘价逐根涨跌，前n个涨幅与跌幅的简单均值作种子，之后按Wilder递推；"
    "RSI=100×平均涨幅÷(平均涨幅+平均跌幅)，两者均为零时取50",
    "BOLL：中轨为n根收盘价SMA；标准差为总体口径（除以n）；上下轨=中轨±倍数×标准差",
    "Decimal精度80；输出10位小数、ROUND_HALF_EVEN；未成熟值为空；仅供观察，不产生信号",
]
WARMUP_WARNING = "请求RSI/BOLL扩大了预取历史，主指标递归种子可能与未请求时略有差异"


def extra_params(body) -> ExtraParams:
    return ExtraParams(body.rsi_period, body.boll_period, Decimal(body.boll_multiplier))


def extra_warmup(parameters: ExtraParams) -> int:
    # RSI 为递归指标，取5倍周期预热；BOLL 只需一个完整窗口。
    return max(parameters.boll_period, 5 * parameters.rsi_period + 1)


def extra_hash(body) -> str:
    canonical = json.dumps(body.model_dump(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute(bars, parameters: ExtraParams):
    return calculate_extras(bars, parameters)
