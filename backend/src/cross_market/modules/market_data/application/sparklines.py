import asyncio
import json
import logging
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from cross_market.modules.market_data.application.history import HistoryService
from cross_market.modules.market_data.application.sparkline_schemas import (
    SparklineError,
    SparklineItem,
    SparklinePoint,
    SparklineResponse,
)
from cross_market.modules.market_data.domain.quotes import CURRENCIES, provider_symbol
from cross_market.shared.exceptions import AppError

# 收盘序列一天只变一次，5 分钟缓存足以覆盖同一次页面停留内的重复请求。
CACHE_TTL_SECONDS = 300
CACHE_VERSION = "v1"
PER_SYMBOL_TIMEOUT = 12
WARNINGS = [
    "近 N 个交易日收盘价走势，仅用于形态观察，不是实时行情",
    "数据来源：腾讯公开历史接口（tencent_history_public），不含交易所当地今天的日线",
    "上游按标的单独请求并受限并发，命中 5 分钟缓存；缺数据时明确标注失败原因，不补零、不插值",
    "来源授权与长期存储许可尚未核实",
]


class SparklineService:
    """批量近 N 日收盘序列：只读、可缓存、单标的失败不影响整批。"""

    def __init__(
        self,
        history: HistoryService,
        redis=None,
        *,
        ttl_seconds: int = CACHE_TTL_SECONDS,
        concurrency: int = 4,
    ):
        self.history = history
        self.redis = redis
        self.ttl_seconds = ttl_seconds
        self.concurrency = max(1, concurrency)

    async def get(self, symbols: list[str], points: int = 20) -> SparklineResponse:
        checked_at = datetime.now(UTC)
        unique: list[str] = []
        for symbol in symbols:
            provider_symbol(symbol)
            if symbol not in unique:
                unique.append(symbol)
        semaphore = asyncio.Semaphore(self.concurrency)

        async def one(symbol: str) -> SparklineItem:
            async with semaphore:
                return await self._load(symbol, points)

        items = await asyncio.gather(*(one(symbol) for symbol in unique))
        return SparklineResponse(items=list(items), checked_at=checked_at, warnings=list(WARNINGS))

    def _key(self, symbol: str, points: int) -> str:
        return f"market:sparkline:{CACHE_VERSION}:{symbol}:{points}"

    async def _read_cache(self, symbol: str, points: int) -> SparklineItem | None:
        if self.redis is None:
            return None
        try:
            raw = await self.redis.get(self._key(symbol, points))
        except Exception:
            # 缓存故障只降级为直连历史源，不影响业务结果。
            return None
        if not raw:
            return None
        try:
            payload = json.loads(raw)
            item = SparklineItem.model_validate(payload)
        except Exception:
            return None
        return item.model_copy(update={"cached": True})

    async def _write_cache(self, symbol: str, points: int, item: SparklineItem) -> None:
        if self.redis is None or item.error is not None:
            return
        try:
            await self.redis.set(
                self._key(symbol, points),
                json.dumps(item.model_dump(mode="json"), ensure_ascii=False),
                ex=self.ttl_seconds,
            )
        except Exception:
            logging.getLogger(__name__).warning(
                "", extra={"event": "sparkline_cache_write_failed", "symbol": symbol}
            )

    async def _load(self, symbol: str, points: int) -> SparklineItem:
        cached = await self._read_cache(symbol, points)
        if cached is not None:
            return cached
        market = symbol.partition(":")[0]
        try:
            async with asyncio.timeout(PER_SYMBOL_TIMEOUT):
                history = await self.history.get_history(symbol, points, "raw")
        except AppError as exc:
            return self._failed(symbol, market, exc.code, exc.message)
        except TimeoutError:
            return self._failed(symbol, market, "SPARKLINE_TIMEOUT", f"近 {points} 日收盘读取超时")
        except Exception:
            # 异常可能带供应商原文或连接信息，只记录稳定错误码。
            return self._failed(symbol, market, "SPARKLINE_UNAVAILABLE", "近 N 日收盘暂不可用")

        closes = [SparklinePoint(date=bar.date, close=bar.close) for bar in history.bars]
        item = SparklineItem(
            symbol=symbol,
            market=market,
            currency=CURRENCIES[market],
            points=closes,
            point_count=len(closes),
            first_close=closes[0].close if closes else None,
            last_close=closes[-1].close if closes else None,
            period_change_percent=_period_change_percent(closes),
        )
        await self._write_cache(symbol, points, item)
        return item

    @staticmethod
    def _failed(symbol: str, market: str, code: str, message: str) -> SparklineItem:
        return SparklineItem(
            symbol=symbol,
            market=market,
            currency=CURRENCIES[market],
            error=SparklineError(code=code, message=message),
        )


def _period_change_percent(points: list[SparklinePoint]) -> str | None:
    if len(points) < 2:
        return None
    try:
        first = Decimal(points[0].close)
        last = Decimal(points[-1].close)
    except (InvalidOperation, ValueError):
        return None
    if not first.is_finite() or first <= 0 or not last.is_finite():
        return None
    change = (last - first) / first * 100
    # 定点格式化，避免 Decimal 输出 0E-8 这类科学计数法。
    return format(change.quantize(Decimal("0.0001")), "f")
