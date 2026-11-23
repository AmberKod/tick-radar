from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal, localcontext

UNIT = Decimal("0.00000001")
MAXIMUM = Decimal("999999999999999999999999.99999999")
ZERO = Decimal(0)


class ReplayError(ValueError):
    pass


def money(value):
    if not value.is_finite() or value.copy_abs() > MAXIMUM:
        raise ReplayError("金额超出存储范围")
    with localcontext() as context:
        context.prec = 80
        result = value.quantize(UNIT, rounding=ROUND_HALF_EVEN)
        if result.copy_abs() > MAXIMUM:
            raise ReplayError("金额超出存储范围")
        return result.copy_abs() if result == 0 else result


def formatted(value):
    with localcontext() as context:
        context.prec = 80
        return format(money(value), ".8f")


@dataclass
class Fact:
    kind: str
    security_id: str | None = None
    quantity: Decimal = ZERO
    price: Decimal = ZERO
    amount: Decimal = ZERO
    fee: Decimal = ZERO
    tax: Decimal = ZERO
    split_new_shares: int | None = None
    split_old_shares: int | None = None
    split_quantity_step: Decimal | None = None


@dataclass
class Position:
    quantity: Decimal = ZERO
    total_cost: Decimal = ZERO
    realized_pnl: Decimal = ZERO
    dividend_income: Decimal = ZERO

    @property
    def average_cost(self):
        with localcontext() as context:
            context.prec = 80
            return money(self.total_cost / self.quantity) if self.quantity else ZERO


@dataclass
class Result:
    cash_balance: Decimal = ZERO
    realized_pnl: Decimal = ZERO
    dividend_income: Decimal = ZERO
    standalone_fees: Decimal = ZERO
    external_net_flow: Decimal = ZERO
    internal_net_flow: Decimal = ZERO
    positions: dict[str, Position] = field(default_factory=dict)

    @property
    def total_cost(self):
        with localcontext() as context:
            context.prec = 80
            return money(sum((p.total_cost for p in self.positions.values()), ZERO))


def split_quantity(fact, quantity):
    """按最小股份单位做整数除法；禁止零股舍入及虚构现金补偿。"""
    new, old, step = fact.split_new_shares, fact.split_old_shares, fact.split_quantity_step
    if (
        not fact.security_id
        or type(new) is not int
        or type(old) is not int
        or not 1 <= new <= 999999999
        or not 1 <= old <= 999999999
        or new == old
        or step not in (Decimal(1), UNIT)
        or any(getattr(fact, key) != ZERO for key in ("quantity", "price", "amount", "fee", "tax"))
    ):
        raise ReplayError("拆并股比例、精度或零现金字段无效")
    if quantity <= 0:
        raise ReplayError("拆并股发生时必须有有效持仓")
    with localcontext() as context:
        context.prec = 80
        units = quantity / UNIT
        if units != units.to_integral_value():
            raise ReplayError("原持仓超过八位数量精度")
        new_units, remainder = divmod(int(units) * new, old)
        if remainder or new_units % int(step / UNIT):
            raise ReplayError("拆并股产生不可精确表示的零股，需先核实实际股份及补偿处理")
        return Decimal(new_units) * UNIT


def amounts(fact):
    if fact.kind == "SPLIT":
        return ZERO, ZERO
    with localcontext() as context:
        context.prec = 80
        gross = money(fact.quantity * fact.price) if fact.kind in {"BUY", "SELL"} else fact.amount
        if fact.kind == "BUY":
            cash = -(gross + fact.fee + fact.tax)
        elif fact.kind in {"SELL", "DIVIDEND"}:
            cash = gross - fact.fee - fact.tax
        elif fact.kind == "TRANSFER_OUT":
            cash = -(gross + fact.fee)
        elif fact.kind in {"WITHDRAWAL", "FEE"}:
            cash = -gross
        else:
            cash = gross
        return money(gross), money(cash)


def replay(facts):
    result = Result()
    with localcontext() as context:
        context.prec = 80
        for fact in facts:
            gross, cash = amounts(fact)
            position = (
                result.positions.setdefault(fact.security_id, Position())
                if fact.security_id
                else None
            )
            if fact.kind == "SPLIT":
                quantity = position.quantity if position is not None else ZERO
                quantity = split_quantity(fact, quantity)
                position.quantity = quantity
            elif fact.kind == "BUY":
                position.quantity += fact.quantity
                position.total_cost = money(position.total_cost - cash)
            elif fact.kind == "SELL":
                if fact.quantity > position.quantity:
                    raise ReplayError("卖出数量超过持仓")
                removed = (
                    position.total_cost
                    if fact.quantity == position.quantity
                    else money(position.total_cost * fact.quantity / position.quantity)
                )
                position.quantity -= fact.quantity
                position.total_cost = money(position.total_cost - removed)
                profit = money(cash - removed)
                position.realized_pnl = money(position.realized_pnl + profit)
                result.realized_pnl = money(result.realized_pnl + profit)
            elif fact.kind == "DIVIDEND":
                position.dividend_income = money(position.dividend_income + cash)
                result.dividend_income = money(result.dividend_income + cash)
            elif fact.kind == "FEE":
                result.standalone_fees = money(result.standalone_fees + gross)
            elif fact.kind in {"TRANSFER_OUT", "TRANSFER_IN"}:
                principal = -gross if fact.kind == "TRANSFER_OUT" else gross
                result.internal_net_flow = money(result.internal_net_flow + principal)
                if fact.kind == "TRANSFER_OUT":
                    result.standalone_fees = money(result.standalone_fees + fact.fee)
            elif fact.kind in {"DEPOSIT", "WITHDRAWAL"}:
                result.external_net_flow = money(result.external_net_flow + cash)
            result.cash_balance = money(result.cash_balance + cash)
            if result.cash_balance < 0:
                raise ReplayError("现金余额不足")
            if position is not None:
                if position.quantity > Decimal("9999999999999999.99999999"):
                    raise ReplayError("累计持仓数量超出16位整数及8位小数范围")
                money(position.quantity)
                # 写入前验证后续摘要必需的均价，避免并股后形成不可读取状态。
                money(position.average_cost)
            money(result.total_cost)
    return result
