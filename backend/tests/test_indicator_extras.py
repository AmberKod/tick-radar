"""RSI 与 BOLL：领域公式、独立 pandas 参考比对，以及“未请求时原行为不变”的回归。"""

import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pandas as pd
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from cross_market.modules.indicators.application.minute import MinuteIndicatorService
from cross_market.modules.indicators.application.minute_schemas import MinuteIndicatorRequest
from cross_market.modules.indicators.application.schemas import (
    IndicatorExtraParameters,
    IndicatorRequest,
)
from cross_market.modules.indicators.application.service import IndicatorService
from cross_market.modules.indicators.domain.calculations import (
    Bar,
    ExtraParams,
    calculate_extras,
)
from cross_market.modules.indicators.interfaces.router import router
from cross_market.modules.market_data.application.history_schemas import HistoryBar, HistoryResponse
from cross_market.modules.market_data.application.minute_schemas import (
    MinuteBar,
    MinuteHistoryResponse,
)
from cross_market.shared.exceptions import register_exception_handlers


def make_bars(values):
    return [
        Bar(date(2025, 1, 1) + timedelta(days=i), Decimal(str(v)), Decimal(str(v)), Decimal(str(v)))
        for i, v in enumerate(values)
    ]


def daily_history(count=200):
    bars = [
        HistoryBar(
            date=date(2025, 1, 1) + timedelta(days=i),
            open=str(20 + i * 7 % 19),
            high=str(22 + i * 7 % 19),
            low=str(19 + i * 7 % 19),
            close=str(21 + i * 7 % 19),
            volume="100",
        )
        for i in range(count)
    ]
    return HistoryResponse(
        symbol="US:AAPL",
        market="US",
        currency="USD",
        adjustment="qfq",
        bars=bars,
        requested_limit=count,
        actual_count=count,
        latest_date=bars[-1].date if bars else None,
        earliest_date=bars[0].date if bars else None,
        checked_at=datetime(2026, 1, 1, tzinfo=UTC),
        data_as_of=bars[-1].date if bars else None,
        warnings=[],
        history_complete=True,
        coverage_reason="源覆盖",
    )


def minute_history(count):
    start = datetime(2026, 11, 1, tzinfo=UTC)
    bars = [
        MinuteBar(
            timestamp=start + timedelta(minutes=15 * index),
            source_time_raw="202611010945",
            open="10",
            high=str(12 + index % 3),
            low="9",
            close=str(10 + index % 3),
            volume="123",
        )
        for index in range(count)
    ]
    return MinuteHistoryResponse(
        symbol="CN:600519",
        bars=bars,
        requested_limit=count,
        actual_count=count,
        bar_grace_seconds=900,
        earliest_timestamp=bars[0].timestamp if bars else None,
        latest_timestamp=bars[-1].timestamp if bars else None,
        data_as_of=bars[-1].timestamp if bars else None,
        checked_at=datetime.now(UTC),
        history_complete=True,
        coverage_reason="测试",
        warnings=[],
    )


def test_rsi_hand_values_seed_wilder_and_edges():
    # 涨跌 +1,+1,-1：n=3 时种子为平均涨 2/3、平均跌 1/3，RSI=66.666…
    points = calculate_extras(make_bars([10, 11, 12, 11, 13]), ExtraParams(3, 2, Decimal(2)))
    assert [point.rsi for point in points[:3]] == [None, None, None]
    assert points[3].rsi == "66.6666666667"
    # 第 5 根涨 2：平均涨=(2*2/3+2)/3=10/9，平均跌=(2*1/3)/3=2/9，RSI=100*10/12。
    assert points[4].rsi == "83.3333333333"
    # 全涨为 100，全跌为 0，完全不动取中性 50。
    assert calculate_extras(make_bars([1, 2, 3, 4]), ExtraParams(3, 2, Decimal(2)))[3].rsi == (
        "100.0000000000"
    )
    assert calculate_extras(make_bars([4, 3, 2, 1]), ExtraParams(3, 2, Decimal(2)))[3].rsi == (
        "0.0000000000"
    )
    assert calculate_extras(make_bars([5, 5, 5, 5]), ExtraParams(3, 2, Decimal(2)))[3].rsi == (
        "50.0000000000"
    )


def test_boll_population_std_and_flat_window():
    # 收盘 2,4,6：均值 4，总体方差 8/3，标准差 1.6329931619，倍数 2。
    points = calculate_extras(make_bars([2, 4, 6]), ExtraParams(2, 3, Decimal(2)))
    assert points[1].boll_mid is None
    assert points[2].boll_mid == "4.0000000000"
    assert points[2].boll_upper == "7.2659863237"
    assert points[2].boll_lower == "0.7340136763"
    flat = calculate_extras(make_bars([7, 7, 7]), ExtraParams(2, 3, Decimal("1.5")))[2]
    assert flat.boll_mid == flat.boll_upper == flat.boll_lower == "7.0000000000"
    # 下轨可以为负：不截断，如实输出。
    wide = calculate_extras(make_bars([1, 100]), ExtraParams(2, 2, Decimal(5)))[1]
    assert Decimal(wide.boll_lower) < 0


