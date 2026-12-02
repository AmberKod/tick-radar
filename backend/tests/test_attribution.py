"""组合收益归因专项测试（V2.54）。

重点是两件事：**恒等式必须配平**（价格 + 换手 + 现金 + 汇率 + 残差 == 净资产变化），
以及**缺证据时不许编造**（估值不完整、快照不可比较、外部流入未知都要显式暴露）。
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cross_market.apps.api.main import create_app
from cross_market.modules.analytics.application.attribution import compute_attribution
from cross_market.shared.config import Settings

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)


def _position(symbol, quantity, price, name=None, currency="CNY"):
    market_value = None if price is None else str(Decimal(quantity) * Decimal(price))
    return SimpleNamespace(
        symbol=symbol,
        name=name or symbol,
        currency=currency,
        quantity=quantity,
        price=price,
        market_value=market_value,
        total_cost="0",
        average_cost="0",
        realized_pnl="0",
        dividend_income="0",
        unrealized_pnl=None,
        quote=None,
    )


def _account(account_id, cash, rate, positions=(), complete=True, currency="CNY"):
    return SimpleNamespace(
        account_id=account_id,
        name=f"账户{account_id}",
        is_active=True,
        currency=currency,
        cash_balance=cash,
        fx_rate_to_base=rate,
        complete=complete,
        positions=list(positions),
    )


def _snapshot(snapshot_id, accounts, nav, *, flow=None, status="COMPARABLE", previous=None):
    return SimpleNamespace(
        id=snapshot_id,
        base_currency="CNY",
        generated_at=NOW,
        note="",
        payload_sha256="deadbeef",
        valuation=SimpleNamespace(
            accounts=list(accounts),
            net_asset_value=nav,
            known_net_asset_value=nav or "0",
            complete=True,
            base_currency="CNY",
        ),
        comparison=SimpleNamespace(
            status=status,
            previous_snapshot_id=previous,
            external_net_flow=flow,
            interval_pnl=None,
            flows=[],
            missing_fx_dates=[],
            warnings=[],
        ),
    )


def _assert_balanced(result):
    """四类贡献 + 残差必须等于净资产变化（允许 1e-8 级格式化误差）。"""
    window = result.window
    breakdown = result.breakdown
    assert window is not None and breakdown is not None
    total = (
        Decimal(breakdown.price_effect)
        + Decimal(breakdown.trade_effect)
        + Decimal(breakdown.cash_effect)
        + Decimal(breakdown.fx_effect)
        + Decimal(breakdown.residual)
    )
    assert abs(total - Decimal(window.nav_change)) <= Decimal("0.00000002")


def test_price_move_only_attributes_to_price_bucket():
    start = _snapshot(
        "s1",
        [_account("a1", "0", "1", [_position("CN:600519", "100", "100")])],
        "10000.00",
        flow="0",
    )
    end = _snapshot(
        "s2",
        [_account("a1", "0", "1", [_position("CN:600519", "100", "120")])],
        "12000.00",
        flow="0",
        previous="s1",
    )

    result = compute_attribution(start, end)

    assert result.status == "ok"
    assert result.breakdown.price_effect == "2000.00000000"
    assert result.breakdown.trade_effect == "0.00000000"
    assert result.breakdown.cash_effect == "0.00000000"
    assert result.breakdown.fx_effect == "0.00000000"
    assert result.breakdown.residual == "0.00000000"
    _assert_balanced(result)

    contribution = result.contributions[0]
    assert contribution.symbol == "CN:600519"
    assert contribution.price_effect == "2000.00000000"
    assert contribution.trade_effect == "0.00000000"
    assert contribution.price_change_pct == "20.00"
    assert contribution.still_held is True


def test_add_position_splits_price_and_trade_effects():
    start = _snapshot(
        "s1",
        [_account("a1", "20000", "1", [_position("CN:600519", "100", "100")])],
        "30000.00",
        flow="0",
    )
    end = _snapshot(
        "s2",
        [_account("a1", "9000", "1", [_position("CN:600519", "200", "110")])],
        "31000.00",
        flow="0",
        previous="s1",
    )

    result = compute_attribution(start, end)

    # 存量 100 股涨 10 元 = 1000；新增 100 股按期末价 110 = 11000；现金减少 11000。
    assert result.breakdown.price_effect == "1000.00000000"
    assert result.breakdown.trade_effect == "11000.00000000"
    assert result.breakdown.cash_effect == "-11000.00000000"
    assert result.window.nav_change == "1000.00000000"
    _assert_balanced(result)


def test_fx_move_lands_in_fx_bucket_only():
    start = _snapshot("s1", [_account("a1", "10000", "1")], "10000.00", flow="0")
    end = _snapshot("s2", [_account("a1", "10000", "1.1")], "11000.00", flow="0", previous="s1")

    result = compute_attribution(start, end)

    assert result.breakdown.fx_effect == "1000.00000000"
    assert result.breakdown.price_effect == "0.00000000"
    assert result.breakdown.cash_effect == "0.00000000"
    assert result.breakdown.residual == "0.00000000"
    _assert_balanced(result)


def test_full_exit_goes_to_trade_bucket_with_note():
    start = _snapshot(
        "s1",
        [_account("a1", "0", "1", [_position("CN:600519", "100", "100")])],
        "10000.00",
        flow="0",
    )
    end = _snapshot("s2", [_account("a1", "12000", "1")], "12000.00", flow="0", previous="s1")

    result = compute_attribution(start, end)

    # 退出价不可知，价格贡献按 0 计，差额全部进换手项。
    assert result.breakdown.price_effect == "0.00000000"
    assert result.breakdown.trade_effect == "-10000.00000000"
    assert result.breakdown.cash_effect == "12000.00000000"
    contribution = result.contributions[0]
    assert contribution.still_held is False
    assert contribution.note is not None and "清仓" in contribution.note
    _assert_balanced(result)


def test_external_flow_is_excluded_from_observed_return():
    start = _snapshot(
        "s1",
        [_account("a1", "0", "1", [_position("CN:600519", "100", "100")])],
        "10000.00",
        flow="0",
    )
    end = _snapshot(
        "s2",
        [_account("a1", "5000", "1", [_position("CN:600519", "100", "120")])],
        "17000.00",
        flow="5000",
        previous="s1",
    )

    result = compute_attribution(start, end)

    assert result.window.nav_change == "7000.00000000"
    assert result.window.external_net_flow == "5000.00000000"
    assert result.window.observed_return == "2000.00000000"
    assert result.window.observed_return_pct == "20.00"
    _assert_balanced(result)


def test_incomplete_account_falls_into_residual_with_warning():
    start = _snapshot("s1", [_account("a1", "10000", "1")], "10000.00", flow="0")
    end = _snapshot(
        "s2",
        [
            _account(
                "a1",
                "10000",
                "1",
                [_position("CN:600519", "100", "20")],
                complete=False,
            )
        ],
        "12000.00",
        flow="0",
        previous="s1",
    )

    result = compute_attribution(start, end)

    assert result.status == "ok"
    assert result.breakdown.price_effect == "0.00000000"
    assert result.breakdown.residual == "2000.00000000"
    assert result.coverage.accounts_attributed == 0
    assert any("估值不完整" in warning for warning in result.warnings)
    assert any("未解释差额" in warning for warning in result.warnings)
    _assert_balanced(result)


def test_account_only_in_one_snapshot_is_reported_not_silently_dropped():
    start = _snapshot(
        "s1",
        [
            _account("a1", "0", "1", [_position("CN:600519", "100", "100")]),
            _account("a2", "5000", "1"),
        ],
        "15000.00",
        flow="0",
    )
    end = _snapshot(
        "s2",
        [_account("a1", "0", "1", [_position("CN:600519", "100", "100")])],
        "10000.00",
        flow="0",
        previous="s1",
    )

    result = compute_attribution(start, end)

    assert result.coverage.accounts_total == 2
    assert result.coverage.accounts_attributed == 1
    assert any("只在起止快照之一出现" in warning for warning in result.warnings)
    _assert_balanced(result)


def test_missing_nav_returns_unavailable_instead_of_zero():
    start = _snapshot("s1", [_account("a1", "10000", "1")], None, flow="0")
    end = _snapshot("s2", [_account("a1", "10000", "1")], "10000.00", flow="0", previous="s1")

    result = compute_attribution(start, end)

    assert result.status == "unavailable"
    assert result.window is None and result.breakdown is None
    assert result.reason is not None and "不完整" in result.reason
    assert result.contributions == []


def test_unknown_external_flow_keeps_observed_return_empty():
    start = _snapshot("s1", [_account("a1", "10000", "1")], "10000.00", flow="0")
    end = _snapshot("s2", [_account("a1", "12000", "1")], "12000.00", flow=None, previous="s1")

    result = compute_attribution(start, end)

    assert result.window.external_net_flow is None
    assert result.window.observed_return is None
    assert any("未提供外部净流入" in warning for warning in result.warnings)


@pytest.fixture
def attribution_db_url(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'attribution.db'}"
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.attributes["connection_url"] = url
    command.upgrade(cfg, "head")
    return url


@pytest.mark.asyncio
async def test_attribution_endpoint_auth_and_empty_snapshot_reason(attribution_db_url):
    engine = create_async_engine(attribution_db_url)

    @event.listens_for(engine.sync_engine, "connect")
    def fk(conn, _):
        conn.execute("PRAGMA foreign_keys=ON")

    factory = async_sessionmaker(engine, expire_on_commit=False)
    app = create_app(Settings(api_token="attribution-secret"))
    app.state.engine = engine
    app.state.session_factory = factory
    headers = {"Authorization": "Bearer attribution-secret"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/api/v1/analytics/attribution")).status_code == 401
        res = await client.get("/api/v1/analytics/attribution?base_currency=CNY", headers=headers)
        assert res.status_code == 200
        body = res.json()
        assert body["observation_only"] is True
        # 没有快照时必须显式 unavailable，并给出原因，而不是返回 0 收益。
        assert body["status"] == "unavailable"
        assert body["window"] is None and body["breakdown"] is None
        assert body["reason"]
        assert (
            await client.get("/api/v1/analytics/attribution?base_currency=EUR", headers=headers)
        ).status_code == 422

    await engine.dispose()
