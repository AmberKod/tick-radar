"""加密平台股票类标的的独立报价服务。

与 `market_data.QuoteService` 完全分离：独立 DTO、独立缓存/预算键、独立上限。
不查询交易日历（7×24 恒 `ALWAYS_OPEN`）、不评估规则、不进 SSE、不进账本、
不把「网页通道可取数」写成接入验收通过。

失败语义：陈旧报价保留原数值但降 `STALE` 并附错误码；无旧值时字段保持 `None`，
绝不补零、不跨场所拼接、不伪造源时点。
"""

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import httpx

from cross_market.modules.exchange_quotes.application.schemas import (
    WARNING,
    ExchangeQuoteDTO,
    ExchangeQuoteError,
    ExchangeQuotesResponse,
)
from cross_market.modules.exchange_quotes.domain.quotes import (
    ExchangeRecordError,
    field_availability,
    parse_bitget_ws_ticker,
    parse_cx_symbol,
)
from cross_market.modules.exchange_quotes.infrastructure.cache import ExchangeQuoteCache
from cross_market.modules.exchange_quotes.infrastructure.sources import (
    BinanceTickerPriceSource,
    BitgetTickerSource,
    ExchangeSourceFailure,
)

ASSET_CLASS_BY_PRODUCT = {"PERP": "EXCHANGE_DERIVATIVE", "SPOT": "TOKENIZED_EQUITY"}


def _is_older_source_time(incoming: str | None, existing: str | None) -> bool:
    return bool(
        existing
        and incoming
        and existing.isdigit()
        and incoming.isdigit()
        and int(incoming) < int(existing)
    )
SOURCE_BY_VENUE = {
    "BINANCE": "binance_usdm_public",
    "BITGET": "bitget_usdt_futures_public",
}
STALE_WARNING = "接收龄超过阈值，观察报价已降级为 STALE"
DISABLED_WARNING = "独立观察域已停用，未请求公开接口"
ERROR_MESSAGES = {
    "PROVIDER_TIMEOUT": "公开接口请求超时",
    "PROVIDER_UNAVAILABLE": "公开接口不可达",
    "PROVIDER_HTTP_ERROR": "公开接口返回非成功状态",
    "PROVIDER_RATE_LIMIT": "公开接口触发限流",
    "PROVIDER_BODY_TOO_LARGE": "公开接口响应体过大",
    "INVALID_PROVIDER_RECORD": "供应商原始记录无效",
    "LOCATION_RESTRICTED": "该端点在当前出口被平台条款地域限制拒绝，未绕过、未补数",
    "ENDPOINT_UNVERIFIED": "该产品挂牌端点尚未实测，不猜测端点、不发出请求",
    "REFRESH_IN_PROGRESS": "另一刷新正在进行，返回已有观察值",
    "BUDGET_EXHAUSTED": "独立采集预算已用尽，返回已有观察值",
    "OBSERVATION_DISABLED": "独立观察域已停用",
}
# 解析层返回的字段；缺失时不补默认值，由解析层保证字段齐全或为 None。
PARSED_FIELDS = (
    "price",
    "index_price",
    "mark_price",
    "funding_rate_raw",
    "change_24h_raw",
    "high_24h",
    "low_24h",
    "source_time_raw",
    "source_time_field",
)


