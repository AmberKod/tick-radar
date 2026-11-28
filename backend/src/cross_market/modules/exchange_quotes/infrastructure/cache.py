"""加密平台股票类标的的独立缓存与预算键。

键前缀 `exchange:` 与现有 `market:` 完全隔离：不共用 50 标的槽位、30 次/分预算、
报价缓存与 SSE 通道。本模块只做缓存与租约，不发布事件（CX 不进现有 SSE）。
"""

from uuid import uuid4

# 租约必须大于 sources.REQUEST_TIMEOUT（15 秒），防请求进行中租约过期导致同标的并发双刷新。
LEASE_SECONDS = 20
BUDGET_KEY = "exchange:upstream:budget"

# 与 market_data 一致：租约 owner（及可选 Worker 进程锁）校验通过才允许覆盖，防失锁迟到写覆盖新值。
PUBLISH = """
if redis.call('get', KEYS[1]) ~= ARGV[1] then return 0 end
if #KEYS == 3 and redis.call('get', KEYS[3]) ~= ARGV[4] then return 0 end
redis.call('set', KEYS[2], ARGV[2], 'EX', ARGV[3])
return 1
"""

RELEASE = """
if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end
return 0
"""

PUBLISH_DIRECT = """
if #KEYS == 2 and redis.call('get', KEYS[2]) ~= ARGV[3] then return 0 end
redis.call('set', KEYS[1], ARGV[1], 'EX', ARGV[2])
return 1
"""

BUDGET = """
local window = math.floor(tonumber(redis.call('TIME')[1]) / 60)
local key = KEYS[1] .. ':' .. window
local count = tonumber(redis.call('get', key) or '0')
if count >= tonumber(ARGV[1]) then return 0 end
redis.call('incr', key)
redis.call('expire', key, 120)
return 1
"""


class ExchangeQuoteCache:
    """独立 Redis 键空间；接口与 RedisQuoteCache 相似但前缀与预算完全分离。"""

    def __init__(self, redis):
        self.redis = redis

    @staticmethod
    def _key(symbol: str) -> str:
        return f"exchange:quote:{symbol}"

    @staticmethod
    def _lease_key(symbol: str) -> str:
        return f"exchange:refresh:{symbol}"

    async def read(self, symbol: str) -> str | None:
        return await self.redis.get(self._key(symbol))

    async def read_many(self, symbols: list[str]) -> list[str | None]:
        return await self.redis.mget([self._key(symbol) for symbol in symbols])

    async def write(
        self,
        symbol: str,
        payload: str,
        owner: str,
        ttl: int = 3600,
        publication_guard: tuple[str, str] | None = None,
    ) -> bool:
        keys = [self._lease_key(symbol), self._key(symbol)]
        arguments = [owner, payload, ttl]
        if publication_guard is not None:
            keys.append(publication_guard[0])
            arguments.append(publication_guard[1])
        return bool(await self.redis.eval(PUBLISH, len(keys), *keys, *arguments))

    async def write_stream(
        self,
        symbol: str,
        payload: str,
        *,
        ttl: int = 3600,
        publication_guard: tuple[str, str] | None = None,
    ) -> bool:
        """WebSocket 实时推送直写独立缓存键，受 Worker 单实例锁保护（不触碰股票 SSE）。"""
        keys = [self._key(symbol)]
        arguments: list[object] = [payload, ttl]
        if publication_guard is not None:
            keys.append(publication_guard[0])
            arguments.append(publication_guard[1])
        return bool(await self.redis.eval(PUBLISH_DIRECT, len(keys), *keys, *arguments))

    async def release(self, symbol: str, owner: str) -> bool:
        return bool(await self.redis.eval(RELEASE, 1, self._lease_key(symbol), owner))

    async def preload(self, symbol: str, payload: str, ttl: int = 3600) -> None:
        """仅供测试预置旧值；生产刷新始终走租约写入。"""
        await self.redis.set(self._key(symbol), payload, ex=ttl)

    async def acquire(self, symbol: str) -> str | None:
        owner = uuid4().hex
        acquired = await self.redis.set(self._lease_key(symbol), owner, nx=True, ex=LEASE_SECONDS)
        return owner if acquired else None

    async def take_budget(self, limit: int) -> bool:
        return bool(await self.redis.eval(BUDGET, 1, BUDGET_KEY, limit))
