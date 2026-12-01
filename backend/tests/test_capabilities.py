"""数据能力只读契约专项测试（V2.49）。

覆盖：冷启动不冒充可用、前置源熔断后的降级与跳过披露、全部候选不可用、
密钥/代理不泄露，以及端点鉴权。
"""

from __future__ import annotations

import httpx
from fastapi.testclient import TestClient

from cross_market.apps.api.main import create_app
from cross_market.modules.market_data.application.capabilities import build_capabilities
from cross_market.shared.config import Settings


def _breaker(
    *,
    open_sources: dict[str, int] | None = None,
    ok_sources: dict[str, int] | None = None,
):
    """构造熔断快照：open_sources 为冷却秒数，ok_sources 为成功次数。"""
    snapshot: dict[str, dict[str, object]] = {}
    for name, seconds in (open_sources or {}).items():
        snapshot[name] = {
            "status": "open",
            "consecutive_failures": 3,
            "cooldown_remaining_seconds": float(seconds),
            "last_error_code": "PROVIDER_TIMEOUT",
            "successes": 0,
            "failures": 3,
            "last_success_seconds_ago": None,
        }
    for name, successes in (ok_sources or {}).items():
        snapshot[name] = {
            "status": "closed",
            "consecutive_failures": 0,
            "cooldown_remaining_seconds": 0.0,
            "last_error_code": None,
            "successes": successes,
            "failures": 0,
            "last_success_seconds_ago": 12.0,
        }
    return snapshot


def _dataset(response, name: str):
    return next(item for item in response.datasets if item.name == name)


def _market(dataset, market: str):
    return next(item for item in dataset.markets if item.market == market)


def test_cold_start_reports_unknown_instead_of_ok():
    settings = Settings()
    response = build_capabilities(settings, {})

    providers = {item.name: item for item in response.providers}
    # 从未被调用过的源不能提前标成 ok。
    assert providers["tencent_public"].status == "unknown"
    assert providers["tencent_public"].circuit_status == "n/a"
    assert providers["finnhub"].status == "unconfigured"
    assert providers["alpaca_minute_iex"].status == "unconfigured"
    # 通达信没有熔断器接入，同样只能给 unknown。
    assert providers["tdx_mac_ex"].status == "unknown"

    us = _market(_dataset(response, "quote.realtime"), "US")
    assert us.source == "tencent_public"
    assert us.status == "unknown"
    assert us.fallback_from == []
    assert "finnhub" in us.note

    # dataset_markets 必须显式声明，不能从 markets × datasets 推断。
    assert providers["tencent_public"].dataset_markets["kline.minute"] == ["CN"]
    assert providers["tencent_public"].dataset_markets["quote.realtime"] == ["CN", "HK", "US"]

    priorities = {item.name: item.order for item in response.priorities}
    assert priorities["us.realtime"] == ["tencent_public", "sina_public"]
    assert priorities["hk.minute"] == ["tdx_mac_ex"]
    assert priorities["cn.minute"] == ["tencent_public"]


def test_primary_circuit_open_degrades_to_fallback_and_discloses_skip():
    settings = Settings(finnhub_api_key="test-key")
    snapshot = _breaker(
        open_sources={"finnhub_rest": 42},
        ok_sources={"tencent_public": 5, "sina_public": 1},
    )
    response = build_capabilities(settings, snapshot)

    us = _market(_dataset(response, "quote.realtime"), "US")
    assert us.status == "degraded"
    assert us.source == "tencent_public"
    assert us.fallback_from == ["finnhub"]
    assert "finnhub" in us.note

    priorities = {item.name: item.order for item in response.priorities}
    assert priorities["us.realtime"] == ["tencent_public", "sina_public"]

    providers = {item.name: item for item in response.providers}
    assert providers["finnhub"].circuit_status == "open"
    assert providers["finnhub"].status == "degraded"
    assert providers["tencent_public"].status == "ok"
    assert providers["tencent_public"].last_success_seconds_ago == 12.0


def test_all_candidates_open_marks_market_unavailable():
    snapshot = _breaker(open_sources={"tencent_public": 30, "sina_public": 30})
    response = build_capabilities(Settings(), snapshot)

    cn = _market(_dataset(response, "quote.realtime"), "CN")
    assert cn.status == "unavailable"
    assert cn.source is None
    assert cn.note == "候选源全部熔断"
    # 数据集聚合取最严重项，不被其他市场的可用状态掩盖。
    assert _dataset(response, "quote.realtime").status == "unavailable"


def test_capabilities_never_leaks_secrets_or_proxy():
    settings = Settings(
        finnhub_api_key="super-secret-fh-key",
        finnhub_proxy_url="http://host.docker.internal:7890",
        alpaca_api_key="PK-SECRET",
        alpaca_api_secret="SK-SECRET",
        exchange_quote_proxy_url="http://127.0.0.1:7890",
    )
    response = build_capabilities(settings, _breaker(ok_sources={"finnhub_rest": 2}))
    dumped = response.model_dump_json()
    for secret in (
        "super-secret-fh-key",
        "PK-SECRET",
        "SK-SECRET",
        "host.docker.internal",
        "127.0.0.1",
    ):
        assert secret not in dumped

    providers = {item.name: item for item in response.providers}
    assert providers["finnhub"].proxy_configured is True
    assert providers["finnhub"].status == "ok"


def test_capabilities_endpoint_requires_auth():
    app = create_app(Settings(api_token="test-token"))
    with TestClient(app) as client:
        assert client.get("/api/v1/market/capabilities").status_code == 401
        ok = client.get(
            "/api/v1/market/capabilities",
            headers={"Authorization": "Bearer test-token"},
        )
        assert ok.status_code == 200
        body = ok.json()
        assert {item["name"] for item in body["datasets"]} == {
            "quote.realtime",
            "kline.daily",
            "kline.minute",
            "sparkline.daily",
            "cx.quote",
            "cx.kline",
        }
        assert body["priorities"]


async def test_capabilities_does_not_call_upstream():
    """契约构建必须纯读配置与快照：任何上游请求都会让本用例失败。"""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        from fakeredis import aioredis

        from cross_market.modules.market_data.application.service import QuoteService

        svc = QuoteService(
            client,
            aioredis.FakeRedis(decode_responses=True),
            Settings(finnhub_api_key="test-key"),
            finnhub_client=client,
        )
        svc.capabilities()
    assert calls == []
