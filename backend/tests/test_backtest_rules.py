"""A 股成交约束专项：100 股整手 + 涨跌停（开盘价判定），以及「为什么没成交」的解释。

这些约束会改变回测数字，所以每条都要有明确断言：
整手让买入股数向下取整、涨停让买入不成立、跌停让卖出不成立、资金不足一手要能单独解释。
港股/美股不加约束——每手股数与碎股规则不同，不猜。
"""

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from cross_market.modules.analytics.application import backtest as backtest_service
from cross_market.modules.analytics.application.backtest_schemas import BacktestRequest
from cross_market.modules.analytics.domain import backtest as engine

START = date(2026, 1, 5)
LOT_ONLY = engine.MarketRules(lot_size=100)
LOT_AND_LIMIT = engine.MarketRules(lot_size=100, price_limit_pct=Decimal("0.10"))


def _bars(rows):
    return [
        engine.Bar(
            date=START + timedelta(days=index),
            open=Decimal(open_price),
            high=Decimal(max(open_price, close)),
            low=Decimal(min(open_price, close)),
            close=Decimal(close),
        )
        for index, (open_price, close) in enumerate(rows)
    ]


def _params(**overrides):
    base = dict(
        fast=2,
        slow=3,
        fee_rate=Decimal("0"),
        slippage_rate=Decimal("0"),
        initial_cash=Decimal("100000"),
    )
    base.update(overrides)
    return engine.Params(**base)


# 前 5 根横盘 10，第 6 根收盘 20 → 快线 15 上穿慢线 13.33，第 7 根开盘成交。
CROSSOVER = [("10", "10")] * 5 + [("10", "20")]


# --- 板块规则映射 -----------------------------------------------------------


@pytest.mark.parametrize(
    "symbol,lot,limit",
    [
        ("CN:600519", 100, Decimal("0.10")),  # 沪市主板
        ("CN:000001", 100, Decimal("0.10")),  # 深市主板
        ("CN:002050", 100, Decimal("0.10")),  # 深市主板（原中小板）
        ("CN:300750", 100, Decimal("0.20")),  # 创业板
        ("CN:301111", 100, Decimal("0.20")),  # 创业板
        ("CN:688111", 100, Decimal("0.20")),  # 科创板
        ("CN:430047", 100, Decimal("0.30")),  # 北交所
        ("CN:830799", 100, Decimal("0.30")),  # 北交所
        ("HK:00700", 1, None),  # 每手股数由发行人定，不猜
        ("US:AAPL", 1, None),  # 支持碎股、无涨跌停
        ("CX:BITGET:PERP:NVDAUSDT", 1, None),
    ],
)
def test_rules_for_symbol_maps_boards(symbol, lot, limit):
    rules = engine.rules_for_symbol(symbol)
    assert rules.lot_size == lot
    assert rules.price_limit_pct == limit


# --- 整手 -------------------------------------------------------------------


def test_lot_size_rounds_down_to_whole_lots():
    """100000 / 33 = 3030 股 → 向下取整到 3000 股，余款留现金，不是买 3030 股。"""
    bars = _bars([*CROSSOVER, ("33", "40"), ("40", "40")])
    result = engine.run_ma_cross(bars, _params(), rules=LOT_ONLY)

    # 3000 × 40 + 剩余现金 1000
    assert result.final_equity == Decimal("121000")
    assert result.lot_size == 100
    assert len(result.trades) == 0 and result.open_position is True


def test_without_rules_fractional_shares_are_allowed():
    """同一条行情不加约束时买到 3030 股——这正是本轮要修掉的偏乐观口径。"""
    bars = _bars([*CROSSOVER, ("33", "40"), ("40", "40")])
    result = engine.run_ma_cross(bars, _params())
    assert result.final_equity == Decimal("121210")
    assert result.lot_size == 1


def test_lot_unaffordable_is_counted_not_silently_skipped():
    """资金买不起一手：0 笔成交，但必须能解释成「买不起」而不是「没信号」。"""
    bars = _bars([*CROSSOVER, ("1500", "1500"), ("1500", "1500")])
    result = engine.run_ma_cross(bars, _params(), rules=LOT_ONLY)

    # 两根 Bar 上信号都是「该买入」，两次都买不起一手 → 计 2 次，不是 1 次。
    assert result.lot_unaffordable == 2
    assert result.trades == [] and result.open_position is False
    assert result.final_equity == Decimal("100000")


