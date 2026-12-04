from uuid import uuid4

LEASE_SECONDS = 15
QUOTE_CHANNEL = "market:quote.updated"
# 主源与备用源共用同一个每分钟预算桶（按 Redis 日历分钟分桶，不可跨分钟借额度）。
# 额度测算模型直接引用这个常量，避免模型与实现各写一个 30 而对不上。
BATCH_BUDGET_PER_MINUTE = 30

PUBLISH = """
if redis.call('get', KEYS[1]) ~= ARGV[1] then return 0 end
if #KEYS == 3 and redis.call('get', KEYS[3]) ~= ARGV[4] then return 0 end
redis.call('set', KEYS[2], ARGV[2], 'EX', ARGV[3])
redis.call('publish', 'market:quote.updated', KEYS[2])
return 1
"""

BUDGET = """
local window = math.floor(tonumber(redis.call('TIME')[1]) / 60)
local key = KEYS[1] .. ':' .. window
local limit = tonumber(ARGV[1] or '30')
local cost = tonumber(ARGV[2] or '1')
local count = tonumber(redis.call('get', key) or '0')
if count + cost > limit then return 0 end
redis.call('incrby', key, cost)
redis.call('expire', key, 120)
return 1
"""

PUBLISH_DIRECT = """
if #KEYS == 2 and redis.call('get', KEYS[2]) ~= ARGV[3] then return 0 end
redis.call('set', KEYS[1], ARGV[1], 'EX', ARGV[2])
redis.call('publish', 'market:quote.updated', KEYS[1])
return 1
"""


class RedisQuoteCache:
    def __init__(self, redis):
        self.redis = redis

    async def read(self, symbol: str) -> str | None:
        return await self.redis.get(f"market:quote:{symbol}")

    async def read_many(self, symbols: list[str]) -> list[str | None]:
        return await self.redis.mget([f"market:quote:{symbol}" for symbol in symbols])

    async def write(
        self,
        symbol: str,
        payload: str,
        owner: str | None = None,
        ttl: int = 3600,
        publication_guard: tuple[str, str] | None = None,
    ) -> bool:
        if owner is None:
            # 无owner入口仅用于测试预加载；生产刷新始终传入租约owner。
            if publication_guard is not None:
                return False
            await self.redis.set(f"market:quote:{symbol}", payload, ex=ttl)
            return True
        keys = [f"market:refresh:{symbol}", f"market:quote:{symbol}"]
        arguments = [owner, payload, ttl]
        if publication_guard is not None:
            keys.append(publication_guard[0])
            arguments.append(publication_guard[1])
        return bool(await self.redis.eval(PUBLISH, len(keys), *keys, *arguments))

    async def publish_stream_quote(
        self,
        symbol: str,
        payload: str,
        *,
        ttl: int = 3600,
        publication_guard: tuple[str, str] | None = None,
    ) -> bool:
        """WebSocket 实时推送直写共享缓存并广播失效通知，受 Worker 实例锁保护。"""
        keys = [f"market:quote:{symbol}"]
        arguments: list[object] = [payload, ttl]
        if publication_guard is not None:
            keys.append(publication_guard[0])
            arguments.append(publication_guard[1])
        return bool(await self.redis.eval(PUBLISH_DIRECT, len(keys), *keys, *arguments))

    async def acquire(self, symbol: str) -> str | None:
        owner = uuid4().hex
        acquired = await self.redis.set(
            f"market:refresh:{symbol}", owner, nx=True, ex=LEASE_SECONDS
        )
        return owner if acquired else None

    async def take_budget(self) -> bool:
        return bool(
            await self.redis.eval(
                BUDGET, 1, "market:upstream:budget", BATCH_BUDGET_PER_MINUTE, 1
            )
        )

    async def take_finnhub_budget(self, cost: int = 1, limit: int = 50) -> bool:
        if cost <= 0:
            return True
        return bool(await self.redis.eval(BUDGET, 1, "market:upstream:finnhub:budget", limit, cost))
