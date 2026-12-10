from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from cross_market.modules.securities.application.schemas import (
    ASSET_CLASS_BY_TYPE,
    SecurityDTO,
    SecurityPage,
)
from cross_market.modules.securities.infrastructure.models import Security
from cross_market.shared.exceptions import AppError

# CX 标的价格以美元数值表示，保证金/结算资产另存 settle_asset=USDT；
# 三法币映射保持原样，不改变任何既有证券的币种。
CURRENCY_BY_MARKET = {"CN": "CNY", "HK": "HKD", "US": "USD", "CX": "USD"}


def venue_symbol_of(symbol: str) -> str | None:
    """从 CX 四段式 symbol 取平台原始符号，其余市场返回 None。"""
    parts = symbol.split(":")
    return parts[3] if len(parts) == 4 and parts[0] == "CX" else None


async def get_security(session: AsyncSession, security_id: str) -> SecurityDTO:
    security = await session.scalar(select(Security).where(Security.id == security_id))
    if security is None:
        raise AppError(404, "SECURITY_NOT_FOUND", "证券不存在")
    return SecurityDTO.model_validate(security)


async def get_securities(session: AsyncSession, ids: list[str]) -> dict[str, SecurityDTO]:
    rows = await session.scalars(select(Security).where(Security.id.in_(ids)))
    return {row.id: SecurityDTO.model_validate(row) for row in rows}


async def get_securities_by_symbols(
    session: AsyncSession, symbols: list[str]
) -> dict[str, SecurityDTO]:
    """按 symbol 批量取证券（symbol 升序），供其它模块做「代码 → 证券」解析。

    与 `list_security_symbols` 同一原则：其它模块不要自己拼 `select(Security)`，
    否则一旦表结构或筛选口径变化，越层依赖会散落在各个模块里。
    `symbols=[]` 直接返回空字典，不退化成全表查询。
    """
    if not symbols:
        return {}
    rows = await session.scalars(
        select(Security).where(Security.symbol.in_(symbols)).order_by(Security.symbol)
    )
    return {row.symbol: SecurityDTO.model_validate(row) for row in rows}


async def create_security(session, body):
    market = body.symbol.split(":")[0]
    is_exchange = market == "CX"
    row = Security(
        **body.model_dump(),
        market=market,
        currency=CURRENCY_BY_MARKET[market],
        asset_class=ASSET_CLASS_BY_TYPE[body.security_type],
        venue_symbol=venue_symbol_of(body.symbol),
        settle_asset="USDT" if is_exchange else None,
        source="EXCHANGE_MANUAL" if is_exchange else "MANUAL",
    )
    session.add(row)
    await session.flush()
    return SecurityDTO.model_validate(row)


async def create_from_quote(session, body, quote_service):
    from cross_market.modules.market_data.application.symbols import resolve_exchange

    if body.symbol.split(":")[0] == "CX":
        raise AppError(422, "EXCHANGE_MANUAL_ONLY", "加密平台标的须显式登记，不走公开报价查询")
    response = await quote_service.get_quotes([body.symbol], refresh=True)
    quote = response.quotes[0]
    if not quote.name or not quote.price or not quote.provider_symbol or quote.error:
        raise AppError(422, "QUOTE_LOOKUP_FAILED", "无法验证该证券的公开报价")
    exchange = resolve_exchange(body.symbol, body.exchange)
    if quote.provider_exchange is not None and quote.provider_exchange != exchange:
        raise AppError(422, "QUOTE_EXCHANGE_MISMATCH", "供应商报价交易所与所选交易所不匹配")
    existing = await session.scalar(select(Security).where(Security.symbol == body.symbol))
    if existing is not None:
        if existing.exchange != exchange or existing.security_type != body.security_type:
            raise AppError(409, "SECURITY_IDENTITY_CONFLICT", "已有证券的交易所或类型与请求不一致")
        return SecurityDTO.model_validate(existing)
    row = Security(
        symbol=body.symbol,
        exchange=exchange,
        security_type=body.security_type,
        market=quote.market,
        currency=quote.currency,
        name=quote.name,
        asset_class="EQUITY",
        venue_symbol=None,
        underlying_symbol=None,
        settle_asset=None,
        source="TENCENT_LOOKUP",
    )
    session.add(row)
    await session.flush()
    return SecurityDTO.model_validate(row)


async def list_securities(session, *, q="", market=None, asset_class=None, page=1, page_size=20):
    statement = select(Security)
    if market is not None:
        statement = statement.where(Security.market == market)
    if asset_class is not None:
        statement = statement.where(Security.asset_class == asset_class)
    if q.strip():
        statement = statement.where(
            or_(
                Security.symbol.contains(q.strip().upper(), autoescape=True),
                Security.name.contains(q.strip(), autoescape=True),
            )
        )
    total = await session.scalar(select(func.count()).select_from(statement.subquery()))
    rows = await session.scalars(
        statement.order_by(Security.symbol).offset((page - 1) * page_size).limit(page_size)
    )
    return SecurityPage(
        items=[SecurityDTO.model_validate(row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


async def list_security_symbols(
    session,
    *,
    market: str | None = None,
    status: str | None = None,
    asset_class: str | None = None,
    security_type: str | None = None,
    ids: list[str] | None = None,
    limit: int | None = None,
) -> list[str]:
    """按条件列 symbol（升序），供采集目标等内部编排使用；不分页、不返回其它字段。

    这是「哪些标的属于这个筛选口径」的唯一出口：Worker 与其它模块不要自己拼
    `select(Security)`。`ids=[]` 表示限定到空集合，直接返回空列表，不退化成全表查询。
    """
    if ids is not None and not ids:
        return []
    statement = select(Security.symbol)
    if ids is not None:
        statement = statement.where(Security.id.in_(ids))
    if market is not None:
        statement = statement.where(Security.market == market)
    if status is not None:
        statement = statement.where(Security.status == status)
    if asset_class is not None:
        statement = statement.where(Security.asset_class == asset_class)
    if security_type is not None:
        statement = statement.where(Security.security_type == security_type)
    statement = statement.order_by(Security.symbol)
    if limit is not None:
        statement = statement.limit(limit)
    return list(await session.scalars(statement))


async def update_security(session, security_id, body):
    await get_security(session, security_id)
    row = await session.get(Security, security_id)
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(row, key, value)
    await session.flush()
    return SecurityDTO.model_validate(row)
