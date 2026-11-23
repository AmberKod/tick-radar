"""组合日终就绪观察：先冻结同一事务的历史原币事实，再有界核对历史来源。"""

import asyncio
import json
from collections import defaultdict
from datetime import UTC, datetime
from decimal import DecimalException
from hashlib import sha256
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from cross_market.modules.market_data.application.symbols import resolve_exchange
from cross_market.modules.portfolio.application.as_of import MIN_CUTOFF, _event
from cross_market.modules.portfolio.application.close_preview import preview_close
from cross_market.modules.portfolio.application.close_schemas import ClosePreviewRequest
from cross_market.modules.portfolio.application.portfolio_close_schemas import (
    PortfolioCloseAccount,
    PortfolioCloseBlocker,
    PortfolioCloseFx,
    PortfolioClosePosition,
    PortfolioCloseResponse,
    PortfolioCloseSecurity,
)
from cross_market.modules.portfolio.application.schemas import PortfolioAccount, utc
from cross_market.modules.portfolio.application.snapshots import _flow_batch
from cross_market.modules.portfolio.domain.as_of import AsOfAuditError, select_records
from cross_market.modules.portfolio.domain.replay import ReplayError, formatted
from cross_market.modules.portfolio.infrastructure.models import Account, Entry
from cross_market.modules.securities.application.service import get_securities
from cross_market.shared.exceptions import AppError

ACCOUNT_LIMIT = 100
ENTRY_LIMIT = 20000
SECURITY_LIMIT = 10
SOURCE_BUDGET_SECONDS = 18
ZONES = {"CN": "Asia/Shanghai", "HK": "Asia/Hong_Kong", "US": "America/New_York"}
WARNINGS = [
    "只读组合预检，不计算历史净资产、不写入价格或日终快照。",
    "全账户使用同一UTC业务截止；会话日期取该时点的市场当地日期，收市晚于截止则阻塞。",
    "RECORDED仅约束账本及已归档汇率的知悉窗口；历史价格按当前来源查询，非当时已知数据。",
    "账户名称、证券名称、交易所与启停状态均采用当前元资料；停用账户仍纳入。",
    "手工拆并股不认证公司行为完整性；休市沿用价可能与变更后的股份口径不一致。",
    "最多100账户、20000条账本事实、10个去重证券；历史来源核对总预算18秒。",
]
PERMANENT_BLOCKERS = (
    ("PRICE_FINALITY_UNVERIFIED", "来源最终收盘确认尚未完成"),
    ("PRICE_STORAGE_PERMISSION_UNVERIFIED", "历史价格长期存储许可尚未核实"),
    ("CORPORATE_ACTIONS_UNVERIFIED", "公司行为完整性与股份/价格口径尚未认证"),
    ("FORMAL_CLOSE_ACCOUNTING_UNIMPLEMENTED", "正式日终核算及自动快照尚未开放"),
)


