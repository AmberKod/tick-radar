"""Alpaca 美股 15 分钟 K 线与盘中指标专项测试。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from cross_market.modules.indicators.application.minute import MinuteIndicatorService
from cross_market.modules.indicators.application.minute_schemas import MinuteIndicatorRequest
from cross_market.modules.market_data.application.minute import MinuteHistoryService
from cross_market.modules.market_data.infrastructure.alpaca_minute import parse_alpaca_bars
from cross_market.modules.market_data.infrastructure.tencent_minute import MinuteSourceFailure
from cross_market.shared.config import Settings
from cross_market.shared.exceptions import AppError


def _alpaca_bars_payload(count: int = 40):
    end = datetime.now(UTC) - timedelta(hours=1)
    bars = []
    for i in range(count):
        ts = end - timedelta(minutes=15 * i)
        base = 140 + i * 0.25
        bars.append(
            {
                "t": ts.isoformat().replace("+00:00", "Z"),
                "o": round(base, 2),
                "h": round(base + 1.2, 2),
                "l": round(base - 0.8, 2),
                "c": round(base + 0.5, 2),
                "v": 10000 + i * 100,
            }
        )
    # 模拟 sort=desc 返回最新在前
    return {"bars": bars, "symbol": "AMD"}


def test_parse_alpaca_bars_valid_and_rejects_bad_order():
    t1 = "2026-11-27T14:30:00Z"
    t2 = "2026-11-27T14:45:00Z"
    payload = json.dumps(
        {
            "bars": [
                {"t": t1, "o": 140.0, "h": 141.5, "l": 139.5, "c": 141.0, "v": 15000},
                {"t": t2, "o": 141.0, "h": 142.0, "l": 140.5, "c": 141.8, "v": 18000},
            ]
        }
    ).encode("utf-8")
    bars = parse_alpaca_bars(payload)
    assert len(bars) == 2
    assert bars[0].open == "140"
    assert bars[1].close == "141.8"
    assert bars[0].timestamp < bars[1].timestamp

    # 非升序必须拒绝
    bad = json.dumps(
        {
            "bars": [
                {"t": t2, "o": 141.0, "h": 142.0, "l": 140.5, "c": 141.8, "v": 18000},
                {"t": t1, "o": 140.0, "h": 141.5, "l": 139.5, "c": 141.0, "v": 15000},
            ]
        }
    ).encode("utf-8")
    with pytest.raises(MinuteSourceFailure):
        parse_alpaca_bars(bad)


async def test_us_minute_requires_alpaca_credentials():
    async with httpx.AsyncClient() as client:
        # 关闭通达信扩展行情，才应回到「未配置 Alpaca 即 422」的旧口径。
        svc = MinuteHistoryService(client, Settings(tdx_ex_enabled=False))
        with pytest.raises(AppError) as exc:
            await svc.get_history("US:AMD", limit=30)
        assert exc.value.status == 422
        assert exc.value.code == "MINUTE_MARKET_UNSUPPORTED"


async def test_us_minute_history_and_indicators_via_alpaca():
    seen_headers: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "data.alpaca.markets"
        assert request.url.path == "/v2/stocks/AMD/bars"
        assert request.url.params.get("timeframe") == "15Min"
        assert request.url.params.get("feed") == "iex"
        seen_headers["key"] = request.headers.get("APCA-API-KEY-ID", "")
        seen_headers["secret"] = request.headers.get("APCA-API-SECRET-KEY", "")
        return httpx.Response(200, json=_alpaca_bars_payload(60))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        settings = Settings(alpaca_api_key="PK-TEST", alpaca_api_secret="SK-TEST")
        hist_svc = MinuteHistoryService(client, settings, alpaca_client=client)
        ind_svc = MinuteIndicatorService(hist_svc)

        res = await ind_svc.calculate_minute(MinuteIndicatorRequest(symbol="US:AMD", limit=20))
        assert seen_headers == {"key": "PK-TEST", "secret": "SK-TEST"}
        assert res.history.market == "US"
        assert res.history.currency == "USD"
        assert res.history.source == "alpaca_minute_iex"
        assert res.history.adjustment == "raw"
        assert res.history.timezone == "America/New_York"
        assert len(res.history.bars) == 20
        assert len(res.points) == 20
        assert res.points[-1].ma is not None
        assert res.points[-1].macd is not None
