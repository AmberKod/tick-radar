"""期初存量建仓：一笔入金 + 逐标的按成本价买入，同一事务内全部写入。

口径：
1. 入金金额由系统反推（成本合计 + 费用合计 + 期初现金），用户不用自己加总；
2. 只能作为账户**第一笔事实**——否则重复点击会变成「再入一次金、再买一遍」；
3. 每笔子流水用 `uuid5(request_id, 序号)` 派生请求ID，整批重放命中同一批事实；
4. 任一标的校验失败整批回滚，不留半批事实（依赖请求级事务，不另开保存点）。
"""

from decimal import Decimal
from uuid import UUID, uuid5

from sqlalchemy import func, select

from cross_market.modules.portfolio.application.accounts import account
from cross_market.modules.portfolio.application.ledger import create_entry
from cross_market.modules.portfolio.application.opening_schemas import (
    OpeningPositionResult,
    PortfolioOpeningCreate,
    PortfolioOpeningResult,
)
from cross_market.modules.portfolio.application.schemas import PortfolioEntryCreate
from cross_market.modules.portfolio.domain.replay import money
from cross_market.modules.portfolio.infrastructure.models import Entry
from cross_market.modules.securities.application.service import get_securities
from cross_market.shared.exceptions import AppError

OPENING_NOTE = "期初存量建仓：成本价按用户填写的对账单录入"


def _request_id(batch: str, index: int) -> str:
    """0 号为入金，1..n 为各标的买入；序号固定，重放必然命中同一批事实。"""
    return str(uuid5(UUID(batch), f"opening:{index}"))


def _text(value: Decimal) -> str:
    return format(value, ".8f")


async def _check_positions(session, owner, body: PortfolioOpeningCreate):
    ids = [item.security_id for item in body.positions]
    securities = await get_securities(session, ids)
    missing = [security_id for security_id in ids if security_id not in securities]
    if missing:
        raise AppError(404, "SECURITY_NOT_FOUND", "建仓清单中存在未登记的证券，请先登记")
    for item in body.positions:
        security = securities[item.security_id]
        if security.status != "ACTIVE":
            raise AppError(409, "SECURITY_INACTIVE", f"{security.symbol} 已停用，不能建仓")
        # CX 标的币种同为 USD，只比币种会误放行，必须按资产类别显式拒绝。
        if security.asset_class != "EQUITY":
            raise AppError(
                422, "ASSET_CLASS_NOT_LEDGER_ELIGIBLE", f"{security.symbol} 不可进入原币账本"
            )
        if security.currency != owner.currency:
            raise AppError(
                409,
                "CURRENCY_MISMATCH",
                f"{security.symbol} 币种为 {security.currency}，账户币种为 {owner.currency}",
            )
        quantity = Decimal(item.quantity)
        if security.market in {"CN", "HK"} and quantity != quantity.to_integral_value():
            raise AppError(422, "INVALID_QUANTITY", f"{security.symbol} 数量必须为整数股")
    return securities


async def create_opening(session, account_id: str, body: PortfolioOpeningCreate):
    owner = await account(session, account_id, lock=True)
    securities = await _check_positions(session, owner, body)
    deposit_id = _request_id(body.request_id, 0)
    replayed_row = await session.scalar(
        select(Entry).where(Entry.account_id == account_id, Entry.request_id == deposit_id)
    )
    if replayed_row is None:
        facts = await session.scalar(
            select(func.count()).select_from(Entry).where(Entry.account_id == account_id)
        )
        if facts:
            raise AppError(
                409,
                "OPENING_NOT_FIRST",
                "账户已有流水，期初建仓只能作为第一笔事实；追加持仓请逐笔录入或导入 CSV",
            )
    # 按账本重放同一 8 位 HALF_EVEN 逐笔舍入口径汇总成本，避免零现金多笔碎股建仓差 1e-8 透支。
    gross_amounts = [money(Decimal(item.quantity) * Decimal(item.price)) for item in body.positions]
    amounts = [
        gross + Decimal(item.fee) + Decimal(item.tax)
        for gross, item in zip(gross_amounts, body.positions, strict=True)
    ]
    # 按入库精度（8 位小数）判断，避免 1e-16 这种「算得出来但存成 0」的行混进账本。
    if any(Decimal(_text(amount)) <= 0 for amount in amounts):
        raise AppError(
            422,
            "OPENING_AMOUNT_TOO_SMALL",
            "存在四舍五入到8位小数后为0的建仓行，请检查数量与成本价",
        )
    cost_total = sum(gross_amounts, Decimal(0))
    fee_total = sum((Decimal(item.fee) + Decimal(item.tax) for item in body.positions), Decimal(0))
    cash = Decimal(body.cash)
    deposit_total = cost_total + fee_total + cash
    note = f"{OPENING_NOTE}；{body.note}" if body.note else OPENING_NOTE
    deposit = await create_entry(
        session,
        account_id,
        PortfolioEntryCreate(
            request_id=deposit_id,
            kind="DEPOSIT",
            occurred_at=body.occurred_at,
            amount=_text(deposit_total),
            note=note,
        ),
    )
    results: list[OpeningPositionResult] = []
    for index, item in enumerate(body.positions, start=1):
        entry = await create_entry(
            session,
            account_id,
            PortfolioEntryCreate(
                request_id=_request_id(body.request_id, index),
                kind="BUY",
                occurred_at=body.occurred_at,
                security_id=item.security_id,
                quantity=item.quantity,
                price=item.price,
                fee=item.fee,
                tax=item.tax,
                note=note,
            ),
        )
        security = securities[item.security_id]
        amount = (
            Decimal(item.quantity) * Decimal(item.price)
            + Decimal(item.fee)
            + Decimal(item.tax)
        )
        results.append(
            OpeningPositionResult(
                security_id=item.security_id,
                symbol=security.symbol,
                security_name=security.name,
                entry_id=entry.id,
                quantity=item.quantity,
                price=item.price,
                fee=item.fee,
                tax=item.tax,
                cost=_text(amount),
            )
        )
    return PortfolioOpeningResult(
        account_id=account_id,
        currency=owner.currency,
        replayed=replayed_row is not None,
        occurred_at=body.occurred_at,
        position_count=len(results),
        cost_total=_text(cost_total),
        fee_total=_text(fee_total),
        cash=_text(cash),
        deposit_total=_text(deposit_total),
        deposit=deposit,
        positions=results,
    )
