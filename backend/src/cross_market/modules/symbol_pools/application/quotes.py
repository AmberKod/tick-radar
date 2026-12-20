"""标的池统一行情快照：把三类成员转成同一 PoolQuote，供规则评估与页面展示。"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from cross_market.modules.notifications.application.symbol_names import display_symbol
from cross_market.modules.symbol_pools.application.schemas import PoolQuoteDTO


@dataclass(slots=True)
class PoolQuote:
    item_key: str
    kind: str
    venue: str | None
    symbol: str
    display_name: str
    price: Decimal | None = None
    change_5m: Decimal | None = None
    change_1h: Decimal | None = None
    change_24h: Decimal | None = None
    change_7d: Decimal | None = None
    funding_rate: Decimal | None = None  # 百分比口径：0.01 表示 0.01%
    volume_24h: Decimal | None = None
    quality_status: str = "UNAVAILABLE"

    def as_dto(self) -> PoolQuoteDTO:
        def fmt(value: Decimal | None) -> str | None:
            return format(value, "f") if value is not None else None

        return PoolQuoteDTO(
            price=fmt(self.price),
            change_5m=fmt(self.change_5m),
            change_1h=fmt(self.change_1h),
            change_24h=fmt(self.change_24h),
            change_7d=fmt(self.change_7d),
            funding_rate=fmt(self.funding_rate),
            volume_24h=fmt(self.volume_24h),
            quality_status=self.quality_status,
        )


def _dec(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


async def _contract_quotes(
    members,
    *,
    exchange_trends_bitget,
    exchange_trends_binance,
    names: dict[str, str],
) -> dict[str, PoolQuote]:
    services = {
        "BITGET": exchange_trends_bitget,
        "BINANCE": exchange_trends_binance,
    }
    result: dict[str, PoolQuote] = {}
    by_venue: dict[str, list] = {}
    for member in members:
        by_venue.setdefault(member.venue or "", []).append(member)
    for venue, items in by_venue.items():
        service = services.get(venue)
        contracts: dict[str, object] = {}
        quality = "UNAVAILABLE"
        if service is not None:
            try:
                response = await service.get_trends(refresh=False)
                quality = getattr(response, "quality_status", "UNKNOWN") or "UNKNOWN"
                for contract in getattr(response, "contracts", []) or []:
                    contracts[contract.symbol] = contract
            except Exception:  # noqa: BLE001 - 行情源失败时该 venue 全部按不可用处理
                contracts = {}
        for member in items:
            contract = contracts.get(member.symbol)
            base = PoolQuote(
                item_key=member.item_key,
                kind=member.kind,
                venue=venue,
                symbol=member.symbol,
                display_name=display_symbol(member.symbol, names),
                quality_status=quality if contract is not None else "UNAVAILABLE",
            )
            if contract is not None:
                funding_raw = _dec(getattr(contract, "funding_rate", None))
                base.price = _dec(getattr(contract, "last_price", None))
                base.change_5m = _dec(getattr(contract, "change_5m_pct", None))
                base.change_1h = _dec(getattr(contract, "change_1h_pct", None))
                base.change_24h = _dec(getattr(contract, "change_24h_pct", None))
                base.change_7d = _dec(getattr(contract, "change_7d_pct", None))
                base.funding_rate = funding_raw * 100 if funding_raw is not None else None
                base.volume_24h = _dec(getattr(contract, "usdt_volume_24h", None))
            result[member.item_key] = base
    return result


async def _security_quotes(
    members, *, quote_service, names: dict[str, str]
) -> dict[str, PoolQuote]:
    result: dict[str, PoolQuote] = {}
    symbols = list(dict.fromkeys(member.symbol for member in members))
    quotes: dict[str, object] = {}
    if quote_service is not None and symbols:
        # 真实 QuoteService 用 get_quotes（按刷新间隔补采池内标的，不要求先加自选）；
        # 仅提供纯缓存 snapshot 的实现（旧桩/测试）保持兼容。
        fetch = getattr(quote_service, "get_quotes", None)
        if fetch is None:
            fetch = getattr(quote_service, "snapshot", None)
        max_symbols = getattr(getattr(quote_service, "settings", None), "quote_max_symbols", 50)
        try:
            batch_size = max(1, min(50, int(max_symbols or 50)))
        except (TypeError, ValueError):
            batch_size = 50
        if fetch is not None:
            for start in range(0, len(symbols), batch_size):
                try:
                    response = await fetch(symbols[start : start + batch_size])
                    for quote in getattr(response, "quotes", []) or []:
                        quotes[quote.symbol] = quote
                except Exception:  # noqa: BLE001 - 单批失败不阻断其它批次
                    continue
    for member in members:
        quote = quotes.get(member.symbol)
        name = getattr(quote, "name", None) if quote is not None else None
        display = f"{name} {member.symbol}" if name else member.symbol
        item = PoolQuote(
            item_key=member.item_key,
            kind=member.kind,
            venue=None,
            symbol=member.symbol,
            display_name=display,
            quality_status="UNAVAILABLE",
        )
        if quote is not None:
            item.price = _dec(getattr(quote, "price", None))
            item.change_24h = _dec(getattr(quote, "change_percent", None))
            status = getattr(quote, "quality_status", None)
            item.quality_status = str(status) if status else "UNKNOWN"
        result[member.item_key] = item
    return result


async def _spot_quotes(members, *, spot_service, names: dict[str, str]) -> dict[str, PoolQuote]:
    result: dict[str, PoolQuote] = {}
    if spot_service is None:
        return result
    requests = [(member.venue or "", member.symbol) for member in members]
    try:
        raw = await spot_service.snapshot(requests)
    except Exception:  # noqa: BLE001
        raw = {}
    for member in members:
        quote = raw.get(member.item_key)
        item = PoolQuote(
            item_key=member.item_key,
            kind=member.kind,
            venue=member.venue,
            symbol=member.symbol,
            display_name=display_symbol(member.symbol, names),
            quality_status="UNKNOWN" if quote is not None else "UNAVAILABLE",
        )
        if quote is not None:
            item.price = _dec(getattr(quote, "price", None))
            item.change_24h = _dec(getattr(quote, "change_24h", None))
            item.volume_24h = _dec(getattr(quote, "volume_24h", None))
        result[member.item_key] = item
    return result


async def collect_quotes(
    members,
    *,
    exchange_trends_bitget=None,
    exchange_trends_binance=None,
    quote_service=None,
    spot_service=None,
    names: dict[str, str] | None = None,
) -> dict[str, PoolQuote]:
    """按成员类型分组取快照；任何一组失败都不影响其它组。"""
    names = names or {}
    contracts = [m for m in members if m.kind == "EXCHANGE_CONTRACT"]
    securities = [m for m in members if m.kind == "SECURITY"]
    spots = [m for m in members if m.kind == "CRYPTO_SPOT"]
    result: dict[str, PoolQuote] = {}
    if contracts:
        result.update(
            await _contract_quotes(
                contracts,
                exchange_trends_bitget=exchange_trends_bitget,
                exchange_trends_binance=exchange_trends_binance,
                names=names,
            )
        )
    if securities:
        result.update(
            await _security_quotes(securities, quote_service=quote_service, names=names)
        )
    if spots:
        result.update(await _spot_quotes(spots, spot_service=spot_service, names=names))
    return result
