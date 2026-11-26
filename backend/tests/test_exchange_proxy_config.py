"""币股专用代理配置兼容与451终止语义，不访问真实平台。

合成代理凭据仅用于脱敏校验；旧环境名继续有效，规范名/显式空值优先，
股票client不共享代理，法律受限响应禁止重试或切换出口。
"""

from contextlib import asynccontextmanager
from pathlib import Path

import fakeredis.aioredis
import httpx
import pytest
from pydantic import SecretStr, ValidationError

from cross_market.apps.api.main import create_app
from cross_market.modules.exchange_quotes.infrastructure.candle_sources import (
    BinanceKlineSource,
    BitgetCandleSource,
)
from cross_market.modules.exchange_quotes.infrastructure.sources import (
    BinanceTickerPriceSource,
    BitgetTickerSource,
    ExchangeSourceFailure,
)
from cross_market.shared.config import Settings

PROXY_NAMES = (
    "TR_EXCHANGE_QUOTE_PROXY_URL",
    "TR_EXCHANGE_QUOTE_PROXY",
    "exchange_quote_proxy_url",
)


@pytest.fixture(autouse=True)
def clear_proxy_environment(monkeypatch):
    for key in PROXY_NAMES:
        monkeypatch.delenv(key, raising=False)


def test_legacy_proxy_environment_is_read_as_secret(monkeypatch):
    raw = "http://qa-user:qa-secret@127.0.0.1:7890"
    monkeypatch.setenv("TR_EXCHANGE_QUOTE_PROXY", raw)
    settings = Settings()
    assert settings.exchange_quote_proxy_url.get_secret_value() == raw
    assert raw not in repr(settings)
    assert "qa-secret" not in settings.model_dump_json()


def test_canonical_name_and_empty_value_override_legacy(monkeypatch):
    monkeypatch.setenv("TR_EXCHANGE_QUOTE_PROXY", "http://127.0.0.1:7890")
    monkeypatch.setenv("TR_EXCHANGE_QUOTE_PROXY_URL", "http://127.0.0.1:7891")
    assert Settings().exchange_quote_proxy_url.get_secret_value() == "http://127.0.0.1:7891"
    monkeypatch.setenv("TR_EXCHANGE_QUOTE_PROXY_URL", "")
    assert Settings().exchange_quote_proxy_url.get_secret_value() == ""


def test_explicit_constructor_field_keeps_precedence(monkeypatch):
    monkeypatch.setenv("TR_EXCHANGE_QUOTE_PROXY_URL", "http://127.0.0.1:7891")
    assert (
        Settings(exchange_quote_proxy_url=SecretStr("")).exchange_quote_proxy_url.get_secret_value()
        == ""
    )
    assert (
        Settings(
            exchange_quote_proxy_url="http://127.0.0.1:7892"
        ).exchange_quote_proxy_url.get_secret_value()
        == "http://127.0.0.1:7892"
    )


@pytest.mark.parametrize(
    "raw", ["", "http://127.0.0.1:7890", "https://proxy.example:8443", "http://u:p@127.0.0.1:7890/"]
)
def test_http_proxy_validation_accepts_supported_values(raw):
    assert Settings(exchange_quote_proxy_url=raw).exchange_quote_proxy_url.get_secret_value() == raw


@pytest.mark.parametrize(
    "raw",
    [
        "socks5://host:7890",
        "http://",
        "http://host:99999",
        "http://host:bad",
        "http://host/path",
        "http://host?secret=qa",
        "http://host#secret",
        "not-a-url",
        "http://[broken",
    ],
)
def test_invalid_proxy_fails_without_exposing_input(raw):
    with pytest.raises(ValidationError) as exc:
        Settings(exchange_quote_proxy_url=raw)
    assert "input_value" not in str(exc.value)
    assert raw not in str(exc.value)


async def test_only_exchange_client_receives_proxy(monkeypatch):
    calls = []

    @asynccontextmanager
    async def client_factory(**kwargs):
        calls.append(kwargs)
        yield object()

    monkeypatch.setattr("cross_market.apps.api.main.httpx.AsyncClient", client_factory)
    # 引擎只构造不连接；Redis仅用于生命周期资源清理。
    redis = fakeredis.aioredis.FakeRedis()
    monkeypatch.setattr("cross_market.apps.api.main.Redis.from_url", lambda *a, **kw: redis)
    settings = Settings(exchange_quote_proxy_url="http://127.0.0.1:7890")
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        assert hasattr(app.state, "exchange_candle_service")
    assert len(calls) == 2
    assert calls[0]["trust_env"] is False and "proxy" not in calls[0]
    assert calls[1]["trust_env"] is False
    assert calls[1]["proxy"] == settings.exchange_quote_proxy_url.get_secret_value()


@pytest.mark.parametrize(
    "kind", ["binance_quote", "bitget_quote", "binance_candle", "bitget_candle"]
)
async def test_http_451_is_explicit_and_never_retried(kind):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(451, json={"code": 0, "msg": "Synthetic legal restriction"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        sources = {
            "binance_quote": BinanceTickerPriceSource(client),
            "bitget_quote": BitgetTickerSource(client),
            "binance_candle": BinanceKlineSource(client),
            "bitget_candle": BitgetCandleSource(client),
        }
        with pytest.raises(ExchangeSourceFailure) as exc:
            if kind.endswith("candle"):
                await sources[kind].fetch("PERP", "QAUSDT", "1m", 5)
            else:
                await sources[kind].fetch("PERP", "QAUSDT")
    assert exc.value.code == "LOCATION_RESTRICTED"
    assert len(seen) == 1, "限制响应后不得重试或换出口"


def test_compose_injects_canonical_name_with_explicit_empty_semantics():
    compose = Path(__file__).resolve().parents[2] / "deploy/docker-compose.yml"
    content = compose.read_text(encoding="utf-8")
    assert (
        "TR_EXCHANGE_QUOTE_PROXY_URL: ${TR_EXCHANGE_QUOTE_PROXY_URL-${TR_EXCHANGE_QUOTE_PROXY:-}}"
        in content
    )
    assert "TR_EXCHANGE_QUOTE_PROXY: ${" not in content