def test_independent_pandas_reference():
    values = [100 + (i * 7 % 19) + (i % 5) * 0.25 for i in range(120)]
    bars = make_bars(values)
    closes = pd.Series(values)
    for rsi_period, boll_period, multiplier in ((14, 20, "2"), (6, 10, "1.5"), (3, 5, "2.5")):
        change = closes.diff()
        gain, loss = change.clip(lower=0), (-change).clip(lower=0)

        def wilder(series, period=rsi_period):
            seeded = series.iloc[period:].copy()
            seeded.iloc[0] = series.iloc[1 : period + 1].mean()
            return seeded.ewm(alpha=1 / period, adjust=False).mean().reindex(series.index)

        average_gain, average_loss = wilder(gain), wilder(loss)
        rsi = 100 * average_gain / (average_gain + average_loss)
        mid = closes.rolling(boll_period).mean()
        std = closes.rolling(boll_period).std(ddof=0)
        reference = {
            "rsi": rsi,
            "boll_mid": mid,
            "boll_upper": mid + float(multiplier) * std,
            "boll_lower": mid - float(multiplier) * std,
        }
        result = calculate_extras(bars, ExtraParams(rsi_period, boll_period, Decimal(multiplier)))
        assert [point.date for point in result] == [bar.day for bar in bars]
        for index, point in enumerate(result):
            for name, series in reference.items():
                actual, expected = getattr(point, name), series.iloc[index]
                if pd.isna(expected):
                    assert actual is None, (name, index)
                else:
                    assert float(actual) == pytest.approx(expected, abs=1e-8), (name, index)


def test_prefix_stable_context_independent_and_validation():
    bars = make_bars([100 + (i * 7 % 19) for i in range(60)])
    full = calculate_extras(bars)
    assert calculate_extras(bars[:40]) == full[:40]
    with localcontext() as context:
        context.prec = 5
        assert calculate_extras(bars) == full
    for arguments in (
        (1, 20, Decimal(2)),
        (121, 20, Decimal(2)),
        (14, True, Decimal(2)),
        (14, 20, Decimal("0.05")),
        (14, 20, Decimal("5.01")),
        (14, 20, 2),
        (14, 20, Decimal("NaN")),
    ):
        with pytest.raises(ValueError):
            ExtraParams(*arguments)
    with pytest.raises(ValueError):
        calculate_extras(list(reversed(bars)))
    assert calculate_extras([]) == []


@pytest.mark.parametrize(
    "changes",
    [
        {"rsi_period": 1},
        {"rsi_period": "14"},
        {"boll_period": 121},
        {"boll_multiplier": 2},
        {"boll_multiplier": "0.05"},
        {"boll_multiplier": "5.5"},
        {"boll_multiplier": "2.123"},
        {"boll_multiplier": "1e1"},
        {"boll_multiplier": "-1"},
        {"unexpected": 1},
    ],
)
def test_extra_parameters_schema_rejects_invalid(changes):
    with pytest.raises(ValidationError):
        IndicatorExtraParameters(**changes)
    assert IndicatorExtraParameters().model_dump() == {
        "rsi_period": 14,
        "boll_period": 20,
        "boll_multiplier": "2",
    }


async def test_daily_without_extras_is_unchanged_and_with_extras_aligned():
    source = daily_history(300)
    reader = SimpleNamespace(get_history=AsyncMock(return_value=source))
    service = IndicatorService(reader)
    plain = await service.calculate_daily(IndicatorRequest(symbol="US:AAPL", limit=120))
    # 未请求时：预取根数、算法版本、参数摘要与告警均保持原行为，且没有 extras。
    reader.get_history.assert_awaited_once_with("US:AAPL", 190, "raw")
    assert plain.extras is None and plain.algorithm_version == "daily-v1"
    assert not any("RSI" in warning for warning in plain.warnings)

    reader.get_history.reset_mock()
    request = IndicatorRequest(
        symbol="US:AAPL", limit=120, extras={"rsi_period": 14, "boll_multiplier": "2.5"}
    )
    response = await service.calculate_daily(request)
    # RSI14 需要 71 根预热，超过主指标的 70 根，预取随之扩大。
    reader.get_history.assert_awaited_once_with("US:AAPL", 191, "raw")
    assert response.parameter_hash == plain.parameter_hash
    assert response.algorithm_version == "daily-v1"
    assert response.warmup_requested == 70
    extras = response.extras
    assert extras.algorithm_version == "daily-extras-v1" and extras.warmup_requested == 71
    assert [p.date for p in extras.points] == [p.date for p in response.points]
    assert len(extras.points) == 120 and all(p.rsi and p.boll_mid for p in extras.points)
    canonical = json.dumps(request.extras.model_dump(), sort_keys=True, separators=(",", ":"))
    assert extras.parameter_hash == hashlib.sha256(canonical.encode()).hexdigest()
    assert extras.parameters.boll_multiplier == "2.5" and extras.formula_notes
    assert any("扩大了预取历史" in warning for warning in response.warnings)
    # 同一批 Bar 直接算领域函数，结果必须逐点一致。
    bars = [
        Bar(item.date, Decimal(item.high), Decimal(item.low), Decimal(item.close))
        for item in source.bars
    ]
    direct = calculate_extras(bars, ExtraParams(14, 20, Decimal("2.5")))[-120:]
    assert [p.rsi for p in extras.points] == [p.rsi for p in direct]
    assert [p.boll_upper for p in extras.points] == [p.boll_upper for p in direct]


