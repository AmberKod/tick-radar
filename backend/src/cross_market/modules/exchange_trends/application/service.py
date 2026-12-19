"""Bitget / 币安全量 USDT 永续合约趋势观察服务。

- 一次公开 ticker 请求获取全量合约最新价、24 小时涨跌、高低/成交额/资金费率/持仓量；
  币安额外并行请求 premiumIndex 合并标记价、指数价与资金费率，目录来自 exchangeInfo；
- 1 小时/7 天变化由 Redis 中的锚点（上一完整小时收盘、7 天前 UTC 日收盘）与最新价确定换算；
- 锚点缺失时不补 0：后台 Worker 通过 1H K 线补齐锚点，补齐前对应字段为 None；
- 失败语义：有旧快照保留并降 STALE，无旧快照返回空列表与稳定错误码；
- 两个场所各自使用独立 Redis 键（缓存、锚点、租约、币安目录），互不覆盖。
"""

import asyncio
import json
from datetime import UTC, datetime
from uuid import uuid4

from cross_market.modules.exchange_trends.application.schemas import (
    STALE_WARNING,
    WARNING,
    ExchangeTrendContractDTO,
    ExchangeTrendsError,
    ExchangeTrendsResponse,
    disclosure_for_venue,
    warnings_for_venue,
)
from cross_market.modules.exchange_trends.domain.trends import (
    TrendRecordError,
    build_anchor_from_hourly_bars,
    build_contract_trend,
)
from cross_market.modules.exchange_trends.infrastructure.binance_public import (
    BinancePublicTrendSource,
)
from cross_market.modules.exchange_trends.infrastructure.bitget_public import (
    BitgetPublicTrendSource,
    ExchangeTrendsFailure,
)

# 保留模块级常量作为 Bitget 默认键，测试与调用方按此核对。
CACHE_KEY = "exchange_trends:bitget:v1"
ANCHORS_KEY = "exchange_trends:bitget:anchors:v1"
LOCK_KEY = "lock:exchange_trends:bitget"
CACHE_TTL_SECONDS = 3600
SYMBOLS_TTL_SECONDS = 21600
LOCK_TTL_SECONDS = 45
ANCHOR_FLUSH_BATCH = 20
DISABLED_MESSAGE = "合约趋势观察域已停用，未请求公开接口"
SOURCE_NAMES = {
    "BITGET": "bitget_usdt_futures_public",
    "BINANCE": "binance_usdm_futures_public",
}
VENUE_LABELS = {"BITGET": "Bitget", "BINANCE": "币安"}


def _error_messages(venue: str) -> dict[str, str]:
    label = VENUE_LABELS[venue]
    return {
        "OBSERVATION_DISABLED": DISABLED_MESSAGE,
        "PROVIDER_TIMEOUT": f"{label} 公开行情接口请求超时",
        "PROVIDER_UNAVAILABLE": f"{label} 公开行情接口不可达",
        "PROVIDER_HTTP_ERROR": f"{label} 公开行情接口返回非成功状态",
        "PROVIDER_RATE_LIMIT": f"{label} 公开行情接口触发限流",
        "PROVIDER_BODY_TOO_LARGE": f"{label} 公开行情接口响应体过大",
        "INVALID_PROVIDER_RECORD": f"{label} 公开行情接口原始记录无效",
        "LOCATION_RESTRICTED": "该端点在当前出口被平台条款地域限制拒绝，未绕过、未补数",
        "REFRESH_IN_PROGRESS": "另一刷新正在进行，返回已有合约趋势快照",
    }


