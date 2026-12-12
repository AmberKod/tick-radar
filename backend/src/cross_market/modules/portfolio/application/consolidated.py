"""跨账户观察估值：统一批次、共享报价快照，不修改账本或成交汇率。"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal, DecimalException, localcontext

from cross_market.modules.market_data.application.schemas import QuotesResponse
from cross_market.modules.portfolio.application import accounts, fx, summary
from cross_market.modules.portfolio.application.consolidated_schemas import (
    ConsolidatedAccountValuation,
    ConsolidatedValuationResponse,
)
from cross_market.modules.portfolio.application.schemas import PortfolioSummary
from cross_market.modules.portfolio.application.valuation import money, value_summary
from cross_market.modules.portfolio.domain.fx import fx_cross_rate
from cross_market.shared.exceptions import AppError

CURRENCIES = {"CNY", "HKD", "USD"}
ZERO = "0.00000000"


def convert_money(amount, source, target, rates):
    """原始 EUR 比率直接折算，最后一次舍入；展示汇率不参与计算。"""
    if source not in CURRENCIES or target not in CURRENCIES:
        raise ValueError("不支持的估值币种")
    with localcontext() as context:
        context.prec = 80
        value = Decimal(amount)
        if not value.is_finite():
            raise ValueError("金额必须有限")
        if source == target:
            return money(value)
        numerator, denominator = Decimal(rates[target]), Decimal(rates[source])
        if not all(rate.is_finite() and rate > 0 for rate in (numerator, denominator)):
            raise ValueError("汇率必须为有限正数")
        return money(value * numerator / denominator)


def usable_rates(response, checked_at):
    batch = response.batch
    if batch is None or response.status != "REFERENCE":
        return None
    if not 0 <= (checked_at.date() - batch.reference_date).days <= 7:
        return None
    if batch.fetched_at > checked_at + timedelta(seconds=5):
        return None
    try:
        if batch.pivot_currency != "EUR" or set(batch.eur_rates) != CURRENCIES:
            return None
        for value in batch.eur_rates.values():
            rate = Decimal(value)
            if not rate.is_finite() or not Decimal("1e-12") <= rate <= Decimal("1e6"):
                return None
    except (DecimalException, TypeError, ValueError):
        return None
    return batch.eur_rates


async def value_portfolio(
    session,
    quote_service,
    base_currency="CNY",
    *,
    native_summaries=None,
    checked_at=None,
    supplied_snapshot=None,
):
    """统一估值。

    默认按当前账本与当前报价估值；历史补录会传入**已按目标日期重放**的账户摘要、
    历史收盘价快照与结算时点，其余口径（完整性、换算、逐账户明细）完全复用。
    """
    if base_currency not in CURRENCIES:
        raise AppError(422, "BASE_CURRENCY_INVALID", "估值币种须为 CNY、HKD 或 USD")
    # 所有账本查询使用同一请求事务；MySQL REPEATABLE READ 保持双端划转一致。
    owners = (await accounts.list_accounts(session))["items"]
    native = (
        list(native_summaries)
        if native_summaries is not None
        else [
            PortfolioSummary.model_validate(await summary.summary(session, owner.id))
            for owner in owners
        ]
    )
    reference = await fx.latest(session)
    symbols = list(
        dict.fromkeys(
            position.symbol
            for item in native
            for position in item.positions
            if Decimal(position.quantity) > 0
        )
    )
    covered_symbols = symbols[:50]
    warnings = ["仅供当前时点观察估值；各市场报价异步、延迟未知，日参考汇率非成交汇率"]
    if len(symbols) > 50:
        warnings.append("组合超出50个去重标的快照覆盖上限，未覆盖持仓不计完整总额")
    quotes = []
    if supplied_snapshot is not None:
        quotes = [item for item in supplied_snapshot.quotes if item.symbol in covered_symbols]
    elif covered_symbols:
        try:
            snapshot = await quote_service.snapshot(covered_symbols)
            quotes = [item for item in snapshot.quotes if item.symbol in covered_symbols]
        except Exception:
            warnings.append("报价缓存暂不可用；原币现金仍可查看，持仓估值缺失")
    checked_at = checked_at or datetime.now(UTC)
    snapshot = QuotesResponse(quotes=quotes, checked_at=checked_at)
    reference.checked_at = checked_at
    if reference.batch is not None:
        reference.age_days = (checked_at.date() - reference.batch.reference_date).days
        if reference.age_days > 7:
            reference.status = "STALE"
    rates = usable_rates(reference, checked_at)
    rows = []
    try:
        with localcontext() as context:
            context.prec = 80
            known_cash, known_market = Decimal(0), Decimal(0)
            for item in native:
                valued = await value_summary(
                    item,
                    quote_service,
                    supplied_snapshot=snapshot,
                    checked_at=checked_at,
                    covered_symbols=covered_symbols,
                )
                owner = item.account
                row_warnings = list(valued.warnings)
                identity = owner.currency == base_currency
                available = identity or rates is not None
                status = (
                    "IDENTITY"
                    if identity
                    else (
                        "REFERENCE"
                        if rates is not None
                        else ("STALE" if reference.status == "STALE" else "UNAVAILABLE")
                    )
                )
                # 无外币敞口的空账户不需要汇率，但仍如实披露来源不可用。
                empty = Decimal(valued.cash_balance) == 0 and valued.total_positions == 0
                base_cash = base_known_market = base_market = base_nav = None
                rate = None
                if available:
                    source_rates = rates or {}
                    rate = fx_cross_rate(source_rates, owner.currency, base_currency)
                    base_cash = convert_money(
                        valued.cash_balance, owner.currency, base_currency, source_rates
                    )
                    base_known_market = convert_money(
                        valued.known_market_value, owner.currency, base_currency, source_rates
                    )
                    if valued.complete:
                        # 与现金/市值展示分项相加，避免总额出现一分量化单位差异。
                        base_market = base_known_market
                        base_nav = money(Decimal(base_cash) + Decimal(base_market))
                elif empty:
                    base_cash = base_known_market = base_market = base_nav = ZERO
                else:
                    row_warnings.append("缺少7个UTC自然日内有效日参考汇率，保留原币金额")
                if base_cash is not None:
                    known_cash += Decimal(base_cash)
                if base_known_market is not None:
                    known_market += Decimal(base_known_market)
                rows.append(
                    ConsolidatedAccountValuation(
                        account_id=owner.id,
                        name=owner.name,
                        is_active=owner.is_active,
                        currency=owner.currency,
                        cash_balance=valued.cash_balance,
                        known_market_value=valued.known_market_value,
                        market_value=valued.market_value,
                        net_asset_value=valued.net_asset_value,
                        base_cash_balance=base_cash,
                        base_known_market_value=base_known_market,
                        base_market_value=base_market,
                        base_net_asset_value=base_nav,
                        fx_rate_to_base=rate,
                        fx_status=status,
                        complete=valued.complete and (available or empty),
                        valued_positions=valued.valued_positions,
                        total_positions=valued.total_positions,
                        positions=valued.positions,
                        warnings=list(dict.fromkeys(row_warnings)),
                    )
                )
            complete = all(row.complete for row in rows)
            if not complete:
                warnings.append("存在未覆盖账户或持仓；已知小计不是组合总资产")
            return ConsolidatedValuationResponse(
                base_currency=base_currency,
                checked_at=checked_at,
                complete=complete,
                known_cash_balance=money(known_cash),
                known_market_value=money(known_market),
                known_net_asset_value=money(known_cash + known_market),
                cash_balance=money(known_cash) if complete else None,
                market_value=money(known_market) if complete else None,
                net_asset_value=money(known_cash + known_market) if complete else None,
                total_accounts=len(rows),
                valued_accounts=sum(row.complete for row in rows),
                fx=reference,
                accounts=rows,
                warnings=warnings,
            )
    except (DecimalException, ValueError, KeyError, TypeError):
        raise AppError(
            503, "VALUATION_INVALID_DATA", "估值数据暂不可核验，请检查账本与汇率批次"
        ) from None
