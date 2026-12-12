from datetime import UTC, datetime
from decimal import DecimalException

from cross_market.modules.portfolio.application.accounts import account
from cross_market.modules.portfolio.application.as_of_schemas import AsOfRequest, AsOfResponse
from cross_market.modules.portfolio.application.replay import entries, fact
from cross_market.modules.portfolio.application.schemas import (
    PortfolioAccount,
    PortfolioPosition,
    PortfolioSummary,
    utc,
)
from cross_market.modules.portfolio.domain.as_of import (
    AsOfAuditError,
    FrozenFactEvent,
    select_records,
)
from cross_market.modules.portfolio.domain.replay import ReplayError, formatted
from cross_market.modules.portfolio.infrastructure.models import Entry
from cross_market.modules.securities.application.service import get_securities
from cross_market.shared.exceptions import AppError

MIN_CUTOFF = datetime(1900, 1, 1, tzinfo=UTC)


def _event(row: Entry) -> FrozenFactEvent:
    return FrozenFactEvent(
        id=row.id,
        account_id=row.account_id,
        sequence=row.sequence,
        kind=row.kind,
        occurred_at=utc(row.occurred_at),
        created_at=utc(row.created_at),
        status=row.status,
        reversal_of_id=row.reversal_of_id,
        reversed_by_id=row.reversed_by_id,
        fact=fact(row),
    )


async def get_as_of(
    session, account_id: str, body: AsOfRequest, *, ignore_creation_time: bool = False
) -> AsOfResponse:
    now = datetime.now(UTC)
    try:
        cutoff = utc(body.cutoff)
        known_at = now if body.view == "RESTATED" else utc(body.known_at or cutoff)
    except OverflowError as error:
        raise AppError(422, "VALIDATION_ERROR", "时间超出 UTC 可表示范围") from error
    if not MIN_CUTOFF <= cutoff <= known_at <= now:
        raise AppError(
            422, "VALIDATION_ERROR", "时间须满足 1900 年起点 ≤ 业务截止 ≤ 知悉截止 ≤ 当前时间"
        )

    owner = await account(session, account_id)
    # 历史快照补录按账本事实重放：账户录入时间晚于估值时点，不代表当时账本里没有这些事实。
    if not ignore_creation_time and utc(owner.created_at) > known_at:
        raise AppError(409, "ACCOUNT_NOT_YET_RECORDED", "账户在知悉截止时尚未录入")
    try:
        rows = await entries(session, account_id)
        selection = select_records(
            (_event(row) for row in rows),
            account_id=account_id,
            cutoff=cutoff,
            known_at=known_at,
            view=body.view,
        )
        result = selection.result
        balances = {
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
        }
        positions = {
            security_id: {
                key: formatted(getattr(position, key))
                for key in (
                    "quantity",
                    "total_cost",
                    "average_cost",
                    "realized_pnl",
                    "dividend_income",
                )
            }
            for security_id, position in sorted(result.positions.items())
        }
    except AsOfAuditError as error:
        raise AppError(409, "AS_OF_AUDIT_INVALID", str(error)) from error
    except ReplayError as error:
        raise AppError(409, "AS_OF_REPLAY_INVALID", str(error)) from error
    except DecimalException as error:
        raise AppError(409, "AS_OF_REPLAY_INVALID", "流水含无效十进制数据") from error

    securities = await get_securities(session, list(positions)) if positions else {}
    warnings = [
        "历史原币账本不含历史市场价格、汇率或日终估值。",
        (
            "按系统录入时间重建，不能代表券商成交时已知的信息。"
            if body.view == "RECORDED"
            else "按最新冲正重述，可能使用业务截止之后录入的信息。"
        ),
        "账户名称、启停状态和证券名称采用当前元数据。",
    ]
    return AsOfResponse(
        account_id=account_id,
        cutoff=cutoff,
        known_at=known_at,
        view=body.view,
        summary=PortfolioSummary(
            account=PortfolioAccount.model_validate(owner),
            **balances,
            positions=[
                PortfolioPosition(
                    security_id=security_id,
                    symbol=securities[security_id].symbol,
                    name=securities[security_id].name,
                    currency=securities[security_id].currency,
                    **values,
                )
                for security_id, values in positions.items()
            ],
            entry_count=len(selection.included_entry_ids),
            checked_at=now,
        ),
        included_entry_ids=selection.included_entry_ids,
        reversed_entry_ids=selection.reversed_entry_ids,
        excluded_late_entry_count=selection.excluded_late_entry_count,
        audit_sha256=selection.audit_sha256,
        warnings=warnings,
    )
