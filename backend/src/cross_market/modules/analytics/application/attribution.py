"""组合收益归因：把两个可比较冻结观察快照之间的净资产变化拆成四类贡献 + 残差。

数学口径（每个账户先按**原币**算，再折算成基准币）：

    ΔNAV_base = rate0·ΔNAV_native + Δrate·NAV1_native

其中

    ΔNAV_native = Δcash + Σ ΔMV
                = Δcash + Σ q0·(p1-p0) + Σ (q1-q0)·p1
                  └ cash ┘  └── price ──┘  └── trade ──┘

所以四个桶按定义就配平：

    price  = Σ rate0 · q0 · (p1 - p0)        # 存量价格变动
    trade  = Σ rate0 · (ΔMV - 价格项)         # 换手与新建/清仓，取差额保证不漏项
    cash   = rate0 · Δcash                   # 现金变动（出入金、费用、分红、已实现盈亏）
    fx     = Δrate · NAV1_native             # 汇率变动对期末原币净资产的重新折算

`residual = ΔNAV - (price + trade + cash + fx)`，正常情况下应当为 0；非 0 只可能来自
估值不完整的账户、缺失报价或四舍五入。残差**永远显式返回**，不做均摊、不塞进价格项。

边界（写死，避免被误读成正式收益归因）：

- 只在**已冻结**快照上计算，不读实时报价、不写库、不发外部请求；
- 只归因「两个账户都出现且估值完整」的账户，其余账户整体落入残差并给出告警；
- 外部净流入（出入金）从观察收益里剔除，所以 `observed_return = ΔNAV - external_net_flow`；
- 快照口径是观察值，不是日终正式估值，也不是 TWR/MWR 收益率。
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, localcontext

from sqlalchemy.ext.asyncio import AsyncSession

from cross_market.modules.analytics.application.attribution_schemas import (
    AttributionBreakdown,
    AttributionContribution,
    AttributionCoverage,
    AttributionResponse,
    AttributionWindow,
)
from cross_market.modules.analytics.application.calculations import (
    MONEY_Q,
    PCT_Q,
    market_of,
)
from cross_market.modules.analytics.application.schemas import Currency
from cross_market.modules.portfolio.application import snapshots
from cross_market.modules.portfolio.application.snapshot_schemas import ObservationSnapshot
from cross_market.shared.exceptions import AppError

ZERO = Decimal(0)
IDENTITY_TOLERANCE = Decimal("0.00000002")


def fmt_money(value: Decimal) -> str:
    return format(value.quantize(MONEY_Q, rounding=ROUND_HALF_UP), "f")


def fmt_pct(value: Decimal) -> str:
    return format(value.quantize(PCT_Q, rounding=ROUND_HALF_UP), "f")


def _dec(value: str | None) -> Decimal | None:
    return None if value is None else Decimal(value)


def _positions_of(account) -> dict[str, dict]:
    """把账户内持仓按标的聚合；同标的重复出现时合并数量与市值，价格取最后一个非空值。"""
    merged: dict[str, dict] = {}
    for position in account.positions:
        quantity = Decimal(position.quantity)
        price = _dec(position.price)
        market_value = _dec(position.market_value)
        bucket = merged.setdefault(
            position.symbol,
            {
                "symbol": position.symbol,
                "name": position.name,
                "currency": position.currency,
                "quantity": ZERO,
                "price": None,
                "market_value": ZERO,
                "missing_value": False,
            },
        )
        bucket["quantity"] += quantity
        if price is not None:
            bucket["price"] = price
        if market_value is None:
            if quantity > 0:
                bucket["missing_value"] = True
        else:
            bucket["market_value"] += market_value
    return merged


def compute_attribution(
    start: ObservationSnapshot,
    end: ObservationSnapshot,
) -> AttributionResponse:
    """纯计算：两个快照 → 归因结果。不做 I/O，便于单元测试。"""
    start_nav = _dec(start.valuation.net_asset_value)
    end_nav = _dec(end.valuation.net_asset_value)
    external_net_flow = _dec(end.comparison.external_net_flow)

    base = AttributionResponse(
        base_currency=end.base_currency,
        checked_at=datetime.now(UTC),
        status="unavailable",
        reason=None,
    )

    if start_nav is None or end_nav is None:
        base.reason = (
            "起止快照中至少一侧净资产不完整（存在缺价或缺少汇率），无法给出可配平的归因结果"
        )
        base.warnings.append("归因要求起止快照都具备完整估值；请先补齐缺失报价后重新冻结快照。")
        return base

    with localcontext() as ctx:
        ctx.prec = 80
        nav_change = end_nav - start_nav
        warnings: list[str] = [
            "归因基于两个冻结观察快照的估值差，不是日终正式收益归因，也不是 TWR/MWR 收益率。",
        ]

        accounts_start = {acc.account_id: acc for acc in start.valuation.accounts}
        accounts_end = {acc.account_id: acc for acc in end.valuation.accounts}
        shared = [account_id for account_id in accounts_end if account_id in accounts_start]
        only_one_side = [
            account_id
            for account_id in set(accounts_start) | set(accounts_end)
            if account_id not in accounts_start or account_id not in accounts_end
        ]

        price_effect = ZERO
        trade_effect = ZERO
        cash_effect = ZERO
        fx_effect = ZERO
        attributed_accounts = 0
        symbol_totals: dict[str, dict] = {}
        symbols_total = 0
        symbols_attributed = 0
        missing_price_symbols = 0

        for account_id in shared:
            acc0, acc1 = accounts_start[account_id], accounts_end[account_id]
            symbols_total += len({*_positions_of(acc0), *_positions_of(acc1)})
            rate0 = _dec(acc0.fx_rate_to_base)
            rate1 = _dec(acc1.fx_rate_to_base)
            if not acc0.complete or not acc1.complete or rate0 is None or rate1 is None:
                warnings.append(f"账户 {acc1.name} 估值不完整或缺少参考汇率，已整体计入残差")
                continue

            positions0 = _positions_of(acc0)
            positions1 = _positions_of(acc1)
            if any(item["missing_value"] for item in (*positions0.values(), *positions1.values())):
                warnings.append(f"账户 {acc1.name} 存在缺价持仓，已整体计入残差")
                continue

            cash0 = Decimal(acc0.cash_balance)
            cash1 = Decimal(acc1.cash_balance)
            nav1_native = cash1 + sum((item["market_value"] for item in positions1.values()), ZERO)

            account_price = ZERO
            account_trade = ZERO
            for symbol in {*positions0, *positions1}:
                item0 = positions0.get(symbol)
                item1 = positions1.get(symbol)
                quantity0 = item0["quantity"] if item0 else ZERO
                quantity1 = item1["quantity"] if item1 else ZERO
                value0 = item0["market_value"] if item0 else ZERO
                value1 = item1["market_value"] if item1 else ZERO
                price0 = item0["price"] if item0 else None
                price1 = item1["price"] if item1 else None

                delta_native = value1 - value0
                splittable = quantity0 > 0 and quantity1 > 0 and price0 and price1
                price_native = quantity0 * (price1 - price0) if splittable else ZERO
                if not splittable and quantity0 > 0 and quantity1 > 0:
                    missing_price_symbols += 1
                account_price += price_native
                account_trade += delta_native - price_native
                symbols_attributed += 1

                name = (item1 or item0 or {}).get("name") or symbol
                currency = (item1 or item0 or {}).get("currency") or acc1.currency
                bucket = symbol_totals.setdefault(
                    symbol,
                    {
                        "symbol": symbol,
                        "name": name,
                        "market": market_of(symbol),
                        "currency": currency,
                        "base_change": ZERO,
                        "price_effect": ZERO,
                        "quantity0": ZERO,
                        "quantity1": ZERO,
                        "price_change_pct": None,
                        "exited": False,
                        "entered": False,
                        "missing_price": False,
                    },
                )
                bucket["base_change"] += rate0 * delta_native
                bucket["price_effect"] += rate0 * price_native
                bucket["quantity0"] += quantity0
                bucket["quantity1"] += quantity1
                if splittable and bucket["price_change_pct"] is None:
                    bucket["price_change_pct"] = (price1 / price0 - 1) * 100
                elif not splittable and quantity0 > 0 and quantity1 > 0:
                    bucket["missing_price"] = True
                if quantity0 > 0 and quantity1 == 0:
                    bucket["exited"] = True
                if quantity0 == 0 and quantity1 > 0:
                    bucket["entered"] = True

            price_effect += rate0 * account_price
            trade_effect += rate0 * account_trade
            cash_effect += rate0 * (cash1 - cash0)
            fx_effect += (rate1 - rate0) * nav1_native
            attributed_accounts += 1

        if only_one_side:
            warnings.append(
                f"{len(only_one_side)} 个账户只在起止快照之一出现（期间新增或移除），已计入残差"
            )
        if missing_price_symbols:
            warnings.append(
                f"{missing_price_symbols} 个持仓在起止快照中缺价，价格贡献按 0 计、全额计入换手项"
            )

        residual = nav_change - (price_effect + trade_effect + cash_effect + fx_effect)
        if abs(residual) > IDENTITY_TOLERANCE:
            warnings.append(
                f"存在未解释差额 {fmt_money(residual)}，通常来自估值不完整账户或四舍五入"
            )

        observed_return = None
        observed_return_pct = None
        if external_net_flow is None:
            warnings.append("期末快照未提供外部净流入，观察收益未剔除出入金，不能直接当作收益")
        else:
            observed_return = nav_change - external_net_flow
            if start_nav > 0:
                observed_return_pct = observed_return / start_nav * 100

        contributions: list[AttributionContribution] = []
        for item in symbol_totals.values():
            note = None
            if item["exited"]:
                note = "期间清仓，退出价不可知，差额计入换手项"
            elif item["entered"]:
                note = "期间新建仓，无期初价格，差额计入换手项"
            elif item["missing_price"]:
                note = "起止价格不完整，价格贡献按 0 计"
            contributions.append(
                AttributionContribution(
                    symbol=item["symbol"],
                    name=item["name"],
                    market=item["market"],
                    currency=item["currency"],
                    base_change=fmt_money(item["base_change"]),
                    price_effect=fmt_money(item["price_effect"]),
                    trade_effect=fmt_money(item["base_change"] - item["price_effect"]),
                    weight_pct=(
                        fmt_pct(item["base_change"] / start_nav * 100) if start_nav > 0 else None
                    ),
                    price_change_pct=(
                        fmt_pct(item["price_change_pct"])
                        if item["price_change_pct"] is not None
                        else None
                    ),
                    start_quantity=fmt_money(item["quantity0"]),
                    end_quantity=fmt_money(item["quantity1"]),
                    still_held=item["quantity1"] > 0,
                    note=note,
                )
            )
        contributions.sort(key=lambda row: abs(Decimal(row.base_change)), reverse=True)

        base.status = "ok"
        flow_text = fmt_money(external_net_flow) if external_net_flow is not None else None
        observed_text = fmt_money(observed_return) if observed_return is not None else None
        observed_pct_text = (
            fmt_pct(observed_return_pct) if observed_return_pct is not None else None
        )
        base.window = AttributionWindow(
            start_snapshot_id=start.id,
            start_generated_at=start.generated_at,
            end_snapshot_id=end.id,
            end_generated_at=end.generated_at,
            start_nav=fmt_money(start_nav),
            end_nav=fmt_money(end_nav),
            nav_change=fmt_money(nav_change),
            external_net_flow=flow_text,
            observed_return=observed_text,
            observed_return_pct=observed_pct_text,
        )
        base.breakdown = AttributionBreakdown(
            price_effect=fmt_money(price_effect),
            trade_effect=fmt_money(trade_effect),
            cash_effect=fmt_money(cash_effect),
            fx_effect=fmt_money(fx_effect),
            residual=fmt_money(residual),
        )
        base.contributions = contributions
        base.coverage = AttributionCoverage(
            accounts_total=len({*accounts_start, *accounts_end}),
            accounts_attributed=attributed_accounts,
            symbols_total=symbols_total,
            symbols_attributed=symbols_attributed,
            missing_price_symbols=missing_price_symbols,
        )
        base.warnings = warnings
    return base


async def get_attribution(
    session: AsyncSession,
    base_currency: Currency = "CNY",
    snapshot_limit: int = 60,
) -> AttributionResponse:
    """挑选最近一对「系统认定可比较」的冻结快照，再做归因。"""
    limit = max(2, min(snapshot_limit, 100))
    payloads = await snapshots.list_snapshot_payloads(session, base_currency, limit)
    index = {item.id: item for item in payloads}

    for item in payloads:
        if item.comparison.status != "COMPARABLE" or not item.comparison.previous_snapshot_id:
            continue
        previous = index.get(item.comparison.previous_snapshot_id)
        if previous is None:
            try:
                previous = await snapshots.get_snapshot(
                    session, item.comparison.previous_snapshot_id
                )
            except AppError:  # 上一条快照已被清理，继续向前找
                continue
        return compute_attribution(previous, item)

    return AttributionResponse(
        base_currency=base_currency,
        checked_at=datetime.now(UTC),
        status="unavailable",
        reason=(
            f"最近 {len(payloads)} 个冻结快照中没有「可比较」的一对，"
            "无法做区间归因；至少需要两个估值完整且账本未被改写的快照"
        ),
        warnings=["归因依赖冻结快照的 comparison 状态，不猜测、不跨不可比快照强行配对。"],
    )
