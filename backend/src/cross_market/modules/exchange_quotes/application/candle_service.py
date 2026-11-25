"""加密平台股票类标的的独立 K 线服务。

与报价服务、market_data 历史服务完全分离：独立 DTO、独立缓存/预算键、独立周期白名单。
不查询交易日历（7×24 恒 ALWAYS_OPEN）、不评估规则、不进 SSE、不进账本/日终、
不把网页通道可取数写成接入验收通过。

失败语义：有旧快照则保留原 bars 但降 STALE 并附错误码；无旧快照返回空 bars，
绝不补零、不插值、不跨场所拼接、不推断最后一根是否已收盘。
"""

from datetime import UTC, datetime

import httpx

from cross_market.modules.exchange_quotes.application.candle_schemas import (
    ExchangeCandleBar,
    ExchangeCandlesResponse,
    validate_interval,
    validate_limit,
)
from cross_market.modules.exchange_quotes.application.schemas import ExchangeQuoteError
from cross_market.modules.exchange_quotes.application.service import (
    ERROR_MESSAGES,
    SOURCE_BY_VENUE,
)
from cross_market.modules.exchange_quotes.domain.candles import (
    CANDLE_WARNING,
    LAST_BAR_WARNING,
    candle_field_availability,
    interval_parameter,
)
from cross_market.modules.exchange_quotes.domain.quotes import parse_cx_symbol
from cross_market.modules.exchange_quotes.infrastructure.candle_cache import (
    CANDLE_TTL_SECONDS,
    ExchangeCandleCache,
)
from cross_market.modules.exchange_quotes.infrastructure.candle_sources import (
    BinanceKlineSource,
    BitgetCandleSource,
)
from cross_market.modules.exchange_quotes.infrastructure.sources import (
    ExchangeSourceFailure,
)

CANDLE_STALE_SECONDS = CANDLE_TTL_SECONDS
STALE_WARNING = "接收龄超过阈值，观察 K 线已降级为 STALE"
DISABLED_WARNING = "独立观察域已停用，未请求公开接口"
SOURCE_TIME_FIELD = {"BINANCE": "[0] openTime / [6] closeTime", "BITGET": "[0] ts"}


class ExchangeCandleService:
    """按需只读 K 线快照；单次只处理一个标的，失败不影响其它标的。"""

    def __init__(self, client: httpx.AsyncClient, redis, settings):
        self.cache = ExchangeCandleCache(redis)
        self.sources = {
            "BINANCE": BinanceKlineSource(client),
            "BITGET": BitgetCandleSource(client),
        }
        self.enabled = settings.exchange_quote_enabled
        self.budget_limit = settings.exchange_quote_budget_per_minute

    @staticmethod
    def _identity(
        symbol: str, venue: str, product: str, venue_symbol: str, interval: str, limit: int
    ) -> dict:
        return {
            "symbol": symbol,
            "venue": venue,
            "product": product,
            "venue_symbol": venue_symbol,
            "source": SOURCE_BY_VENUE[venue],
            "interval": interval,
            "interval_parameter": interval_parameter(venue, interval),
            "limit": limit,
            "source_time_field": SOURCE_TIME_FIELD[venue],
            "field_availability": candle_field_availability(venue),
        }

    @staticmethod
    def _failure(
        identity: dict,
        old: ExchangeCandlesResponse | None,
        now: datetime,
        code: str,
        message: str,
    ) -> ExchangeCandlesResponse:
        error = ExchangeQuoteError(code=code, message=message)
        if old is None or old.received_at is None or not old.bars:
            status = "INVALID" if code == "INVALID_PROVIDER_RECORD" else "UNAVAILABLE"
            return ExchangeCandlesResponse(
                **identity,
                bars=[],
                attempted_at=now,
                quality_status=status,
                error=error,
                warnings=[CANDLE_WARNING, LAST_BAR_WARNING, message, "不构成投资建议"],
                checked_at=now,
            )
        age = max(0.0, (now - old.received_at).total_seconds())
        warnings = [w for w in old.warnings if w != STALE_WARNING]
        warnings.extend([STALE_WARNING, message])
        return old.model_copy(
            deep=True,
            update={
                **identity,
                "attempted_at": now,
                "cache_age_seconds": age,
                "quality_status": "STALE",
                "error": error,
                "warnings": warnings,
                "checked_at": now,
            },
        )

    async def get_candles(
        self,
        symbol: str,
        interval: str,
        limit: int,
        refresh: bool = False,
    ) -> ExchangeCandlesResponse:
        now = datetime.now(UTC)
        if not isinstance(symbol, str):
            raise ValueError("标的代码必须是字符串")
        venue, product, venue_symbol = parse_cx_symbol(symbol)
        validate_interval(interval)
        validate_limit(limit)
        identity = self._identity(symbol, venue, product, venue_symbol, interval, limit)

        if not self.enabled:
            return self._failure(identity, None, now, "OBSERVATION_DISABLED", DISABLED_WARNING)

        old: ExchangeCandlesResponse | None = None
        try:
            cached = await self.cache.read(symbol, interval, limit)
            if cached:
                old = ExchangeCandlesResponse.model_validate_json(cached)
        except Exception:  # noqa: BLE001 - 缓存故障按未命中处理，仍可直连上游
            old = None
        if old is not None and not refresh and self._is_fresh(old, now):
            age = max(0.0, (now - old.received_at).total_seconds()) if old.received_at else None
            return old.model_copy(
                deep=True,
                update={"cache_age_seconds": age, "checked_at": now},
            )

        owner = await self.cache.acquire(symbol, interval, limit)
        if owner is None:
            return self._failure(
                identity, old, now, "REFRESH_IN_PROGRESS", ERROR_MESSAGES["REFRESH_IN_PROGRESS"]
            )
        try:
            if not await self.cache.take_budget(self.budget_limit):
                return self._failure(
                    identity, old, now, "BUDGET_EXHAUSTED", ERROR_MESSAGES["BUDGET_EXHAUSTED"]
                )
            try:
                bars, received_at = await self.sources[venue].fetch(
                    product, venue_symbol, interval, limit
                )
            except ExchangeSourceFailure as exc:
                return self._failure(
                    identity,
                    old,
                    now,
                    exc.code,
                    ERROR_MESSAGES.get(exc.code, "公开接口请求失败"),
                )

            response = ExchangeCandlesResponse(
                **identity,
                bars=[ExchangeCandleBar(**bar) for bar in bars],
                received_at=received_at,
                attempted_at=now,
                cache_age_seconds=0.0,
                quality_status="UNKNOWN",
                checked_at=now,
            )
            try:
                await self.cache.write(
                    symbol, interval, limit, response.model_dump_json(), owner=owner
                )
            except Exception:  # noqa: BLE001 - Redis 故障时降级为直连，不影响已取得的快照
                pass
            return response
        finally:
            # 租约只保护请求进行中；结束即按 owner 释放，避免紧接的强制刷新被 20 秒 TTL 阻塞。
            try:
                await self.cache.release(symbol, interval, limit, owner)
            except Exception:  # noqa: BLE001 - Redis 故障不影响已完成的响应
                pass

    @staticmethod
    def _is_fresh(old: ExchangeCandlesResponse, now: datetime) -> bool:
        if (
            old.received_at is None
            or not old.bars
            or old.quality_status in {"UNAVAILABLE", "INVALID"}
        ):
            return False
        age = (now - old.received_at).total_seconds()
        return 0 <= age <= CANDLE_STALE_SECONDS