class ExchangeQuoteService:
    """只读观察报价；每次调用按标的独立处理，单标的失败不影响其它标的。"""

    def __init__(self, client: httpx.AsyncClient, redis, settings):
        self.cache = ExchangeQuoteCache(redis)
        self.sources = {
            "BINANCE": BinanceTickerPriceSource(client),
            "BITGET": BitgetTickerSource(client),
        }
        self.enabled = settings.exchange_quote_enabled
        self.max_symbols = settings.exchange_quote_max_symbols
        self.budget_limit = settings.exchange_quote_budget_per_minute
        self.stale_seconds = settings.exchange_quote_stale_seconds

    @staticmethod
    def _identity(symbol: str, venue: str, product: str, venue_symbol: str) -> dict:
        availability = field_availability(venue, product)
        return {
            "symbol": symbol,
            "venue": venue,
            "product": product,
            "venue_symbol": venue_symbol,
            "asset_class": ASSET_CLASS_BY_PRODUCT[product],
            "source": SOURCE_BY_VENUE[venue],
            "field_availability": availability,
            "location_restricted": any(
                status == "LOCATION_RESTRICTED" for status in availability.values()
            ),
        }

    def _from_cache(self, old: ExchangeQuoteDTO, now: datetime) -> ExchangeQuoteDTO:
        """命中新鲜缓存时重算接收龄；超阈值降 STALE，不改任何原始数值。"""
        age = (
            max(0.0, (now - old.received_at).total_seconds())
            if old.received_at is not None
            else None
        )
        status = old.quality_status
        warnings = list(old.warnings)
        if age is not None and age > self.stale_seconds:
            status = "STALE"
            if STALE_WARNING not in warnings:
                warnings.append(STALE_WARNING)
        return old.model_copy(
            deep=True,
            update={"cache_age_seconds": age, "quality_status": status, "warnings": warnings},
        )

    def _fallback(
        self,
        identity: dict,
        old: ExchangeQuoteDTO | None,
        attempted_at: datetime,
        code: str,
        message: str,
    ) -> ExchangeQuoteDTO:
        """无有效新报价：有旧值则保留数值降 STALE，无旧值则全 None + 错误码。"""
        error = ExchangeQuoteError(code=code, message=message)
        if old is None or old.received_at is None:
            status = "INVALID" if code == "INVALID_PROVIDER_RECORD" else "UNAVAILABLE"
            return ExchangeQuoteDTO(
                **identity,
                attempted_at=attempted_at,
                quality_status=status,
                error=error,
                warnings=[WARNING, message],
            )
        age = max(0.0, (attempted_at - old.received_at).total_seconds())
        warnings = [w for w in old.warnings if w != STALE_WARNING]
        warnings.extend([STALE_WARNING, message])
        # 显式覆盖身份与可用性矩阵，避免脏缓存把别处的值带进来。
        return old.model_copy(
            deep=True,
            update={
                **identity,
                "attempted_at": attempted_at,
                "cache_age_seconds": age,
                "quality_status": "STALE",
                "error": error,
                "warnings": warnings,
            },
        )

    async def _refresh(
        self,
        identity: dict,
        symbol: str,
        venue: str,
        product: str,
        venue_symbol: str,
        old: ExchangeQuoteDTO | None,
        now: datetime,
        *,
        publication_guard: tuple[str, str] | None = None,
    ) -> ExchangeQuoteDTO:
        # SPOT 端点尚未实测，直接返回且不消耗租约与每分钟预算。
        if product != "PERP":
            return self._fallback(
                identity,
                old,
                now,
                "ENDPOINT_UNVERIFIED",
                ERROR_MESSAGES["ENDPOINT_UNVERIFIED"],
            )
        lease_held = False
        try:
            owner = await self.cache.acquire(symbol)
            lease_held = owner is not None
        except Exception:  # noqa: BLE001 - Redis 抖动时降级直连上游，避免 500
            owner = uuid4().hex
        if owner is None:
            return self._fallback(
                identity,
                old,
                now,
                "REFRESH_IN_PROGRESS",
                ERROR_MESSAGES["REFRESH_IN_PROGRESS"],
            )
        try:
            try:
                budget_ok = await self.cache.take_budget(self.budget_limit)
            except Exception:  # noqa: BLE001 - 预算键不可读时放行本次直连
                budget_ok = True
            if not budget_ok:
                return self._fallback(
                    identity, old, now, "BUDGET_EXHAUSTED", ERROR_MESSAGES["BUDGET_EXHAUSTED"]
                )
            try:
                fields, received_at = await self.sources[venue].fetch(product, venue_symbol)
            except ExchangeSourceFailure as exc:
                latest = await self._read_single_cache(symbol)
                if latest is not None and self._is_newer_live_cache(latest, old, now):
                    # 期间 WS 已推送更新鲜的健康行情：保留 WS 实时缓存，不用慢 REST 失败覆写。
                    return self._from_cache(latest, now)
                failed = self._fallback(
                    identity,
                    latest or old,
                    now,
                    exc.code,
                    ERROR_MESSAGES.get(exc.code, "公开接口请求失败"),
                )
                # 真实上游失败写回缓存，让纯读缓存的告警评估与只读快照立即感知错误状态。
                try:
                    await self.cache.write(
                        symbol,
                        failed.model_dump_json(),
                        owner=owner,
                        ttl=3600,
                        publication_guard=publication_guard,
                    )
                except Exception:  # noqa: BLE001 - Redis 故障不影响返回失败状态
                    pass
                return failed
            quote = ExchangeQuoteDTO(
                **identity,
                **{name: fields.get(name) for name in PARSED_FIELDS},
                received_at=received_at,
                attempted_at=now,
                cache_age_seconds=0.0,
                quality_status="UNKNOWN",
                warnings=[WARNING, "不构成投资建议"],
            )
            latest = await self._read_single_cache(symbol)
            if (
                latest is not None
                and latest.error is None
                and _is_older_source_time(quote.source_time_raw, latest.source_time_raw)
            ):
                # 反乱序保护：期间 WS 已写入更新鲜的源端时间戳，不拿旧 REST 覆盖。
                return self._from_cache(latest, now)
            # 缓存写入失败不阻断本次只读响应；不发布 SSE 事件。
            try:
                await self.cache.write(
                    symbol,
                    quote.model_dump_json(),
                    owner=owner,
                    ttl=3600,
                    publication_guard=publication_guard,
                )
            except Exception:  # noqa: BLE001 - Redis 故障时降级为直连，不影响已取得的报价
                pass
            return quote
        finally:
            if lease_held:
                try:
                    await self.cache.release(symbol, owner)
                except Exception:  # noqa: BLE001 - 释放失败由 20s TTL 兜底
                    pass

    async def _read_single_cache(self, symbol: str) -> ExchangeQuoteDTO | None:
        try:
            raw = await self.cache.read(symbol)
            return ExchangeQuoteDTO.model_validate_json(raw) if raw else None
        except Exception:  # noqa: BLE001
            return None

    def _is_newer_live_cache(
        self, latest: ExchangeQuoteDTO, previous: ExchangeQuoteDTO | None, now: datetime
    ) -> bool:
        if not self._is_fresh(latest, now):
            return False
        if previous is None or previous.received_at is None:
            return True
        return latest.received_at is not None and latest.received_at > previous.received_at

    def _parse_symbols(
        self, symbols: list[str], *, max_items: int
    ) -> list[tuple[str, str, str, str]]:
        if not 1 <= len(symbols) <= max_items:
            raise ValueError("加密平台报价代码数量超出独立上限")
        parsed: list[tuple[str, str, str, str]] = []
        seen: set[str] = set()
        for symbol in symbols:
            if not isinstance(symbol, str):
                raise ValueError("标的代码必须是字符串")
            venue, product, venue_symbol = parse_cx_symbol(symbol)
            if symbol not in seen:
                seen.add(symbol)
                parsed.append((symbol, venue, product, venue_symbol))
        return parsed

    async def snapshot(self, symbols: list[str]) -> ExchangeQuotesResponse:
        """纯读缓存快照，供观察告警评估与试算使用；绝不发起任何上游网络请求。"""
        now = datetime.now(UTC)
        if not symbols:
            return ExchangeQuotesResponse(quotes=[], checked_at=now)
        parsed = self._parse_symbols(symbols, max_items=200)
        if not self.enabled:
            return ExchangeQuotesResponse(
                quotes=[
                    self._fallback(
                        self._identity(*item),
                        None,
                        now,
                        "OBSERVATION_DISABLED",
                        DISABLED_WARNING,
                    )
                    for item in parsed
                ],
                checked_at=now,
            )
        try:
            cached = await self.cache.read_many([item[0] for item in parsed])
        except Exception:  # noqa: BLE001 - 缓存不可读时不伪造报价，也不回退网络取价
            cached = [None] * len(parsed)
        quotes: list[ExchangeQuoteDTO] = []
        for _item, raw in zip(parsed, cached, strict=True):
            old: ExchangeQuoteDTO | None = None
            if raw:
                try:
                    old = ExchangeQuoteDTO.model_validate_json(raw)
                except ValueError:
                    old = None
            if old is None:
                continue
            quotes.append(self._from_cache(old, now))
        return ExchangeQuotesResponse(quotes=quotes, checked_at=now)

    async def get_quotes(
        self,
        symbols: list[str],
        refresh: bool = False,
        *,
        publication_guard: tuple[str, str] | None = None,
    ) -> ExchangeQuotesResponse:
        now = datetime.now(UTC)
        parsed = self._parse_symbols(symbols, max_items=self.max_symbols)

        if not self.enabled:
            return ExchangeQuotesResponse(
                quotes=[
                    self._fallback(
                        self._identity(*item),
                        None,
                        now,
                        "OBSERVATION_DISABLED",
                        DISABLED_WARNING,
                    )
                    for item in parsed
                ],
                checked_at=now,
            )

        try:
            cached = await self.cache.read_many([item[0] for item in parsed])
        except Exception:  # noqa: BLE001 - 缓存故障按未命中处理，仍可直连上游
            cached = [None] * len(parsed)

        semaphore = asyncio.Semaphore(5)

        async def _resolve_one(item, raw) -> ExchangeQuoteDTO:
            old: ExchangeQuoteDTO | None = None
            if raw:
                try:
                    old = ExchangeQuoteDTO.model_validate_json(raw)
                except ValueError:
                    old = None
            if old is not None and not refresh and self._is_fresh(old, now):
                return self._from_cache(old, now)
            async with semaphore:
                return await self._refresh(
                    self._identity(*item),
                    *item,
                    old,
                    now,
                    publication_guard=publication_guard,
                )

        quotes = await asyncio.gather(
            *(_resolve_one(item, raw) for item, raw in zip(parsed, cached, strict=True))
        )
        return ExchangeQuotesResponse(quotes=list(quotes), checked_at=now)

    def _is_fresh(self, old: ExchangeQuoteDTO, now: datetime) -> bool:
        if (
            old.received_at is None
            or old.error is not None
            or old.quality_status in {"STALE", "UNAVAILABLE", "INVALID"}
        ):
            return False
        age = (now - old.received_at).total_seconds()
        return 0 <= age <= self.stale_seconds

    async def publish_bitget_ws_ticker(
        self,
        symbol: str,
        record: dict,
        *,
        received_at: datetime | None = None,
        publication_guard: tuple[str, str] | None = None,
    ) -> ExchangeQuoteDTO | None:
        """将 Bitget WS ticker 推送写入独立缓存键；带 source_time_raw 反乱序保护。"""
        venue, product, venue_symbol = parse_cx_symbol(symbol)
        if venue != "BITGET" or product != "PERP":
            return None
        try:
            fields = parse_bitget_ws_ticker(venue_symbol, record)
        except ExchangeRecordError:
            return None

        # 反乱序保护：不拿更旧的 source_time_raw 倒退缓存中的较新行情。
        incoming_ts = fields.get("source_time_raw")
        try:
            raw_old = await self.cache.read(symbol)
            if raw_old:
                old = ExchangeQuoteDTO.model_validate_json(raw_old)
                if _is_older_source_time(incoming_ts, old.source_time_raw):
                    return None
        except Exception:  # noqa: BLE001 - 旧缓存不可读时继续写入新值
            pass

        now = received_at or datetime.now(UTC)
        identity = self._identity(symbol, venue, product, venue_symbol)
        quote = ExchangeQuoteDTO(
            **identity,
            **{name: fields.get(name) for name in PARSED_FIELDS},
            received_at=now,
            attempted_at=now,
            cache_age_seconds=0.0,
            quality_status="UNKNOWN",
            warnings=[WARNING, "不构成投资建议"],
        )
        written = await self.cache.write_stream(
            symbol,
            quote.model_dump_json(),
            ttl=3600,
            publication_guard=publication_guard,
        )
        return quote if written else None
