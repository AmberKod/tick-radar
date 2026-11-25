"""CX K 线的独立缓存/租约/预算键。

与报价键 `exchange:quote:*`、报价预算 `exchange:upstream:budget` 完全隔离：
K 线缓存带 symbol+interval+limit 维度，短 TTL 只防同一图表重复刷新不打爆上游，
不落 MySQL、不发布 SSE、不进入组合/账本/日终。
"""

from uuid import uuid4

from cross_market.modules.exchange_quotes.infrastructure.cache import (
    BUDGET,
    LEASE_SECONDS,
    PUBLISH,
)

CANDLE_TTL_SECONDS = 30
CANDLE_BUDGET_KEY = "exchange:candle:budget"

# 请求结束后按 owner 立即释放租约：租约只用于请求进行中的并发保护，
# 不应让紧接着的强制刷新被 20 秒 TTL 阻塞。
RELEASE = """
if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end
return 0
"""


class ExchangeCandleCache:
    def __init__(self, redis):
        self.redis = redis

    @staticmethod
    def _scope(symbol: str, interval: str, limit: int) -> str:
        return f"{symbol}:{interval}:{limit}"

    @classmethod
    def _key(cls, symbol: str, interval: str, limit: int) -> str:
        return f"exchange:candle:{cls._scope(symbol, interval, limit)}"

    @classmethod
    def _lease_key(cls, symbol: str, interval: str, limit: int) -> str:
        return f"exchange:candle:lease:{cls._scope(symbol, interval, limit)}"

    async def read(self, symbol: str, interval: str, limit: int) -> str | None:
        return await self.redis.get(self._key(symbol, interval, limit))

    async def write(self, symbol: str, interval: str, limit: int, payload: str, owner: str) -> bool:
        keys = [
            self._lease_key(symbol, interval, limit),
            self._key(symbol, interval, limit),
        ]
        return bool(
            await self.redis.eval(PUBLISH, len(keys), *keys, owner, payload, CANDLE_TTL_SECONDS)
        )

    async def acquire(self, symbol: str, interval: str, limit: int) -> str | None:
        owner = uuid4().hex
        acquired = await self.redis.set(
            self._lease_key(symbol, interval, limit), owner, nx=True, ex=LEASE_SECONDS
        )
        return owner if acquired else None

    async def release(self, symbol: str, interval: str, limit: int, owner: str) -> bool:
        return bool(
            await self.redis.eval(RELEASE, 1, self._lease_key(symbol, interval, limit), owner)
        )

    async def take_budget(self, limit: int) -> bool:
        return bool(await self.redis.eval(BUDGET, 1, CANDLE_BUDGET_KEY, limit))