# --- 涨跌停 -----------------------------------------------------------------


def test_limit_up_blocks_entry_when_open_is_at_limit():
    """前收 20 → 涨停 22.00；开盘即 22.00 视为买不进，等下一根再试。"""
    bars = _bars([*CROSSOVER, ("22", "22"), ("22", "22")])
    result = engine.run_ma_cross(bars, _params(), rules=LOT_AND_LIMIT)

    assert result.blocked_entries == 1
    # 下一根开盘 22、前收 22 → 涨停 24.2，放行并成交
    assert result.open_position is True
    assert result.final_equity == Decimal("100000")


def test_entry_below_limit_up_still_fills():
    bars = _bars([*CROSSOVER, ("21.9", "21.9"), ("21.9", "21.9")])
    result = engine.run_ma_cross(bars, _params(), rules=LOT_AND_LIMIT)
    assert result.blocked_entries == 0
    assert result.open_position is True


def test_limit_down_blocks_exit_when_open_is_at_limit():
    """持有多头后开盘即跌停：卖不出，持仓顺延，不能假装已经平仓。"""
    rows = [*CROSSOVER, ("22", "22"), ("22", "22"), ("22", "11"), ("9.9", "9.9")]
    result = engine.run_ma_cross(_bars(rows), _params(), rules=LOT_AND_LIMIT)

    assert result.blocked_exits == 1
    assert result.open_position is True
    assert result.trades == []


def test_hk_symbol_has_no_price_limit():
    """港股不加涨跌停：同样的 +50% 高开在港股必须成交。"""
    bars = _bars([*CROSSOVER, ("30", "30"), ("30", "30")])
    result = engine.run_ma_cross(bars, _params(), rules=engine.rules_for_symbol("HK:00700"))
    assert result.blocked_entries == 0
    assert result.open_position is True


# --- 应用层把约束翻译成人话 ------------------------------------------------


class _FakeHistory:
    def __init__(self, rows):
        self._rows = rows

    async def get_history(self, symbol, limit=120, adjustment="raw", **_):
        return SimpleNamespace(
            symbol=symbol,
            market="CN",
            currency="CNY",
            adjustment=adjustment,
            source="tencent_history_public",
            bars=[
                SimpleNamespace(
                    date=START + timedelta(days=index),
                    open=open_price,
                    high=max(open_price, close),
                    low=min(open_price, close),
                    close=close,
                    volume="1000",
                )
                for index, (open_price, close) in enumerate(self._rows)
            ],
        )


async def test_service_explains_unaffordable_lot_instead_of_returning_zero_trades():
    """高价股 + 10 万初始资金：结果必须是「买不起一手」，而不是悄悄给个 0 笔。"""
    rows = [*CROSSOVER, ("1500", "1500"), ("1500", "1500")]
    response = await backtest_service.run_backtest(
        _FakeHistory(rows), BacktestRequest(symbol="CN:600519", limit=60, fast=2, slow=3)
    )
    joined = " ".join(response.warnings)
    assert response.metrics.trade_count == 0
    assert "不足以买入一手" in joined
    assert "100 股整手" in joined
    # 金额按分显示，不拖 8 位小数；比例不印成 1E+1
    assert "100000.00" in joined
    assert "±10.00%" in joined


async def test_service_warns_about_limit_up_block():
    rows = [*CROSSOVER, ("22", "22"), ("22", "22")]
    response = await backtest_service.run_backtest(
        _FakeHistory(rows), BacktestRequest(symbol="CN:600519", limit=60, fast=2, slow=3)
    )
    assert "开盘即涨停未能成交" in " ".join(response.warnings)


async def test_service_does_not_print_limit_pct_in_scientific_notation():
    """`Decimal.normalize()` 会把 10 印成 `1E+1`；警告文案里绝不能出现这种读数。"""
    rows = [*CROSSOVER, ("21", "21"), ("21", "21")]
    response = await backtest_service.run_backtest(
        _FakeHistory(rows), BacktestRequest(symbol="CN:600519", limit=60, fast=2, slow=3)
    )
    joined = " ".join(response.warnings)
    assert "±10.00%" in joined
    assert "E+1" not in joined
