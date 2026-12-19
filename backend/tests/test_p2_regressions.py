"""代码审计 P2 批次回归测试集。"""

from __future__ import annotations

import time
from unittest.mock import MagicMock

import httpx
import pytest

from cross_market.apps.worker.task_registry import registered_tasks
from cross_market.modules.exchange_account.infrastructure.binance_private import (
    BinancePrivateSource,
)
from cross_market.modules.exchange_account.infrastructure.bitget_private import (
    ExchangeAccountFailure,
)
from cross_market.modules.exchange_quotes.domain.quotes import (
    ExchangeRecordError,
    parse_bitget_ticker,
)
from cross_market.modules.market_data.application.capabilities import build_capabilities
from cross_market.modules.market_data.application.service import QuoteService
from cross_market.modules.system.application.channel_settings import (
    _validate_feishu_url,
    _validate_telegram,
)
from cross_market.shared.config import Settings
from cross_market.shared.exceptions import AppError


def test_tdx_fallback_appears_in_sources_health_and_capabilities():
    """启用 quote_fallback_source=tdx 时，健康页与能力矩阵应展示 tdx 且停用 sina_public。"""
    settings = Settings(quote_fallback_source="tdx", quote_fallback_enabled=True)
    svc = QuoteService(None, None, settings)
    health = {item.name: item for item in svc.sources_health().sources}
    assert health["tdx"].enabled is True
    assert health["sina_public"].enabled is False

    caps = build_capabilities(settings, {})
    providers = {item.name: item for item in caps.providers}
    assert providers["tdx"].enabled is True
    assert providers["sina_public"].enabled is False
    priorities = {item.name: item.order for item in caps.priorities}
    assert "tdx" in priorities["cn.realtime"]
    assert "sina_public" not in priorities["cn.realtime"]


async def test_binance_private_error_classification_and_midpoint_clock():
    """-1022 归类为 AUTH_FAILED；非 JSON 502 归类为 PROVIDER_HTTP_ERROR 而非 INVALID。"""
    responses = [
        httpx.Response(200, json={"serverTime": int(time.time() * 1000)}),
        httpx.Response(
            400, json={"code": -1022, "msg": "Signature for this request is not valid."}
        ),
        httpx.Response(502, text="<html>Bad Gateway</html>"),
    ]
    index = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal index
        resp = responses[index]
        index += 1
        return resp

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        src = BinancePrivateSource(client, api_key="k", api_secret="s")
        await src._sync_clock("https://fapi.binance.com", "/fapi/v1/time")
        with pytest.raises(ExchangeAccountFailure) as auth_err:
            await src._request("https://fapi.binance.com", "/fapi/v2/positionRisk", {})
        assert auth_err.value.code == "AUTH_FAILED"

        with pytest.raises(ExchangeAccountFailure) as gateway_err:
            await src._request("https://fapi.binance.com", "/fapi/v2/positionRisk", {})
        assert gateway_err.value.code == "PROVIDER_HTTP_ERROR"


def test_channel_settings_rejects_empty_telegram_and_malformed_url_with_422():
    """Telegram 全空拒绝；畸形端口 URL 返回 422 AppError 而非未捕获 ValueError。"""
    with pytest.raises(AppError) as empty_tg:
        _validate_telegram("", "", "")
    assert empty_tg.value.status == 422

    with pytest.raises(AppError) as bad_port:
        _validate_feishu_url("https://open.feishu.cn:abc/open-apis/bot/v2/hook/123")
    assert bad_port.value.status == 422


def test_bitget_rest_ticker_rejects_missing_price():
    """Bitget 单标的 REST 解析缺失 lastPr 时必须拒绝，不缓存 price=None 的新鲜记录。"""
    with pytest.raises(ExchangeRecordError):
        parse_bitget_ticker(
            "TSLAUSDT",
            {"code": "00000", "msg": "success", "data": [{"symbol": "TSLAUSDT", "lastPr": ""}]},
        )


def test_daily_snapshot_not_registered_when_market_observation_disabled():
    """关闭 TR_MARKET_OBSERVATION_ENABLED 时，daily_snapshot 与健康页一致均不注册。"""
    settings = Settings(market_observation_enabled=False, daily_snapshot_enabled=True)
    tasks = registered_tasks(
        session_factory=MagicMock(),
        quote_service=MagicMock(),
        calendar=MagicMock(),
        settings=settings,
    )
    names = [getattr(task.func, "__name__", "") for task in tasks]
    assert "daily_snapshot" not in names
