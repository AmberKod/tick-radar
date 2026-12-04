"""额度测算模型专项：验证「请求数与标的数无关」和「Finnhub 按标的计费」两条口径没被混算。"""

import pytest

from cross_market.modules.market_data.application.budget_model import estimate_load


def test_batch_request_count_is_independent_of_symbol_count():
    """批量源一轮一个请求：1 个标的和 50 个标的的请求数必须完全相同。"""
    one = estimate_load(1, 30)
    full = estimate_load(50, 30)
    assert one.batch_requests_normal == full.batch_requests_normal == 2
    assert one.batch_requests_worst == full.batch_requests_worst == 4
    assert one.batch_daily_requests == full.batch_daily_requests


def test_worst_case_headroom_uses_degraded_rounds():
    """余量按「每轮都降级」算：30 秒一轮 → 4 次/分钟，预算 30 → 7.5 倍。"""
    estimate = estimate_load(50, 30)
    assert estimate.batch_headroom_worst == pytest.approx(7.5)
    assert estimate.batch_ok is True


@pytest.mark.parametrize("interval", [10, 15, 30, 60, 300])
def test_batch_budget_never_exceeded_for_any_supported_interval(interval):
    """配置允许的最快 10 秒一轮（最坏 12 次/分钟）也仍在 30 次预算之内。"""
    assert estimate_load(50, interval).batch_ok is True


def test_finnhub_boundary_is_exactly_25_us_symbols_at_30_seconds():
    """50 次/分钟 ÷ 2 轮/分钟 = 25 个美股标的，正好打满预算（含边界）。"""
    at_limit = estimate_load(50, 30, us_symbols=25)
    assert at_limit.finnhub_units_per_minute == 50
    assert at_limit.finnhub_ok is True
    assert at_limit.finnhub_max_us_symbols == 25

    over = estimate_load(50, 30, us_symbols=26)
    assert over.finnhub_units_per_minute == 52
    assert over.finnhub_ok is False
    assert any("超出 Finnhub 预算" in note for note in over.notes)


def test_finnhub_over_budget_suggests_a_workable_interval():
    """超预算时必须给出可执行的替代间隔，而不是只说「超了」。"""
    estimate = estimate_load(50, 30, us_symbols=40)
    assert estimate.finnhub_ok is False
    # 40 个 × 60/间隔 ≤ 50 → 间隔 ≥ 48 秒
    assert any("至少 48 秒" in note for note in estimate.notes)


def test_finnhub_units_scale_with_interval():
    """间隔放宽到 120 秒：26 个美股标的降到 13 次/分钟，重新回到预算内。"""
    estimate = estimate_load(50, 120, us_symbols=26)
    assert estimate.finnhub_units_per_minute == 13
    assert estimate.finnhub_ok is True


def test_daily_estimate_uses_session_minutes():
    """A 股 240 分钟、30 秒一轮 → 480 轮，最坏 960 次/日。"""
    estimate = estimate_load(50, 30, session_minutes=240)
    assert estimate.batch_daily_requests == 960
    assert estimate_load(50, 30, session_minutes=330).batch_daily_requests == 1320


def test_no_finnhub_configured_falls_back_to_batch_accounting():
    estimate = estimate_load(20, 30, us_symbols=0)
    assert estimate.finnhub_units_per_minute == 0
    assert estimate.finnhub_ok is True
    assert any("未配置 Finnhub" in note for note in estimate.notes)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"symbols": 0, "interval_seconds": 30},
        {"symbols": 51, "interval_seconds": 30},
        {"symbols": 10, "interval_seconds": 9},
        {"symbols": 10, "interval_seconds": 301},
        {"symbols": 10, "interval_seconds": 30, "us_symbols": 11},
        {"symbols": 10, "interval_seconds": 30, "session_minutes": 0},
    ],
)
def test_invalid_inputs_are_rejected(kwargs):
    with pytest.raises(ValueError):
        estimate_load(**kwargs)
