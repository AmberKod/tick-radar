"""阶段 0 故障注入演练：主源超时 / 限流 / 错误数据 / 双源不可用 / 恢复不抖动。

这不是「降级链路能跑通」的复述，而是把阶段 0 验收里那几项 `[ ]` 演练变成可重复执行的
断言，并且**记录每一轮实际发出了几次上游请求**——额度测算靠的就是这个计数，不是估算。

覆盖：
1. 主源超时 → 同一轮内降级成功，错误码落进熔断器；
2. 主源限流（429）连续三轮 → 熔断打开，第四轮**主源零请求**仍能降级；
3. 冷却后半开探测成功 → 复位，后续轮次只用主源、备用源请求数不再增长（不抖动）；
4. 主源有记录但解析失败 → 不误判成「无记录」，降级补位后清除 INVALID；
5. 双源均不可用 → 保留旧价降 STALE，清除本轮不成立的降级标记；
6. 预算按「每源每轮一次」扣减：正常 1 次、降级 2 次、主源熔断时 1 次。

演练只证明技术链路与调用量口径，不构成实时性、授权或额度达标结论。
"""

import fakeredis.aioredis
import httpx
import pytest

from cross_market.modules.market_data.application.service import QuoteService
from cross_market.modules.market_data.infrastructure.circuit_breaker import SourceCircuitBreaker
from cross_market.shared.config import Settings

TENCENT_HOST = "qt.gtimg.cn"
SINA_HOST = "hq.sinajs.cn"
SYMBOL = "CN:600519"


def tencent_record(price="12.345"):
    parts = [""] * 31
    parts[0:5] = ["1", "演练证券", "600519", price, "10.001"]
    parts[30] = "20261120150000"
    return f'v_sh600519="{"~".join(parts)}";'


def sina_record(price="12.345"):
    parts = [""] * 34
    parts[0], parts[1], parts[2], parts[3] = "演练证券", "10.000", "10.001", price
    parts[30], parts[31] = "2026-11-20", "15:00:00"
    return f'var hq_str_sh600519="{",".join(parts)}";'


