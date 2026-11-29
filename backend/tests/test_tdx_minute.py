"""V2.44 专项：通达信扩展行情（MAC-EX 7727）港美 15 分钟 K 的时间归一与接入。"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import httpx
import pandas as pd
import pytest

from cross_market.modules.market_data.application.minute import MinuteHistoryService
from cross_market.modules.market_data.application.minute_schemas import MinuteBar
from cross_market.modules.market_data.infrastructure.tdx_ex_minute import (
    TdxExMinuteSource,
    _hk_timestamp,
    _price,
    _us_timestamp,
    _volume,
)
from cross_market.shared.config import Settings


def test_us_timestamp_winter_and_summer():
    # 上游 11-27 02:00（北京时钟）实为美东 11-27 13:00（EST，半日市收盘）。
    assert _us_timestamp(date(2026, 11, 27), time(2, 0)) == datetime(
        2026, 11, 27, 18, 0, tzinfo=UTC
    )
    # 夏令时：北京 01:00 对应美东 13:00 EDT = 17:00Z；02:00 即 14:00 EDT = 18:00Z。
    assert _us_timestamp(date(2026, 7, 1), time(1, 0)) == datetime(2026, 7, 1, 17, 0, tzinfo=UTC)
    assert _us_timestamp(date(2026, 7, 1), time(2, 0)) == datetime(2026, 7, 1, 18, 0, tzinfo=UTC)
    # 晚间标签（北京 22:30 = 美东 09:30 开盘）。
    assert _us_timestamp(date(2026, 11, 27), time(22, 30)) == datetime(
        2026, 11, 27, 14, 30, tzinfo=UTC
    )


def test_hk_timestamp_and_numeric_normalization():
    assert _hk_timestamp(date(2026, 11, 27), time(16, 0)) == datetime(
        2026, 11, 27, 8, 0, tzinfo=UTC
    )
    # float32 尾数噪声必须量化，避免前端末位抖动。
    assert _price(336.6400146484375) == "336.64"
    assert _volume(12.5, market="HK") == "1250.0"
    assert _volume(12.5, market="US") == "12.5"


class _FakeTdxClient:
    def goods_kline(self, market, code, period, count):
        return pd.DataFrame(
            [
                {
                    "datetime": datetime(2026, 11, 27, 16, 0),
                    "open": 351.0,
                    "high": 352.5,
                    "low": 350.8,
                    "close": 352.0,
                    "vol": 12.5,
                    "amount": 4400.0,
                },
                {
                    "datetime": datetime(2026, 11, 27, 10, 15),
                    "open": 341.2,
                    "high": 342.0,
                    "low": 340.9,
                    "close": 341.8,
                    "vol": 8.0,
                    "amount": 2734.0,
                },
                # 同一时间戳重复下发：只保留最后一根。
                {
                    "datetime": datetime(2026, 11, 27, 16, 0),
                    "open": 351.0,
                    "high": 352.6,
                    "low": 350.8,
                    "close": 352.1,
                    "vol": 13.0,
                    "amount": 4576.0,
                },
            ]
        )


async def test_source_normalizes_sorts_dedupes_and_scales_volume(monkeypatch):
    source = TdxExMinuteSource(["127.0.0.1"], timeout=1)
    monkeypatch.setattr(source, "_connect", lambda: _FakeTdxClient())
    bars = await source.fetch("HK:00700", 10)
    assert len(bars) == 2
    assert bars[0].timestamp == datetime(2026, 11, 27, 2, 15, tzinfo=UTC)  # 10:15 北京
    assert bars[-1].timestamp == datetime(2026, 11, 27, 8, 0, tzinfo=UTC)  # 16:00 北京
    assert bars[-1].close == "352.1"  # 去重保留后到的一根
    assert bars[-1].volume == "1300.0"  # 港股 ×100


class _FakeTdxSource:
    async def fetch(self, symbol, limit=320):
        base = datetime.now(UTC) - timedelta(minutes=45)
        price = "352.0" if symbol.startswith("HK:") else "358.54"
        return [
            MinuteBar(
                timestamp=base,
                source_time_raw="20261127160000",
                open=price,
                high=price,
                low=price,
                close=price,
                volume="1000",
            ),
            MinuteBar(
                timestamp=base + timedelta(minutes=15),
                source_time_raw="20261127161500",
                open=price,
                high=price,
                low=price,
                close=price,
                volume="1200",
            ),
        ]


async def test_hk_and_us_minute_route_to_tdx_with_explicit_labels():
    async with httpx.AsyncClient() as client:
        service = MinuteHistoryService(
            client,
            Settings(tdx_ex_enabled=True),
            tdx_source=_FakeTdxSource(),
        )
        hk = await service.get_history("HK:00700", 10)
        assert (hk.market, hk.currency, hk.timezone) == ("HK", "HKD", "Asia/Hong_Kong")
        assert hk.source == "tdx_mac_ex"
        assert hk.timestamp_semantics == "SESSION_DATE_WITH_BEIJING_CLOCK_NORMALIZED"
        assert hk.actual_count == 2
        assert any("700 根" in warning for warning in hk.warnings)

        us = await service.get_history("US:AAPL", 10)
        assert (us.market, us.currency, us.timezone) == ("US", "USD", "America/New_York")
        assert us.source == "tdx_mac_ex"


async def test_hk_is_rejected_when_tdx_disabled():
    async with httpx.AsyncClient() as client:
        service = MinuteHistoryService(client, Settings(tdx_ex_enabled=False))
        with pytest.raises(Exception) as failure:
            await service.get_history("HK:00700", 10)
        assert getattr(failure.value, "code", "") == "MINUTE_MARKET_UNSUPPORTED"
