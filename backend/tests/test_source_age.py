from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from cross_market.modules.alerts.application.evaluation import sample_for
from cross_market.modules.market_calendar.application.schemas import CalendarState
from cross_market.modules.market_data.application.schemas import QuoteDTO
from cross_market.modules.market_data.application.service import QuoteService
from cross_market.modules.market_data.domain.quotes import source_time_age, source_time_status

NOW = datetime(2026, 11, 23, 2, 0, tzinfo=UTC)


def make_quote(market="CN", **changes):
    defaults = {
        "symbol": f"{market}:600519" if market == "CN" else f"{market}:00700",
        "market": market,
        "currency": {"CN": "CNY", "HK": "HKD", "US": "USD"}[market],
        "provider_symbol": "sh600519" if market == "CN" else "hk00700",
        "price": "10",
        "prev_close": "9",
        "received_at": NOW,
        "quality_status": "UNKNOWN",
    }
    return QuoteDTO(**(defaults | changes))


def test_source_age_boundaries_and_status():
    assert source_time_age("CN", NOW - timedelta(seconds=180), NOW) == 180
    assert source_time_status(180) == "RECENT"
    stale_age = source_time_age("HK", NOW - timedelta(seconds=180.001), NOW)
    assert source_time_status(stale_age) == "STALE"
    assert source_time_age("CN", NOW + timedelta(seconds=5), NOW) == -5
    assert source_time_status(-5) == "RECENT"
    future_age = source_time_age("HK", NOW + timedelta(seconds=5.001), NOW)
    assert source_time_status(future_age) == "FUTURE"


@pytest.mark.parametrize(
    "market,timestamp,checked_at",
    [
        ("US", NOW, NOW),
        ("CN", None, NOW),
        ("HK", datetime(2026, 11, 23, 10, 0), NOW),
        ("CN", NOW, datetime(2026, 11, 23, 2, 0)),
    ],
)
def test_source_age_unknown_for_untrusted_or_naive_times(market, timestamp, checked_at):
    assert source_time_age(market, timestamp, checked_at) is None
    assert source_time_status(None) == "UNKNOWN"


def test_source_age_uses_timezone_offsets_across_dst():
    before = datetime(2026, 11, 1, 1, 30, tzinfo=ZoneInfo("America/New_York"), fold=0)
    after = datetime(2026, 11, 1, 1, 30, tzinfo=ZoneInfo("America/New_York"), fold=1)
    assert source_time_age("CN", before, after) == 3600


def test_declared_delay_basis_is_accepted_for_non_cn_hk_markets():
    """美股原本只认 UTC_EXPLICIT；声明延迟得到的来源时间同样可比较，否则 15 分钟
    延迟的报价会因为「算不出龄」而看起来和实时价一样新。"""
    stamp = NOW - timedelta(seconds=900)
    assert source_time_age("US", stamp, NOW, timezone_basis="SOURCE_DECLARED_DELAY") == 900
    assert source_time_status(900) == "STALE"
    # 其他未核验基准仍然算不出龄，不能被顺手放宽。
    assert source_time_age("US", stamp, NOW, timezone_basis="MARKET_INFERRED") is None
    assert source_time_age("US", stamp, NOW, timezone_basis="UNAVAILABLE") is None


def present(quote, state="REGULAR_SESSION", checked_at=NOW):
    class Calendar:
        def get_status(self, exchange, checked):
            return SimpleNamespace(
                state=CalendarState(state),
                reason="测试日历状态",
                basis="TEST",
            )

    return QuoteService.present(SimpleNamespace(calendar=Calendar()), quote, checked_at)


def test_present_calculates_source_age_even_outside_regular_session():
    old = make_quote(
        market_timestamp=NOW - timedelta(seconds=181),
        timestamp_timezone_basis="MARKET_INFERRED",
    )
    result = present(old, "CLOSED")
    assert result.source_age_seconds == 181
    assert result.source_time_status == "STALE"
    assert result.quality_status == "MARKET_CLOSED"
    assert not any("常规交易时段" in warning for warning in result.warnings)


@pytest.mark.parametrize("state", ["LUNCH_BREAK", "OUTSIDE_REGULAR_SESSION", "CLOSED"])
def test_source_old_does_not_degrade_quality_outside_regular_session(state):
    quote = make_quote(
        market_timestamp=NOW - timedelta(seconds=181), timestamp_timezone_basis="MARKET_INFERRED"
    )
    result = present(quote, state)
    assert result.source_time_status == "STALE"
    assert result.quality_status == ("MARKET_CLOSED" if state == "CLOSED" else "UNKNOWN")


@pytest.mark.parametrize(
    "market_timestamp,source_status,quality",
    [
        (NOW - timedelta(seconds=180), "RECENT", "UNKNOWN"),
        (NOW - timedelta(seconds=180.001), "STALE", "STALE"),
        (NOW + timedelta(seconds=5), "RECENT", "UNKNOWN"),
        (NOW + timedelta(seconds=5.001), "FUTURE", "STALE"),
    ],
)
def test_present_regular_session_applies_source_gate(market_timestamp, source_status, quality):
    quote = make_quote(
        market_timestamp=market_timestamp, timestamp_timezone_basis="MARKET_INFERRED"
    )
    result = present(quote)
    assert result.source_time_status == source_status
    assert result.quality_status == quality
    if quality == "STALE":
        assert any("常规交易时段" in warning for warning in result.warnings)
        assert any("市场时区推定" in warning for warning in result.warnings)
        assert result.delay_status == "UNKNOWN"