class FakeClock:
    """可控单调时钟：熔断冷却期靠它推进，避免测试真的 sleep 60 秒。"""

    def __init__(self, start: float = 1000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class Drill:
    """按主机名注入故障，并记录每个源被真实请求的次数。"""

    def __init__(self, *, tencent="ok", sina="ok"):
        self.tencent = tencent
        self.sina = sina
        self.calls = {TENCENT_HOST: 0, SINA_HOST: 0}

    def handler(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        self.calls[host] += 1
        mode = self.tencent if host == TENCENT_HOST else self.sina
        body = tencent_record() if host == TENCENT_HOST else sina_record()
        if mode == "timeout":
            raise httpx.ReadTimeout("演练：主源超时", request=request)
        if mode == "rate_limit":
            return httpx.Response(429)
        if mode == "http_error":
            return httpx.Response(503)
        if mode == "garbage":
            # 有记录但字段不足：必须落到 INVALID，不能当成「供应商未返回该标的」。
            return httpx.Response(200, content=b'v_sh600519="broken";')
        return httpx.Response(200, content=body.encode("gb18030"))

    @property
    def total(self) -> int:
        return sum(self.calls.values())


async def run_round(svc: QuoteService, redis, symbol: str = SYMBOL):
    """跑一轮采集：清掉租约与进程内节流，模拟下一轮定时任务。"""
    svc._attempts.clear()
    await redis.delete(f"market:refresh:{symbol}")
    return (await svc.get_quotes([symbol], refresh=True)).quotes[0]


async def budget_used(redis) -> int:
    total = 0
    async for key in redis.scan_iter("market:upstream:budget:*"):
        total += int(await redis.get(key) or 0)
    return total


async def build(drill: Drill, breaker: SourceCircuitBreaker | None = None):
    client = httpx.AsyncClient(transport=httpx.MockTransport(drill.handler))
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    svc = QuoteService(
        client,
        redis,
        Settings(market_observation_enabled=True, quote_fallback_enabled=True),
        circuit_breaker=breaker or SourceCircuitBreaker(),
    )
    return client, redis, svc


async def test_drill_primary_timeout_degrades_in_the_same_round():
    """主源超时不能变成「这一轮没数据」：必须同轮降级，且错误码进熔断器。"""
    drill = Drill(tencent="timeout")
    breaker = SourceCircuitBreaker()
    client, redis, svc = await build(drill, breaker)
    async with client, redis:
        quote = await run_round(svc, redis)

    assert quote.source == "sina_public" and quote.fallback_used is True
    assert quote.price == "12.345" and quote.error is None
    assert drill.calls == {TENCENT_HOST: 1, SINA_HOST: 1}
    state = breaker.snapshot()["tencent_public"]
    assert state["last_error_code"] == "PROVIDER_TIMEOUT"
    assert state["failures"] == 1 and state["status"] == "closed"


async def test_drill_rate_limit_trips_breaker_and_stops_requesting_primary():
    """限流连续三轮 → 熔断打开；第四轮主源一次请求都不发，但仍降级成功。"""
    drill = Drill(tencent="rate_limit")
    clock = FakeClock()
    breaker = SourceCircuitBreaker(failure_threshold=3, cooldown_seconds=60.0, clock=clock)
    client, redis, svc = await build(drill, breaker)
    async with client, redis:
        for _ in range(3):
            quote = await run_round(svc, redis)
            assert quote.source == "sina_public" and quote.fallback_used is True

        assert drill.calls[TENCENT_HOST] == 3
        state = breaker.snapshot()["tencent_public"]
        assert state["status"] == "open"
        assert state["last_error_code"] == "PROVIDER_RATE_LIMIT"
        assert state["consecutive_failures"] == 3

        # 第四轮：熔断已开，主源请求数必须停在 3，不能继续每轮打上游。
        quote = await run_round(svc, redis)
        assert quote.source == "sina_public" and quote.price == "12.345"
        assert drill.calls[TENCENT_HOST] == 3
        assert drill.calls[SINA_HOST] == 4


async def test_drill_primary_recovery_does_not_flap():
    """冷却后半开探测成功即复位；之后只用主源，备用源请求数不再增长。"""
    drill = Drill(tencent="rate_limit")
    clock = FakeClock()
    breaker = SourceCircuitBreaker(failure_threshold=3, cooldown_seconds=60.0, clock=clock)
    client, redis, svc = await build(drill, breaker)
    async with client, redis:
        for _ in range(3):
            await run_round(svc, redis)
        assert breaker.snapshot()["tencent_public"]["status"] == "open"

        # 冷却结束、主源恢复：半开探测放行一次。
        clock.advance(61)
        drill.tencent = "ok"
        recovered = await run_round(svc, redis)
        assert recovered.source == "tencent_public"
        assert recovered.fallback_used is False
        assert breaker.snapshot()["tencent_public"]["status"] == "closed"
        assert breaker.snapshot()["tencent_public"]["consecutive_failures"] == 0

        # 恢复后的三轮必须稳定走主源，不能一会儿主源一会儿备用源。
        sina_calls_after_recovery = drill.calls[SINA_HOST]
        tencent_calls_after_recovery = drill.calls[TENCENT_HOST]
        for _ in range(3):
            quote = await run_round(svc, redis)
            assert quote.source == "tencent_public"
            assert quote.fallback_used is False
        assert drill.calls[SINA_HOST] == sina_calls_after_recovery
        assert drill.calls[TENCENT_HOST] == tencent_calls_after_recovery + 3


async def test_drill_invalid_record_is_not_misreported_as_missing():
    """主源有记录但解析失败：先降级补位，不当成「供应商未返回该标的」。"""
    drill = Drill(tencent="garbage")
    client, redis, svc = await build(drill)
    async with client, redis:
        rescued = await run_round(svc, redis)

    assert rescued.source == "sina_public" and rescued.fallback_used is True
    assert rescued.quality_status != "INVALID"
    assert rescued.price == "12.345"


async def test_drill_invalid_record_without_any_price_is_invalid():
    """两源都是坏记录、且此前没有任何可用价：落 INVALID，不补零、不冒充 STALE。"""
    drill = Drill(tencent="garbage", sina="garbage")
    client, redis, svc = await build(drill)
    async with client, redis:
        broken = await run_round(svc, redis)

    assert broken.quality_status == "INVALID"
    assert broken.error is not None and broken.error.code == "INVALID_PROVIDER_RECORD"
    assert broken.price is None


async def test_drill_both_sources_down_keeps_last_price_as_stale():
    """双源均不可用：旧价保留但降 STALE，并且清除本轮已不成立的降级标记。"""
    drill = Drill()
    client, redis, svc = await build(drill)
    async with client, redis:
        first = await run_round(svc, redis)
        assert first.price == "12.345" and first.fallback_used is False

        drill.tencent = "http_error"
        drill.sina = "http_error"
        degraded = await run_round(svc, redis)

    assert degraded.price == "12.345"  # 旧价保留，不补零、不丢数
    assert degraded.quality_status == "STALE"
    assert degraded.fallback_used is False
    assert degraded.error is not None and degraded.error.code == "PROVIDER_HTTP_ERROR"
    assert not any("已降级到新浪公开候选源" in warning for warning in degraded.warnings)


@pytest.mark.parametrize(
    "tencent_mode,expected_cost,expected_primary_calls,expected_fallback_calls",
    [
        ("ok", 1, 1, 0),  # 主源成功：只扣主源一次，备用源不发请求
        ("http_error", 2, 1, 1),  # 降级：主源 + 备用源各一次
        ("circuit_open", 1, 0, 1),  # 主源熔断：不发请求也不扣预算，只扣备用源
    ],
)
async def test_drill_budget_is_charged_once_per_source_per_round(
    tencent_mode, expected_cost, expected_primary_calls, expected_fallback_calls
):
    """预算口径：每源每轮最多扣一次；熔断时连预算都不该扣。"""
    drill = Drill(tencent="ok" if tencent_mode == "circuit_open" else tencent_mode)
    breaker = SourceCircuitBreaker(failure_threshold=1, cooldown_seconds=60.0)
    if tencent_mode == "circuit_open":
        breaker.record_failure("tencent_public", "PROVIDER_RATE_LIMIT")
        assert breaker.allow("tencent_public") is False
    client, redis, svc = await build(drill, breaker)
    async with client, redis:
        await run_round(svc, redis)
        used = await budget_used(redis)

    assert used == expected_cost
    assert drill.calls[TENCENT_HOST] == expected_primary_calls
    assert drill.calls[SINA_HOST] == expected_fallback_calls