async def _ledger(session, body, checked_at):
    try:
        cutoff = utc(body.cutoff)
        known_at = checked_at if body.view == "RESTATED" else utc(body.known_at or cutoff)
    except OverflowError as error:
        raise AppError(422, "VALIDATION_ERROR", "时间超出UTC可表示范围") from error
    if not MIN_CUTOFF <= cutoff <= known_at <= checked_at:
        raise AppError(422, "VALIDATION_ERROR", "时间须满足1900年起点≤业务截止≤知悉截止≤当前时间")
    # 第一次普通SELECT建立MySQL REPEATABLE READ视图；后续账本和FX沿用它。
    total = await session.scalar(select(func.count()).select_from(Account))
    owners = list(
        await session.scalars(
            select(Account)
            .where(Account.created_at <= known_at.replace(tzinfo=None))
            .order_by(Account.created_at, Account.id)
            .limit(ACCOUNT_LIMIT + 1)
        )
    )
    if len(owners) > ACCOUNT_LIMIT:
        raise AppError(409, "PORTFOLIO_CLOSE_ACCOUNT_LIMIT", "组合预检最多100个已录入账户")
    rows = (
        list(
            await session.scalars(
                select(Entry)
                .where(Entry.account_id.in_([owner.id for owner in owners]))
                .order_by(Entry.account_id, Entry.sequence)
                .limit(ENTRY_LIMIT + 1)
            )
        )
        if owners
        else []
    )
    if len(rows) > ENTRY_LIMIT:
        raise AppError(409, "PORTFOLIO_CLOSE_LEDGER_LIMIT", "组合预检最多20000条含审计账本事实")
    grouped = defaultdict(list)
    for row in rows:
        grouped[row.account_id].append(row)
    accounts, blockers, required, security_ids = [], [], set(), set()
    for owner in owners:
        common = dict(account=PortfolioAccount.model_validate(owner))
        try:
            selected = select_records(
                (_event(row) for row in grouped[owner.id]),
                account_id=owner.id,
                cutoff=cutoff,
                known_at=known_at,
                view=body.view,
            )
            result = selected.result
            positions = [
                PortfolioClosePosition(
                    security_id=sid,
                    symbol="",
                    name="",
                    currency=owner.currency,
                    quantity=formatted(position.quantity),
                    total_cost=formatted(position.total_cost),
                )
                for sid, position in sorted(result.positions.items())
                if position.quantity > 0
            ]
            security_ids.update(position.security_id for position in positions)
            if (result.cash_balance != 0 or positions) and owner.currency != body.base_currency:
                required.add(owner.currency)
            included = set(selected.included_entry_ids)
            accounts.append(
                PortfolioCloseAccount(
                    **common,
                    status="REPLAYED",
                    cash_balance=formatted(result.cash_balance),
                    total_cost=formatted(result.total_cost),
                    positions=positions,
                    included_entry_count=len(included),
                    reversed_entry_count=len(selected.reversed_entry_ids),
                    excluded_late_entry_count=selected.excluded_late_entry_count,
                    recorded_split_count=sum(
                        row.id in included and row.kind == "SPLIT" for row in grouped[owner.id]
                    ),
                    audit_sha256=selected.audit_sha256,
                )
            )
        except (AsOfAuditError, ReplayError, DecimalException, ValueError, TypeError):
            accounts.append(
                PortfolioCloseAccount(
                    **common,
                    status="LEDGER_INVALID",
                    error_code="HISTORICAL_LEDGER_INVALID",
                    reason="历史账本审计或重放不成立，请到历史账本核对",
                )
            )
            blockers.append(
                PortfolioCloseBlocker(
                    code="HISTORICAL_LEDGER_INVALID",
                    account_id=owner.id,
                    reason="账户历史账本无法可靠重放，金额和持仓未计为零",
                )
            )
    metadata = await get_securities(session, sorted(security_ids)) if security_ids else {}
    for item in accounts:
        for position in item.positions:
            security = metadata.get(position.security_id)
            if security is not None:
                position.symbol, position.name = security.symbol, security.name
    batch = await _flow_batch(session, cutoff.date(), known_at) if required else None
    fx = PortfolioCloseFx(
        status="NOT_REQUIRED" if not required else "ARCHIVED_REFERENCE" if batch else "MISSING",
        required_currencies=sorted(required),
        batch=batch,
    )
    if required and batch is None:
        blockers.append(
            PortfolioCloseBlocker(
                code="FX_REFERENCE_MISSING",
                reason="缺少业务截止UTC日及之前7日内、知悉截止前已归档的有效参考汇率",
            )
        )
    return cutoff, known_at, accounts, metadata, security_ids, fx, blockers, total - len(owners)


async def _security_preview(security, cutoff, calendar, history):
    market = security.symbol.split(":")[0]
    resolve_exchange(security.symbol, security.exchange)
    if market not in ZONES:
        raise ValueError("证券市场无效")
    day = cutoff.astimezone(ZoneInfo(ZONES[market])).date()
    body = ClosePreviewRequest(
        symbol=security.symbol, exchange=security.exchange, valuation_date=day.isoformat()
    )
    return await preview_close(body, calendar, history, business_cutoff=cutoff)