class ExchangeTrendsService:
    def __init__(self, client, redis, settings, venue: str = "BITGET"):
        if venue not in SOURCE_NAMES:
            raise ValueError(f"unsupported trends venue: {venue}")
        self.venue = venue
        slug = venue.lower()
        self.source_name = SOURCE_NAMES[venue]
        self.source = (
            BinancePublicTrendSource(client)
            if venue == "BINANCE"
            else BitgetPublicTrendSource(client)
        )
        self.redis = redis
        self.enabled = getattr(settings, "exchange_trends_enabled", True)
        self.stale_seconds = getattr(settings, "exchange_trends_stale_seconds", 180)
        self.bootstrap_concurrency = max(
            1, getattr(settings, "exchange_trends_bootstrap_concurrency", 6)
        )
        self.cache_key = f"exchange_trends:{slug}:v1"
        self.anchors_key = f"exchange_trends:{slug}:anchors:v1"
        self.lock_key = f"lock:exchange_trends:{slug}"
        self.symbols_key = f"exchange_trends:{slug}:symbols:v1"
        self.error_messages = _error_messages(venue)
        # 串行化本进程内 ticker 滚动与后台 1H K 线锚点补齐对同一 Hash 的读-改-写。
        self._anchor_lock = asyncio.Lock()

    async def _read_cache(self) -> ExchangeTrendsResponse | None:
        try:
            raw = await self.redis.get(self.cache_key)
            if not raw:
                return None
            return ExchangeTrendsResponse.model_validate_json(raw)
        except Exception:  # noqa: BLE001 - 缓存损坏按未命中处理
            return None

    async def _write_cache(self, response: ExchangeTrendsResponse) -> None:
        await self.redis.set(self.cache_key, response.model_dump_json(), ex=CACHE_TTL_SECONDS)

    async def _read_symbols(self) -> dict[str, str] | None:
        """读取币安合约目录缓存；缺失或损坏返回 None（由调用方重新拉取 exchangeInfo）。"""
        try:
            raw = await self.redis.get(self.symbols_key)
            if not raw:
                return None
            value = json.loads(raw)
        except Exception:  # noqa: BLE001 - 缓存不可用按未命中处理
            return None
        if not isinstance(value, dict) or not value:
            return None
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
            return None
        return value

    async def _write_symbols(self, symbols: dict[str, str]) -> None:
        try:
            await self.redis.set(
                self.symbols_key,
                json.dumps(symbols, ensure_ascii=False, sort_keys=True),
                ex=SYMBOLS_TTL_SECONDS,
            )
        except Exception:  # noqa: BLE001 - 目录缓存写入失败不阻断本次只读响应
            pass

    async def _read_anchors(self) -> dict[str, dict]:
        try:
            raw = await self.redis.hgetall(self.anchors_key)
        except Exception:  # noqa: BLE001 - 锚点缓存不可用时按缺失处理，不伪造
            return {}
        anchors: dict[str, dict] = {}
        for symbol, text in raw.items():
            try:
                value = json.loads(text)
            except (TypeError, ValueError):
                continue
            if isinstance(value, dict):
                anchors[str(symbol)] = value
        return anchors

    async def _write_anchors(self, anchors: dict[str, dict]) -> None:
        if not anchors:
            return
        try:
            await self.redis.hset(
                self.anchors_key,
                mapping={
                    symbol: json.dumps(anchor, ensure_ascii=False, sort_keys=True)
                    for symbol, anchor in anchors.items()
                },
            )
        except Exception:  # noqa: BLE001 - 锚点写入失败不阻断本次只读响应
            pass

    async def _acquire_lease(self) -> str | None:
        owner = uuid4().hex
        try:
            acquired = await self.redis.set(self.lock_key, owner, nx=True, ex=LOCK_TTL_SECONDS)
        except Exception:  # noqa: BLE001 - 缓存不可用时允许直连
            return owner
        return owner if acquired else None

    async def _release_lease(self, owner: str) -> None:
        try:
            if await self.redis.get(self.lock_key) == owner:
                await self.redis.delete(self.lock_key)
        except Exception:  # noqa: BLE001 - 释放失败由 TTL 兜底
            pass

    def _from_cache(
        self, old: ExchangeTrendsResponse, now: datetime
    ) -> ExchangeTrendsResponse:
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
            update={
                "cache_age_seconds": age,
                "quality_status": status,
                "warnings": warnings,
                "checked_at": now,
            },
        )

    def _empty_response(
        self,
        now: datetime,
        status: str,
        error: ExchangeTrendsError,
        warnings: list[str],
    ) -> ExchangeTrendsResponse:
        return ExchangeTrendsResponse(
            venue=self.venue,
            source=self.source_name,
            disclosure=disclosure_for_venue(self.venue),
            attempted_at=now,
            quality_status=status,
            error=error,
            warnings=warnings,
            checked_at=now,
        )

    def _fallback(
        self,
        old: ExchangeTrendsResponse | None,
        now: datetime,
        code: str,
        message: str,
    ) -> ExchangeTrendsResponse:
        error = ExchangeTrendsError(code=code, message=message)
        if old is None or old.received_at is None or not old.contracts:
            status = "INVALID" if code == "INVALID_PROVIDER_RECORD" else "UNAVAILABLE"
            return self._empty_response(
                now, status, error, [WARNING, message, "不构成投资建议"]
            )
        age = max(0.0, (now - old.received_at).total_seconds())
        warnings = [w for w in old.warnings if w != STALE_WARNING]
        warnings.extend([STALE_WARNING, message])
        return old.model_copy(
            deep=True,
            update={
                "attempted_at": now,
                "cache_age_seconds": age,
                "quality_status": "STALE",
                "error": error,
                "warnings": warnings,
                "checked_at": now,
            },
        )

    def _is_fresh(self, old: ExchangeTrendsResponse, now: datetime) -> bool:
        if (
            old.received_at is None
            or old.error is not None
            or not old.contracts
            or old.quality_status in {"STALE", "UNAVAILABLE", "INVALID"}
        ):
            return False
        age = (now - old.received_at).total_seconds()
        return 0 <= age <= self.stale_seconds

    async def _fetch_tickers(self) -> tuple[list[dict], datetime]:
        if self.venue != "BINANCE":
            return await self.source.fetch_tickers()
        symbols = await self._read_symbols()
        if symbols is None:
            symbols, _ = await self.source.fetch_symbols()
            await self._write_symbols(symbols)
        return await self.source.fetch_tickers(symbols)

    async def get_trends(self, refresh: bool = False) -> ExchangeTrendsResponse:
        now = datetime.now(UTC)
        if not self.enabled:
            return self._fallback(
                None, now, "OBSERVATION_DISABLED", self.error_messages["OBSERVATION_DISABLED"]
            )
        old = await self._read_cache()
        if old is not None and not refresh and self._is_fresh(old, now):
            return self._from_cache(old, now)
        owner = await self._acquire_lease()
        if owner is None:
            # 另一刷新正在进行：旧快照仍在新鲜窗口内时直接返回，不误报 STALE。
            if old is not None and self._is_fresh(old, now):
                return self._from_cache(old, now)
            return self._fallback(
                old, now, "REFRESH_IN_PROGRESS", self.error_messages["REFRESH_IN_PROGRESS"]
            )
        try:
            try:
                tickers, received_at = await self._fetch_tickers()
            except ExchangeTrendsFailure as exc:
                return self._fallback(
                    old,
                    now,
                    exc.code,
                    self.error_messages.get(
                        exc.code, f"{VENUE_LABELS[self.venue]} 公开行情请求失败"
                    ),
                )
            contracts: list[ExchangeTrendContractDTO] = []
            updated_anchors: dict[str, dict] = {}
            async with self._anchor_lock:
                anchors = await self._read_anchors()
                for ticker in tickers:
                    try:
                        dto, anchor = build_contract_trend(
                            ticker, anchors.get(ticker["symbol"]), received_at
                        )
                    except TrendRecordError as exc:
                        return self._fallback(
                            old, now, exc.code, self.error_messages["INVALID_PROVIDER_RECORD"]
                        )
                    contracts.append(ExchangeTrendContractDTO(**dto))
                    updated_anchors[ticker["symbol"]] = anchor
                contracts.sort(key=lambda item: item.symbol)
                await self._write_anchors(updated_anchors)
            response = ExchangeTrendsResponse(
                venue=self.venue,
                source=self.source_name,
                disclosure=disclosure_for_venue(self.venue),
                contracts=contracts,
                anchors_5m_ready=sum(1 for item in contracts if item.change_5m_pct is not None),
                anchors_1h_ready=sum(1 for item in contracts if item.change_1h_pct is not None),
                anchors_7d_ready=sum(1 for item in contracts if item.change_7d_pct is not None),
                received_at=received_at,
                attempted_at=now,
                cache_age_seconds=0.0,
                quality_status="UNKNOWN",
                warnings=warnings_for_venue(self.venue),
                checked_at=now,
            )
            try:
                await self._write_cache(response)
            except Exception:  # noqa: BLE001 - 缓存写入失败不阻断本次只读响应
                pass
            return response
        finally:
            await self._release_lease(owner)

    async def known_symbols(self) -> set[str] | None:
        """当前快照内的全部合约代码；无快照时返回 None（不触网）。"""
        old = await self._read_cache()
        if old is None or not old.contracts:
            return None
        return {item.symbol for item in old.contracts}

    async def pending_anchor_count(self) -> int:
        old = await self._read_cache()
        if old is None or not old.contracts:
            return 0
        anchors = await self._read_anchors()
        return sum(
            1
            for contract in old.contracts
            if not (anchors.get(contract.symbol) or {}).get("bootstrapped_at")
        )

    async def bootstrap_anchors(self, limit: int | None = None) -> tuple[int, int]:
        """后台用 1H K 线补齐缺失锚点；单个标的失败不影响其余标的。"""
        old = await self._read_cache()
        if old is None or not old.contracts:
            return 0, 0
        anchors = await self._read_anchors()
        pending = [
            contract.symbol
            for contract in old.contracts
            if not (anchors.get(contract.symbol) or {}).get("bootstrapped_at")
        ]
        if limit is not None:
            pending = pending[: max(0, limit)]
        if not pending:
            return 0, 0
        semaphore = asyncio.Semaphore(self.bootstrap_concurrency)
        buffer: dict[str, dict] = {}
        done = 0
        failed = 0

        async def flush() -> None:
            if not buffer:
                return
            batch = dict(buffer)
            buffer.clear()
            # 刷盘前在锁内重读最新锚点，保留期间 ticker 推进的 last_price/last_price_at。
            async with self._anchor_lock:
                latest_anchors = await self._read_anchors()
                merged: dict[str, dict] = {}
                for symbol, anchor in batch.items():
                    current = latest_anchors.get(symbol)
                    if isinstance(current, dict):
                        if current.get("last_price") is not None:
                            anchor["last_price"] = current.get("last_price")
                            anchor["last_price_at"] = current.get("last_price_at")
                        if isinstance(current.get("minute_points"), list):
                            anchor["minute_points"] = current["minute_points"]
                    merged[symbol] = anchor
                await self._write_anchors(merged)

        async def one(symbol: str) -> None:
            nonlocal done, failed
            async with semaphore:
                try:
                    bars, received_at = await self.source.fetch_hourly_candles(symbol)
                    anchor = build_anchor_from_hourly_bars(bars, received_at)
                except Exception:  # noqa: BLE001 - 单标的失败留待下轮重试
                    failed += 1
                    return
                existing = anchors.get(symbol)
                if isinstance(existing, dict):
                    anchor["last_price"] = existing.get("last_price")
                    anchor["last_price_at"] = existing.get("last_price_at")
                buffer[symbol] = anchor
                done += 1
                if len(buffer) >= ANCHOR_FLUSH_BATCH:
                    await flush()

        await asyncio.gather(*(one(symbol) for symbol in pending))
        await flush()
        return done, failed
