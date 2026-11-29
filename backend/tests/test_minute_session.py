"""分钟 Bar 的交易时段收敛：边界判定 + 服务层剔除与告警。"""

from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from cross_market.modules.market_calendar.application.service import CalendarService
from cross_market.modules.market_data.application.minute import MinuteHistoryService
from cross_market.modules.market_data.application.minute_schemas import MinuteBar
from cross_market.modules.market_data.domain.session_closure import (
    in_session,
    select_session_bars,
)
from cross_market.shared.config import Settings

SEGMENTS = (
    (
        datetime(2026, 11, 27, 1, 30, tzinfo=UTC),
        datetime(2026, 11, 27, 3, 30, tzinfo=UTC),
    ),
    (
        datetime(2026, 11, 27, 5, 0, tzinfo=UTC),
        datetime(2026, 11, 27, 7, 0, tzinfo=UTC),
    ),
)


def bar(moment: datetime) -> MinuteBar:
    return MinuteBar(
        timestamp=moment,
        source_time_raw=moment.strftime("%Y%m%d%H%M"),
        open="10.00",
        high="10.10",
        low="9.90",
        close="10.05",
        volume="1000",
    )


def test_in_session_excludes_start_includes_end():
    """段起点不包含（否则盘前 Bar 会被当成盘中），段终点包含（11:30 是上午最后一根）。"""
    assert in_session(SEGMENTS[0][0], SEGMENTS) is False
    assert in_session(SEGMENTS[0][1], SEGMENTS) is True
    assert in_session(SEGMENTS[1][0], SEGMENTS) is False
    assert in_session(SEGMENTS[1][1], SEGMENTS) is True
    # 午休空档
    assert in_session(datetime(2026, 11, 27, 4, 0, tzinfo=UTC), SEGMENTS) is False


def test_select_session_bars_three_states():
    bars = [bar(moment) for moment in (SEGMENTS[0][1], datetime(2026, 11, 27, 4, 0, tzinfo=UTC))]

    # 日历不可用 → 全保留，不因日历故障丢行情
    kept, dropped = select_session_bars(bars, lambda _bar: None)
    assert len(kept) == 2 and dropped == 0

    # 明确非交易日 → 全剔除
    kept, dropped = select_session_bars(bars, lambda _bar: ())
    assert len(kept) == 0 and dropped == 2

    # 正常时段 → 只保留段内
    kept, dropped = select_session_bars(bars, lambda _bar: SEGMENTS)
    assert len(kept) == 1 and dropped == 1


@pytest.mark.parametrize(
    ("market", "expected_kept", "expected_dropped"),
    [
        ("CN", 2, 3),
        ("HK", 2, 3),
        ("US", 2, 3),
    ],
)
async def test_service_drops_off_session_bars(market, expected_kept, expected_dropped):
    """用真实交易所日历验证：开盘瞬间、午休、收盘后都被剔除，段末端保留。"""
    calendar = CalendarService()
    await calendar.warmup()
    session_date = date(2026, 11, 27)
    segments = calendar.session_segments(market, session_date)
    assert segments, f"{market} 2026-11-27 应为交易日"
    first, last = segments[0], segments[-1]
    moments = [
        first[0],  # 开盘瞬间（Bar 覆盖的是盘前）
        first[1],  # 上午最后一根
        last[0],  # 下午开盘瞬间 / 午休刚结束
        last[1],  # 收盘最后一根
        last[1] + timedelta(minutes=15),  # 收盘之后
    ]
    bars = [bar(moment) for moment in moments]
    async with httpx.AsyncClient() as client:
        service = MinuteHistoryService(client, Settings(), calendar=calendar)
        result = service._present(
            symbol=f"{market}:TEST",
            limit=10,
            checked_at=datetime.now(UTC),
            bars=bars,
            market=market,
            source_kind="tencent" if market == "CN" else "tdx",
        )
    assert result.actual_count == expected_kept
    assert any("根不落在常规交易时段内" in warning for warning in result.warnings)
    assert result.bars[0].timestamp == first[1]


async def test_service_keeps_bars_when_calendar_missing():
    """未注入日历时退化为纯时间差过滤，不能因为缺日历就少数据。"""
    moments = [SEGMENTS[0][1], SEGMENTS[1][1]]
    bars = [bar(moment) for moment in moments]
    async with httpx.AsyncClient() as client:
        service = MinuteHistoryService(client, Settings())
        result = service._present(
            symbol="CN:TEST",
            limit=10,
            checked_at=datetime.now(UTC),
            bars=bars,
            market="CN",
            source_kind="tencent",
        )
    assert result.actual_count == 2
    assert not any("根不落在常规交易时段内" in warning for warning in result.warnings)


async def test_service_drops_bars_on_non_trading_day():
    """落在休市日的 Bar 应整批剔除（上游异常时兜底）。"""
    bars = [bar(datetime(2026, 11, 28, 2, 0, tzinfo=UTC))]  # 周六
    calendar = CalendarService()
    await calendar.warmup()
    async with httpx.AsyncClient() as client:
        service = MinuteHistoryService(client, Settings(), calendar=calendar)
        result = service._present(
            symbol="CN:TEST",
            limit=10,
            checked_at=datetime.now(UTC),
            bars=bars,
            market="CN",
            source_kind="tencent",
        )
    assert result.actual_count == 0
    assert any("根不落在常规交易时段内" in warning for warning in result.warnings)


async def test_grace_seconds_controls_newest_bar():
    """宽限期默认 900 秒（额外等一根），调到 0 时刚走完的 Bar 立即可见。"""
    recent = datetime.now(UTC) - timedelta(minutes=10)
    bars = [bar(recent)]
    async with httpx.AsyncClient() as client:
        strict = MinuteHistoryService(client, Settings())
        assert strict._present(
            symbol="CN:TEST", limit=10, checked_at=datetime.now(UTC), bars=bars,
            market="CN", source_kind="tencent",
        ).actual_count == 0
        eager = MinuteHistoryService(client, Settings(minute_bar_grace_seconds=0))
        result = eager._present(
            symbol="CN:TEST", limit=10, checked_at=datetime.now(UTC), bars=bars,
            market="CN", source_kind="tencent",
        )
    assert result.actual_count == 1
    assert any("减0秒" in warning for warning in result.warnings)