async def preview_portfolio_close(session, body, calendar, history):
    checked_at = datetime.now(UTC)
    cutoff, known_at, accounts, metadata, ids, fx, blockers, excluded = await _ledger(
        session, body, checked_at
    )
    securities = []
    for sid in sorted(
        ids, key=lambda value: (metadata[value].symbol if value in metadata else "", value)
    ):
        security = metadata.get(sid)
        securities.append(
            PortfolioCloseSecurity(
                security_id=sid,
                symbol=security.symbol if security else "",
                exchange=security.exchange if security else "",
                currency=security.currency if security else "",
                status="IDENTITY_INVALID",
                reason="证券元资料缺失或与账户币种不匹配",
            )
        )
    valid = []
    currencies_by_security = defaultdict(set)
    for account in accounts:
        for position in account.positions:
            currencies_by_security[position.security_id].add(position.currency)
    for row in securities:
        security = metadata.get(row.security_id)
        if security is None or currencies_by_security[row.security_id] != {security.currency}:
            continue
        market_currency = {"CN": "CNY", "HK": "HKD", "US": "USD"}.get(
            security.symbol.split(":")[0]
        )
        if security.currency != market_currency:
            continue
        try:
            resolve_exchange(security.symbol, security.exchange)
        except ValueError:
            continue
        if len(valid) >= SECURITY_LIMIT:
            row.status, row.reason = "LIMIT_EXCEEDED", "超过10个去重证券核对上限"
        else:
            row.status, row.reason = "TIME_BUDGET_EXCEEDED", "来源核对预算已用尽或未完成"
            valid.append((row, security))
    # 当前历史服务有单一来源锁；串行核对避免同一组合自相竞争产生HISTORY_BUSY。
    semaphore = asyncio.Semaphore(1)

    async def check(row, security):
        async with semaphore:
            try:
                value = await _security_preview(security, cutoff, calendar, history)
                row.status, row.preview, row.reason = "CHECKED", value, None
            except (ValueError, AppError):
                row.status, row.reason = "IDENTITY_INVALID", "证券代码与当前交易所元资料无法核验"
            except Exception:
                row.status, row.reason = "IDENTITY_INVALID", "证券预检未能完成，请单独核对"

    try:
        async with asyncio.timeout(SOURCE_BUDGET_SECONDS):
            await asyncio.gather(*(check(row, security) for row, security in valid))
    except TimeoutError:
        pass
    for row in securities:
        if row.status != "CHECKED" or row.preview.status != "CLOSE_OBSERVED":
            blockers.append(
                PortfolioCloseBlocker(
                    code=row.preview.status if row.preview else row.status,
                    security_id=row.security_id,
                    reason=row.preview.reason if row.preview else row.reason,
                )
            )
    # 数据覆盖与正式许可分开；即使现金组合或全部观察到条目，正式门禁仍关闭。
    complete = not blockers
    blockers.extend(
        PortfolioCloseBlocker(code=code, reason=reason) for code, reason in PERMANENT_BLOCKERS
    )
    response = PortfolioCloseResponse(
        cutoff=cutoff,
        known_at=known_at,
        view=body.view,
        base_currency=body.base_currency,
        checked_at=checked_at,
        status="EMPTY" if not accounts else "DATA_OBSERVED" if complete else "INCOMPLETE",
        data_complete=complete,
        accounts=accounts,
        securities=securities,
        excluded_account_count=excluded,
        total_securities=len(securities),
        checked_securities=sum(row.status == "CHECKED" for row in securities),
        fx=fx,
        blockers=blockers,
        input_sha256="",
        warnings=WARNINGS,
    )
    evidence = response.model_dump(mode="json", exclude={"input_sha256"})
    response.input_sha256 = sha256(
        json.dumps(
            evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode()
    ).hexdigest()
    return response