def test_present_keeps_invalid_and_unavailable_and_separates_cache_age():
    timestamp = NOW - timedelta(seconds=181)
    invalid = present(
        make_quote(
            market_timestamp=timestamp,
            timestamp_timezone_basis="MARKET_INFERRED",
            quality_status="INVALID",
        )
    )
    unavailable = present(
        make_quote(
            market_timestamp=timestamp,
            timestamp_timezone_basis="MARKET_INFERRED",
            quality_status="UNAVAILABLE",
        )
    )
    cache_old = present(
        make_quote(
            market_timestamp=NOW - timedelta(seconds=10),
            timestamp_timezone_basis="MARKET_INFERRED",
            received_at=NOW - timedelta(seconds=181),
        )
    )
    source_old_cache_fresh = present(
        make_quote(market_timestamp=timestamp, timestamp_timezone_basis="MARKET_INFERRED")
    )
    assert invalid.quality_status == "INVALID"
    assert unavailable.quality_status == "UNAVAILABLE"
    assert cache_old.quality_status == "STALE" and cache_old.source_time_status == "RECENT"
    assert source_old_cache_fresh.quality_status == "STALE"
    assert source_old_cache_fresh.cache_age_seconds == 0


def test_present_unknown_source_and_known_timezone_basis():
    no_timestamp = present(make_quote())
    us_timestamp = present(
        make_quote(
            market="US",
            symbol="US:AAPL",
            provider_symbol="usAAPL",
            market_timestamp=NOW - timedelta(seconds=3600),
            timestamp_timezone_basis="UNVERIFIED",
        )
    )
    known_basis = present(
        make_quote(
            market_timestamp=NOW - timedelta(seconds=181),
            timestamp_timezone_basis="VENDOR_KNOWN",
        )
    )
    assert no_timestamp.source_age_seconds is None
    assert no_timestamp.source_time_status == "UNKNOWN"
    assert us_timestamp.source_age_seconds is None
    assert us_timestamp.source_time_status == "UNKNOWN"
    assert known_basis.source_age_seconds == 181
    assert known_basis.quality_status == "STALE"


@pytest.mark.parametrize("basis", ["MARKET_INFERRED", "VENDOR_KNOWN"])
def test_alert_sample_for_rejects_inferred_old_and_future_source_time(basis):
    security = SimpleNamespace(
        status="ACTIVE", symbol="CN:600519", market="CN", currency="CNY", exchange="SSE"
    )
    for market_timestamp in (NOW - timedelta(seconds=180.001), NOW + timedelta(seconds=5.001)):
        quote = make_quote(
            market_timestamp=market_timestamp,
            timestamp_timezone_basis=basis,
            market_state="REGULAR_SESSION",
            source_time_status="RECENT",
            source_age_seconds=0,
        )
        sample, reason = sample_for(quote, security, "DAY_CHANGE_ABOVE", NOW)
        assert sample is None
        assert "来源时间" in reason


def test_alert_source_unknown_or_recent_remains_observation_eligible():
    security = SimpleNamespace(
        status="ACTIVE", symbol="CN:600519", market="CN", currency="CNY", exchange="SSE"
    )
    for timestamp in (None, NOW - timedelta(seconds=180)):
        quote = make_quote(
            market_timestamp=timestamp,
            timestamp_timezone_basis="MARKET_INFERRED" if timestamp else "UNVERIFIED",
            market_state="REGULAR_SESSION",
            source_time_status="UNKNOWN",
            source_age_seconds=9999,
        )
        sample, _ = sample_for(quote, security, "DAY_CHANGE_ABOVE", NOW)
        assert sample is not None
        assert quote.delay_status == "UNKNOWN"


def test_alert_does_not_infer_us_time_or_gate_nonregular_market_state():
    us_security = SimpleNamespace(
        status="ACTIVE", symbol="US:AAPL", market="US", currency="USD", exchange="NASDAQ"
    )
    us_quote = make_quote(
        market="US",
        symbol="US:AAPL",
        provider_symbol="usAAPL",
        market_timestamp=NOW - timedelta(hours=1),
        timestamp_timezone_basis="UNVERIFIED",
        market_state="REGULAR_SESSION",
    )
    assert sample_for(us_quote, us_security, "DAY_CHANGE_ABOVE", NOW)[0] is not None
    cn_security = SimpleNamespace(
        status="ACTIVE", symbol="CN:600519", market="CN", currency="CNY", exchange="SSE"
    )
    closed_quote = make_quote(
        market_timestamp=NOW - timedelta(hours=1),
        timestamp_timezone_basis="MARKET_INFERRED",
        market_state="LUNCH_BREAK",
    )
    assert sample_for(closed_quote, cn_security, "DAY_CHANGE_ABOVE", NOW)[0] is not None
