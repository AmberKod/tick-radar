from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select

from cross_market.modules.portfolio.application.accounts import account
from cross_market.modules.portfolio.application.replay import calculate, entries
from cross_market.modules.portfolio.application.schemas import PortfolioAccount, PortfolioPosition
from cross_market.modules.portfolio.domain.replay import formatted
from cross_market.modules.portfolio.infrastructure.models import PositionProjection
from cross_market.modules.securities.application.service import get_securities


async def summary(session, account_id):
    owner = await account(session, account_id)
    rows = await entries(session, account_id)
    result = calculate(rows)
    securities = await get_securities(session, list(result.positions))
    positions = []
    for security_id, position in sorted(result.positions.items()):
        security = securities[security_id]
        positions.append(
            PortfolioPosition(
                security_id=security_id,
                symbol=security.symbol,
                name=security.name,
                currency=security.currency,
                **{
                    key: formatted(getattr(position, key))
                    for key in (
                        "quantity",
                        "total_cost",
                        "average_cost",
                        "realized_pnl",
                        "dividend_income",
                    )
                },
            )
        )
    return {
        "account": PortfolioAccount.model_validate(owner),
        **{
            key: formatted(getattr(result, key))
            for key in (
                "cash_balance",
                "total_cost",
                "realized_pnl",
                "dividend_income",
                "standalone_fees",
                "external_net_flow",
                "internal_net_flow",
            )
        },
        "positions": positions,
        "entry_count": len(rows),
        "checked_at": datetime.now(UTC),
    }


async def position_basis(session, account_id, security_id):
    """返回账户内单一证券的当前数量与总成本；无持仓或已清仓返回 None。"""
    row = await session.scalar(
        select(PositionProjection).where(
            PositionProjection.account_id == account_id,
            PositionProjection.security_id == security_id,
        )
    )
    if row is None or Decimal(row.quantity) <= 0:
        return None
    return Decimal(row.quantity), Decimal(row.total_cost)


async def list_quote_targets(session, limit=50):
    if not 1 <= limit <= 50:
        raise ValueError("报价目标数量必须在1至50之间")
    rows = [row for row in await session.scalars(select(PositionProjection))
            if Decimal(row.quantity) > 0]
    rows.sort(key=lambda row: (row.security_id, row.account_id))
    securities = await get_securities(session, list({row.security_id for row in rows}))
    return list(
        dict.fromkeys(
            securities[row.security_id].symbol for row in rows if row.security_id in securities
        )
    )[:limit]


async def list_all_positions(session, limit: int = 100) -> list[dict]:
    """只读汇总所有账户当前非零持仓（按证券合并数量与总成本），供趋势播报等跨模块应用使用。"""
    rows = [
        row
        for row in await session.scalars(select(PositionProjection))
        if Decimal(row.quantity) > 0
    ]
    if not rows:
        return []
    securities = await get_securities(session, list({row.security_id for row in rows}))
    merged: dict[str, dict] = {}
    for row in rows:
        sec = securities.get(row.security_id)
        if sec is None:
            continue
        qty = Decimal(row.quantity)
        cost = Decimal(row.total_cost)
        item = merged.get(sec.symbol)
        if item is None:
            merged[sec.symbol] = {
                "symbol": sec.symbol,
                "name": sec.name,
                "currency": sec.currency,
                "quantity": qty,
                "total_cost": cost,
            }
        else:
            item["quantity"] += qty
            item["total_cost"] += cost
    result: list[dict] = []
    for symbol in sorted(merged):
        item = merged[symbol]
        avg = item["total_cost"] / item["quantity"] if item["quantity"] > 0 else Decimal(0)
        result.append(
            {
                "symbol": symbol,
                "name": item["name"],
                "currency": item["currency"],
                "quantity": formatted(item["quantity"]),
                "total_cost": formatted(item["total_cost"]),
                "average_cost": formatted(avg),
            }
        )
    return result[:limit]
