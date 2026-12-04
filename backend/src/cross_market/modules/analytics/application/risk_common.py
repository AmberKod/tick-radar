"""风险类端点的公共取数层：估值 → 按标的聚合 → 历史日线 → 对齐后的输入。

波动率/风险贡献与 VaR/压力测试共用同一套输入，避免两个端点对
「哪些持仓算进来了、用的是哪段样本」给出不一致的口径。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, localcontext

from sqlalchemy.ext.asyncio import AsyncSession

from cross_market.modules.analytics.application.schemas import Currency
from cross_market.modules.analytics.domain import risk_contribution as engine
from cross_market.modules.analytics.domain.formatting import fmt_pct
from cross_market.modules.portfolio.application import consolidated

ADJUSTMENT_LABELS = {"raw": "不复权", "qfq": "前复权", "hfq": "后复权"}
DEFAULT_ADJUSTMENT = "qfq"


@dataclass(slots=True)
class Holding:
    symbol: str
    name: str
    currency: str
    base_value: Decimal | None
    excluded_reason: str | None = None


@dataclass(slots=True)
class RiskInputs:
    """一次风险计算所需的全部只读输入；`series` 只含取数成功的标的。"""

    valuation: object
    holdings: list[Holding]
    series: dict[str, engine.PriceSeries] = field(default_factory=dict)
    weights: dict[str, Decimal] = field(default_factory=dict)
    meta: dict[str, tuple[str | None, str | None]] = field(default_factory=dict)
    excluded: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    total_value: Decimal = Decimal(0)
    covered_value: Decimal = Decimal(0)
    coverage_pct: str | None = None


def aggregate_holdings(valuation) -> list[Holding]:
    """按标的聚合基准币种市值；同一标的跨账户合并，缺汇率单独标记。"""
    merged: dict[str, Holding] = {}
    for account in valuation.accounts:
        rate_raw = account.fx_rate_to_base
        rate = None if rate_raw is None else Decimal(rate_raw)
        for position in account.positions:
            item = merged.get(position.symbol)
            if item is None:
                item = Holding(
                    symbol=position.symbol,
                    name=position.name,
                    currency=position.currency,
                    base_value=Decimal(0),
                )
                merged[position.symbol] = item
            if position.market_value is None:
                item.excluded_reason = "缺有效报价，市值不可用"
                item.base_value = None
                continue
            if rate is None:
                item.excluded_reason = "账户缺少基准币种汇率，市值无法折算"
                item.base_value = None
                continue
            if item.base_value is None:
                # 已有账户不可折算，保持不可折算状态，不拿部分市值冒充全量。
                continue
            with localcontext() as ctx:
                ctx.prec = 50
                item.base_value += Decimal(position.market_value) * rate
    return list(merged.values())


def weight_pct(value: Decimal | None, total: Decimal) -> str | None:
    if value is None or total <= 0:
        return None
    with localcontext() as ctx:
        ctx.prec = 50
        return fmt_pct(value / total * Decimal(100))


def short_error(exc: Exception) -> str:
    text = str(exc).strip() or exc.__class__.__name__
    return text if len(text) <= 60 else f"{text[:57]}…"


def series_of(data, symbol: str) -> engine.PriceSeries:
    points: list[tuple[date, Decimal]] = []
    for bar in data.bars:
        points.append((bar.date, Decimal(bar.close)))
    if not points:
        raise ValueError("历史日线为空")
    return engine.PriceSeries(symbol=symbol, points=tuple(points))


async def fetch_series(history_service, symbol: str, limit: int, adjustment: str):
    """取日线；请求复权失败时回退不复权，并返回实际口径。"""
    try:
        return await history_service.get_history(symbol, limit, adjustment), adjustment
    except Exception:  # noqa: BLE001 - 复权口径不可用时按不复权重试
        if adjustment == "raw":
            raise
    return await history_service.get_history(symbol, limit, "raw"), "raw"


async def load_inputs(
    session: AsyncSession,
    quote_service,
    history_service,
    *,
    base_currency: Currency = "CNY",
    window: int = 120,
    adjustment: str = DEFAULT_ADJUSTMENT,
) -> RiskInputs:
    valuation = await consolidated.value_portfolio(
        session, quote_service, base_currency=base_currency
    )
    holdings = aggregate_holdings(valuation)
    inputs = RiskInputs(valuation=valuation, holdings=holdings, warnings=list(valuation.warnings))
    inputs.total_value = sum((item.base_value for item in holdings if item.base_value), Decimal(0))
    if inputs.total_value <= 0:
        # 有仓但全部缺价/缺汇率时不要白拉一遍历史日线。
        return inputs

    for item in holdings:
        if item.base_value is None or item.base_value <= 0:
            inputs.excluded[item.symbol] = item.excluded_reason or "市值不可用"
            continue
        try:
            data, used = await fetch_series(history_service, item.symbol, window + 1, adjustment)
            parsed = series_of(data, item.symbol)
        except Exception as exc:  # noqa: BLE001 - 单标的失败降级为 partial
            inputs.excluded[item.symbol] = f"历史日线不可用：{short_error(exc)}"
            continue
        inputs.series[item.symbol] = parsed
        inputs.weights[item.symbol] = item.base_value
        inputs.meta[item.symbol] = (getattr(data, "source", None), used)
        if used != adjustment:
            inputs.warnings.append(
                f"{item.symbol} 的{ADJUSTMENT_LABELS.get(adjustment, adjustment)}日线不可用，"
                f"已回退{ADJUSTMENT_LABELS[used]}口径。"
            )

    inputs.covered_value = sum(inputs.weights.values(), Decimal(0))
    inputs.coverage_pct = weight_pct(inputs.covered_value, inputs.total_value)
    return inputs
