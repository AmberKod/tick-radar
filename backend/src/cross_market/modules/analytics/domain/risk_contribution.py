"""组合波动率与风险贡献纯函数引擎：零 IO、零跨模块依赖、全程 `Decimal`。

数学口径写死在这里，避免被误读成「预测风险」：

1. 收益率用**简单日收益** `r_t = c_t / c_{t-1} - 1`，只吃收盘价；
2. 多标的必须在**同一批共同交易日**上对齐（取日期交集），缺一天就整段丢弃，
   **不做前值填充**——填充会凭空压低相关系数与波动率；
3. 协方差用样本口径，分母 `n-1`；
4. 年化系数取 `√252`，只做等比缩放，不改变贡献结构；
5. 组合日波动 `σ_p = √(wᵀΣw)`；边际贡献 `MCTR_i = (Σw)_i / σ_p`；
   成分贡献 `CTR_i = w_i · MCTR_i`，因此恒有 `Σ CTR_i = σ_p`、占比合计 100%；
6. 权重按基准币种市值归一，但收益率是**各自原币**收益，
   汇率波动不在本口径内——这是已知边界，调用方必须显式披露。

退化情形：样本内价格完全不动时 `σ_p = 0`，贡献按 0 处理并标记
`degenerate=True`，绝不返回 NaN 或编造数字。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext

TRADING_DAYS_PER_YEAR = 252
PCT_Q = Decimal("0.01")
RATIO_Q = Decimal("0.0001")
MIN_SAMPLES = 30

with localcontext() as _ctx:
    _ctx.prec = 50
    SQRT_TRADING_DAYS = Decimal(TRADING_DAYS_PER_YEAR).sqrt()


def fmt_pct(value: Decimal) -> str:
    return format(value.quantize(PCT_Q, rounding=ROUND_HALF_UP), "f")


def fmt_ratio(value: Decimal) -> str:
    return format(value.quantize(RATIO_Q, rounding=ROUND_HALF_UP), "f")


@dataclass(frozen=True, slots=True)
class PriceSeries:
    """单标的的收盘价序列，按日期升序，日期必须唯一。"""

    symbol: str
    points: tuple[tuple[date, Decimal], ...]


@dataclass(frozen=True, slots=True)
class HoldingRisk:
    symbol: str
    weight: Decimal
    daily_sigma: Decimal
    annualized_sigma_pct: Decimal
    beta: Decimal | None
    contribution_daily: Decimal
    contribution_pct: Decimal | None


@dataclass(frozen=True, slots=True)
class Result:
    symbols: tuple[str, ...]
    samples: int
    from_date: date
    to_date: date
    daily_sigma: Decimal
    annualized_sigma_pct: Decimal
    weighted_average_sigma_pct: Decimal
    diversification_ratio: Decimal | None
    degenerate: bool
    holdings: tuple[HoldingRisk, ...]


def align_closes(series: dict[str, PriceSeries]) -> tuple[list[date], dict[str, list[Decimal]]]:
    """按日期交集对齐收盘价；任一条目重复日期或价格非正直接拒绝。"""
    if not series:
        raise ValueError("没有可用的价格序列")
    common: set[date] | None = None
    for item in series.values():
        seen: set[date] = set()
        for point_date, close in item.points:
            if point_date in seen:
                raise ValueError(f"{item.symbol} 的收盘价序列存在重复日期 {point_date}")
            seen.add(point_date)
            if close <= 0:
                raise ValueError(f"{item.symbol} 在 {point_date} 的收盘价非正，无法计算收益率")
        common = seen if common is None else common & seen
    dates = sorted(common or set())
    keep = set(dates)
    aligned = {
        symbol: [close for point_date, close in item.points if point_date in keep]
        for symbol, item in series.items()
    }
    return dates, aligned


def simple_returns(closes: list[Decimal]) -> list[Decimal]:
    return [closes[index] / closes[index - 1] - 1 for index in range(1, len(closes))]


def mean(values: list[Decimal]) -> Decimal:
    return sum(values, Decimal(0)) / Decimal(len(values))


def _covariance(xs: list[Decimal], ys: list[Decimal], mean_x, mean_y, n: int) -> Decimal:
    total = sum(((a - mean_x) * (b - mean_y) for a, b in zip(xs, ys, strict=True)), Decimal(0))
    return total / Decimal(n - 1)


def compute(
    series: dict[str, PriceSeries],
    weights: dict[str, Decimal],
    *,
    min_samples: int = MIN_SAMPLES,
) -> Result:
    """计算组合年化波动率与各标的成分风险贡献。

    `weights` 必须是同一口径（基准币种市值），函数内部只做归一化，不做货币换算。
    """
    with localcontext() as ctx:
        ctx.prec = 50

        symbols = [symbol for symbol in series if symbol in weights]
        if len(symbols) < len(series):
            missing = sorted(set(series) - set(symbols))
            raise ValueError(f"以下标的缺少权重：{', '.join(missing)}")
        if any(weights[symbol] < 0 for symbol in symbols):
            raise ValueError("持仓权重不能为负，本口径不处理空头")
        total_weight = sum((weights[symbol] for symbol in symbols), Decimal(0))
        if total_weight <= 0:
            raise ValueError("持仓权重合计为零，无法归一化")

        dates, aligned = align_closes({symbol: series[symbol] for symbol in symbols})
        if len(dates) < min_samples + 1:
            raise ValueError(
                f"共同交易日仅 {len(dates)} 个，不足 {min_samples + 1} 个，无法可靠估计协方差"
            )

        returns = {symbol: simple_returns(aligned[symbol]) for symbol in symbols}
        samples = len(dates) - 1
        means = {symbol: mean(values) for symbol, values in returns.items()}
        cov = {
            left: {
                right: _covariance(
                    returns[left], returns[right], means[left], means[right], samples
                )
                for right in symbols
            }
            for left in symbols
        }

        weight = {symbol: weights[symbol] / total_weight for symbol in symbols}
        # (Σw)_i：第 i 个标的与组合的协方差
        cov_with_portfolio = {
            left: sum((weight[right] * cov[left][right] for right in symbols), Decimal(0))
            for left in symbols
        }
        variance = sum(
            (weight[symbol] * cov_with_portfolio[symbol] for symbol in symbols), Decimal(0)
        )
        if variance < 0:
            raise ValueError("协方差矩阵非半正定，数值不可用")

        daily_sigma = variance.sqrt()
        annual_factor = SQRT_TRADING_DAYS * Decimal(100)
        annualized = daily_sigma * annual_factor
        weighted_average = (
            sum((weight[symbol] * cov[symbol][symbol].sqrt() for symbol in symbols), Decimal(0))
            * annual_factor
        )

        degenerate = daily_sigma == 0
        holdings: list[HoldingRisk] = []
        for symbol in symbols:
            daily_vol = cov[symbol][symbol].sqrt()
            if degenerate:
                beta = None
                contribution = Decimal(0)
                contribution_pct = Decimal(0)
            else:
                beta = cov_with_portfolio[symbol] / variance
                contribution = weight[symbol] * cov_with_portfolio[symbol] / daily_sigma
                contribution_pct = contribution / daily_sigma * Decimal(100)
            holdings.append(
                HoldingRisk(
                    symbol=symbol,
                    weight=weight[symbol],
                    daily_sigma=daily_vol,
                    annualized_sigma_pct=daily_vol * annual_factor,
                    beta=beta,
                    contribution_daily=contribution,
                    contribution_pct=contribution_pct,
                )
            )

        diversification = None if degenerate or annualized == 0 else weighted_average / annualized

        return Result(
            symbols=tuple(symbols),
            samples=samples,
            from_date=dates[0],
            to_date=dates[-1],
            daily_sigma=daily_sigma,
            annualized_sigma_pct=annualized,
            weighted_average_sigma_pct=weighted_average,
            diversification_ratio=diversification,
            degenerate=degenerate,
            holdings=tuple(holdings),
        )