async def test_daily_extras_short_history_warns_and_keeps_nulls():
    reader = SimpleNamespace(get_history=AsyncMock(return_value=daily_history(10)))
    response = await IndicatorService(reader).calculate_daily(
        IndicatorRequest(symbol="US:AAPL", limit=120, extras={})
    )
    assert len(response.extras.points) == 10
    assert all(point.rsi is None and point.boll_mid is None for point in response.extras.points)
    assert any("RSI/BOLL预热不足" in warning for warning in response.warnings)


async def test_minute_extras_cap_alignment_and_unchanged_default():
    reader = AsyncMock()
    reader.get_history.return_value = minute_history(320)
    service = MinuteIndicatorService(reader)
    plain = await service.calculate_minute(MinuteIndicatorRequest(symbol="CN:600519", limit=120))
    reader.get_history.assert_awaited_once_with("CN:600519", 190)
    assert plain.extras is None and plain.algorithm_version == "m15-v1"

    reader.get_history.reset_mock()
    response = await service.calculate_minute(
        MinuteIndicatorRequest(
            symbol="CN:600519", limit=250, extras={"rsi_period": 120, "boll_period": 30}
        )
    )
    # RSI120 期望 601 根预热，受 320 根合同上限限制并如实告警。
    reader.get_history.assert_awaited_once_with("CN:600519", 320)
    extras = response.extras
    assert extras.algorithm_version == "m15-extras-v1" and extras.warmup_requested == 601
    assert [p.timestamp for p in extras.points] == [p.timestamp for p in response.points]
    assert any("RSI/BOLL预热不足" in warning for warning in response.warnings)
    assert extras.points[-1].boll_mid is not None


async def test_http_contract_accepts_and_validates_extras():
    from cross_market.shared.config import Settings

    app = FastAPI()
    app.state.settings = Settings(api_token="test-token")
    register_exception_handlers(app)
    app.include_router(router)
    app.state.indicator_service = IndicatorService(
        SimpleNamespace(get_history=AsyncMock(return_value=daily_history(200)))
    )
    minute_reader = AsyncMock()
    minute_reader.get_history.return_value = minute_history(200)
    app.state.minute_indicator_service = MinuteIndicatorService(minute_reader)
    auth = {"Authorization": "Bearer test-token"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (
            await client.post("/api/v1/indicators/daily", json={"symbol": "US:AAPL"})
        ).status_code == 401
        plain = await client.post(
            "/api/v1/indicators/daily", json={"symbol": "US:AAPL"}, headers=auth
        )
        assert plain.status_code == 200 and plain.json()["extras"] is None
        daily = await client.post(
            "/api/v1/indicators/daily", json={"symbol": "US:AAPL", "extras": {}}, headers=auth
        )
        body = daily.json()
        assert daily.status_code == 200 and body["algorithm_version"] == "daily-v1"
        assert body["extras"]["algorithm_version"] == "daily-extras-v1"
        assert isinstance(body["extras"]["points"][-1]["rsi"], str)
        minute = await client.post(
            "/api/v1/indicators/minute",
            json={"symbol": "CN:600519", "extras": {"boll_multiplier": "1.5"}},
            headers=auth,
        )
        assert minute.status_code == 200
        assert minute.json()["extras"]["points"][-1]["timestamp"].endswith("Z")
        for extras in ({"rsi_period": 1}, {"boll_multiplier": 2}, {"bars": []}):
            failure = await client.post(
                "/api/v1/indicators/daily",
                json={"symbol": "US:AAPL", "extras": extras},
                headers=auth,
            )
            assert failure.status_code == 422 and failure.json()["code"] == "VALIDATION_ERROR"
