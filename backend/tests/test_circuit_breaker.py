"""行情源熔断器专项测试。"""

from __future__ import annotations

import fakeredis.aioredis
import httpx

from cross_market.modules.market_data.application.service import QuoteService
from cross_market.modules.market_data.infrastructure.circuit_breaker import SourceCircuitBreaker
from cross_market.shared.config import Settings

FINNHUB_HOST = "finnhub.io"
TENCENT_HOST = "qt.gtimg.cn"


def _tencent_us(ticker="AAPL", price="228.50", previous="225.00"):
    parts = [""] * 31
    parts[0:5] = ["200", "Apple Inc.", f"{ticker}.OQ", price, previous]
    parts[30] = "2026-11-28 10:30:00"
    return f'v_us{ticker}="{"~".join(parts)}";'


def test_circuit_breaker_lifecycle_open_half_open_and_recover():
    now = [100.0]
    cb = SourceCircuitBreaker(failure_threshold=2, cooldown_seconds=30.0, clock=lambda: now[0])

    assert cb.allow("finnhub_rest") is True
    assert cb.record_failure("finnhub_rest", "PROVIDER_TIMEOUT") is False
    assert cb.allow("finnhub_rest") is True
    assert cb.record_failure("finnhub_rest", "PROVIDER_RATE_LIMIT") is True

    # 冷却期内熔断打开，但其他源不受影响
    assert cb.allow("finnhub_rest") is False
    assert cb.allow("tencent_public") is True
    snap = cb.snapshot()
    assert snap["finnhub_rest"]["status"] == "open"
    assert snap["finnhub_rest"]["last_error_code"] == "PROVIDER_RATE_LIMIT"
    # 只有 allow 探测、从未成功过的源必须保持「无成功证据」，不能被当作可用。
    assert snap["tencent_public"]["successes"] == 0
    assert snap["tencent_public"]["last_success_seconds_ago"] is None

    # 冷却到期进入半开，仅放行 1 次试探请求
    now[0] = 131.0
    assert cb.allow("finnhub_rest") is True
    assert cb.allow("finnhub_rest") is False

    # 半开试探失败立即再次熔断
    assert cb.record_failure("finnhub_rest", "PROVIDER_TIMEOUT") is True
    assert cb.allow("finnhub_rest") is False

    # 再次到期并成功后彻底关闭熔断
    now[0] = 162.0
    assert cb.allow("finnhub_rest") is True
    cb.record_success("finnhub_rest")
    assert cb.allow("finnhub_rest") is True
    recovered = cb.snapshot()["finnhub_rest"]
    assert recovered["status"] == "closed"
    assert recovered["successes"] == 1
    assert recovered["failures"] == 3
    assert recovered["last_success_seconds_ago"] == 0.0


async def test_quote_service_skips_open_finnhub_circuit_and_falls_back_fast():
    finnhub_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal finnhub_calls
        if request.url.host == FINNHUB_HOST:
            finnhub_calls += 1
            return httpx.Response(429, json={"error": "rate limit"})
        if request.url.host == TENCENT_HOST:
            return httpx.Response(200, content=_tencent_us().encode("gb18030"))
        raise AssertionError(f"未预期请求: {request.url}")

    cb = SourceCircuitBreaker(failure_threshold=1, cooldown_seconds=60.0)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        svc = QuoteService(
            client,
            redis,
            Settings(finnhub_api_key="test-key"),
            finnhub_client=client,
            circuit_breaker=cb,
        )
        # 第 1 次触发 Finnhub 429 → 打开熔断并降级到腾讯
        r1 = await svc.get_quotes(["US:AAPL"], refresh=True)
        assert r1.quotes[0].source == "tencent_public"
        assert r1.quotes[0].fallback_used is True
        assert finnhub_calls == 1

        # 清除租约与节流，第 2 次直接跳过 Finnhub 走腾讯（finnhub_calls 不增长）
        svc._attempts.clear()
        await redis.delete("market:refresh:US:AAPL")
        r2 = await svc.get_quotes(["US:AAPL"], refresh=True)
        assert r2.quotes[0].source == "tencent_public"
        assert r2.quotes[0].fallback_used is True
        assert finnhub_calls == 1
