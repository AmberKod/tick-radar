"""V2.42 专项：批量近 N 日收盘（迷你走势）服务与契约。"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta

import fakeredis.aioredis
import pytest

from cross_market.apps.api.main import create_app
from cross_market.modules.market_data.application.history_schemas import (
    HistoryBar,
    HistoryResponse,
)
from cross_market.modules.market_data.application.sparkline_schemas import SparklineRequest
from cross_market.modules.market_data.application.sparklines import SparklineService
from cross_market.shared.config import Settings
from cross_market.shared.exceptions import AppError


def _bars(count: int, start: float = 100.0, step: float = 0.5) -> list[HistoryBar]:
    base = date(2026, 11, 1)
    return [
        HistoryBar(
            date=base + timedelta(days=index),
            open=f"{start + step * index:.2f}",
            high=f"{start + step * index + 1:.2f}",
            low=f"{start + step * index - 1:.2f}",
            close=f"{start + step * index:.2f}",
            volume="1000",
        )
        for index in range(count)
    ]


class _FakeHistory:
    def __init__(self, bars=None, error: Exception | None = None, delay: float = 0.0):
        self.bars = bars or {}
        self.error = error
        self.delay = delay
        self.calls: list[tuple[str, int, str]] = []

    async def get_history(self, symbol, limit=120, adjustment="raw", **_kwargs):
        self.calls.append((symbol, limit, adjustment))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        bars = self.bars.get(symbol, [])
        market = symbol.partition(":")[0]
        return HistoryResponse(
            symbol=symbol,
            market=market,
            currency={"CN": "CNY", "HK": "HKD", "US": "USD"}[market],
            adjustment="raw",
            bars=bars,
            requested_limit=limit,
            actual_count=len(bars),
            latest_date=bars[-1].date if bars else None,
            earliest_date=bars[0].date if bars else None,
            checked_at=datetime.now(UTC),
            data_as_of=bars[-1].date if bars else None,
            warnings=[],
            history_complete=len(bars) >= limit,
            coverage_reason="test",
        )


async def test_sparkline_builds_points_and_period_change():
    history = _FakeHistory({"CN:600519": _bars(20)})
    service = SparklineService(history, fakeredis.aioredis.FakeRedis())
    response = await service.get(["CN:600519"], 20)
    assert len(response.items) == 1
    item = response.items[0]
    assert item.symbol == "CN:600519"
    assert item.market == "CN"
    assert item.currency == "CNY"
    assert item.point_count == 20
    assert item.points[0].close == "100.00"
    assert item.last_close == "109.50"
    # (109.50 - 100.00) / 100.00 * 100 = 9.5000，且必须是定点字符串。
    assert item.period_change_percent == "9.5000"
    assert item.error is None
    assert item.cached is False
    assert history.calls == [("CN:600519", 20, "raw")]


async def test_sparkline_cache_hit_marks_cached_and_skips_upstream():
    redis = fakeredis.aioredis.FakeRedis()
    history = _FakeHistory({"US:AAPL": _bars(10)})
    service = SparklineService(history, redis)
    first = (await service.get(["US:AAPL"], 10)).items[0]
    second = (await service.get(["US:AAPL"], 10)).items[0]
    assert first.cached is False
    assert second.cached is True
    assert second.period_change_percent == first.period_change_percent
    assert len(history.calls) == 1


async def test_sparkline_isolates_single_symbol_failure_without_cache():
    redis = fakeredis.aioredis.FakeRedis()
    history = _FakeHistory(
        {"CN:600519": _bars(6)}, error=AppError(503, "HISTORY_UNAVAILABLE", "历史不可用")
    )
    service = SparklineService(history, redis)
    item = (await service.get(["CN:600519"], 6)).items[0]
    assert item.error is not None
    assert item.error.code == "HISTORY_UNAVAILABLE"
    assert item.points == []
    assert item.period_change_percent is None
    assert not await redis.keys("market:sparkline:*")


async def test_sparkline_timeout_and_cache_outage_degrade(monkeypatch):
    from cross_market.modules.market_data.application import sparklines as module

    monkeypatch.setattr(module, "PER_SYMBOL_TIMEOUT", 0.01)
    slow = SparklineService(_FakeHistory({"US:AMD": _bars(5)}, delay=0.1), None)
    item = (await slow.get(["US:AMD"], 5)).items[0]
    assert item.error is not None
    assert item.error.code == "SPARKLINE_TIMEOUT"

    class BrokenRedis:
        async def get(self, *_args, **_kwargs):
            raise ConnectionError("redis down")

        async def set(self, *_args, **_kwargs):
            raise ConnectionError("redis down")

    # 缓存不可用时仍然返回真实收盘序列，不把缓存故障升级成业务失败。
    healthy = SparklineService(_FakeHistory({"US:AMD": _bars(5)}), BrokenRedis())
    ok = (await healthy.get(["US:AMD"], 5)).items[0]
    assert ok.error is None
    assert ok.point_count == 5


async def test_sparkline_rejects_cx_and_dedupes_symbols():
    service = SparklineService(_FakeHistory({"CN:600519": _bars(5)}), None)
    with pytest.raises(ValueError):
        await service.get(["CX:BITGET:PERP:NVDAUSDT"], 5)
    with pytest.raises(ValueError):
        SparklineRequest(symbols=["CX:BINANCE:PERP:NVDAUSDT"], points=5)
    with pytest.raises(ValueError):
        SparklineRequest(symbols=["CN:600519"], points=4)
    with pytest.raises(ValueError):
        SparklineRequest(symbols=[f"US:S{index}" for index in range(21)], points=5)
    response = await service.get(["CN:600519", "CN:600519"], 5)
    assert [item.symbol for item in response.items] == ["CN:600519"]


def test_sparkline_route_registered_in_openapi():
    paths = create_app(Settings()).openapi()["paths"]
    assert "post" in paths["/api/v1/market/sparklines"]
    assert "SparklineResponse" in create_app(Settings()).openapi()["components"]["schemas"]
