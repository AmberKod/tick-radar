from collections.abc import Mapping
from decimal import ROUND_HALF_EVEN, Decimal, localcontext


def fx_cross_rate(
    eur_rates: Mapping[str, str], from_currency: str, to_currency: str
) -> str:
    """返回展示用交叉汇率。金额换算应直接使用原始 EUR 汇率。"""
    if from_currency == to_currency:
        return "1.000000000000"
    source = Decimal(1) if from_currency == "EUR" else Decimal(eur_rates[from_currency])
    target = Decimal(1) if to_currency == "EUR" else Decimal(eur_rates[to_currency])
    with localcontext() as context:
        context.prec = 80
        context.rounding = ROUND_HALF_EVEN
        return format((target / source).quantize(Decimal("0.000000000001")), "f")
