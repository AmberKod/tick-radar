"""十进制格式化的唯一实现。

收敛之前 analytics 模块里有 **5 份 `fmt_pct`、4 份 `fmt_money`**，其中
`risk_stress` 的 `MONEY_Q` 是 `0.01`、其余是 `1e-8`——同名不同精度，是最容易
出事故的那种重复（调用方以为拿到 8 位，实际被截到分）。

现在统一在这里：

- `PCT_Q`：百分比保留 2 位，用于所有 `*_pct` 字段；
- `MONEY_Q`：金额保留 8 位，用于权益、流水、归因金额等需要精确到厘的场景；
- 需要 2 位金额的地方**不要**另起一个同名函数，直接在调用点 `quantize`。

放在 `domain/` 而不是 `application/`，因为 domain 层的回测与风险引擎也要用，
而 domain 不允许反向依赖 application。
"""

from decimal import ROUND_HALF_UP, Decimal

PCT_Q = Decimal("0.01")
MONEY_Q = Decimal("0.00000001")
AMOUNT_2_Q = Decimal("0.01")
RATIO_Q = Decimal("0.0001")


def fmt_pct(value: Decimal) -> str:
    return format(value.quantize(PCT_Q, rounding=ROUND_HALF_UP), "f")


def fmt_money(value: Decimal) -> str:
    return format(value.quantize(MONEY_Q, rounding=ROUND_HALF_UP), "f")


def fmt_ratio(value: Decimal) -> str:
    """无量纲比率（β、分散化比率）保留 4 位。"""
    return format(value.quantize(RATIO_Q, rounding=ROUND_HALF_UP), "f")


def fmt_amount_2(value: Decimal) -> str:
    """金额保留 2 位（分）。

    风险金额（VaR / CVaR / 情景冲击）用这个，不要复用 `fmt_money`——后者是 8 位，
    两者混用会让同一个字段在不同端点出现不同小数位。
    """
    return format(value.quantize(AMOUNT_2_Q, rounding=ROUND_HALF_UP), "f")
