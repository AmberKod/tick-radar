"""V2.95 组合回测观察台账专项：冻结语义、幂等、过滤、删除与「不落半条记录」。"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cross_market.apps.api.main import create_app
from cross_market.modules.analytics.infrastructure.portfolio_observation_models import (
    PortfolioBacktestObservation,
)
from cross_market.shared.config import Settings
from cross_market.shared.exceptions import AppError

ROOT = Path(__file__).resolve().parents[1]
START = date(2026, 10, 1)
HEADERS = {"Authorization": "Bearer pfo-secret"}

ROWS = [
    ("10", "10"),
    ("10", "10"),
    ("10", "10"),
    ("10", "10"),
    ("10", "10"),
    ("10", "20"),
    ("20.5", "20.5"),
    ("20.5", "20.5"),
    ("20.5", "5"),
    ("5.5", "5.5"),
]


class _FakeHistory:
    """按标的分派的假历史源；`broken` 里的标的会抛 422，用于验证失败不落库。"""

    def __init__(self, broken: set[str] | None = None):
        self._broken = broken or set()
        self.calls = 0

    async def get_history(self, symbol: str, limit: int = 120, adjustment: str = "raw", **_):
        self.calls += 1
        if symbol in self._broken:
            raise AppError(422, "HISTORY_UNAVAILABLE", "历史日线不可用")
        bars = [
            SimpleNamespace(
                date=START + timedelta(days=index),
                open=open_price,
                high=max(open_price, close),
                low=min(open_price, close),
                close=close,
                volume="1000",
            )
            for index, (open_price, close) in enumerate(ROWS)
        ]
        return SimpleNamespace(
            symbol=symbol,
            market="CN",
            currency="CNY",
            adjustment=adjustment,
            source="tencent_history_public",
            bars=bars,
        )


@pytest.fixture
def pfo_db_url(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'portfolio_observation.db'}"
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.attributes["connection_url"] = url
    command.upgrade(cfg, "head")
    return url


def _payload(request_id: str | None = None, **overrides) -> dict:
    body = {
        "request_id": request_id or "00000000-0000-4000-8000-0000000c0001",
        "symbols": [
            {"symbol": "CN:600519", "weight": "0.5"},
            {"symbol": "CN:000001", "weight": "0.5"},
        ],
        "limit": 60,
        "adjustment": "raw",
        "fast": 2,
        "slow": 3,
        "weight_mode": "static",
        "rebalance": "none",
        "label": "等权组合观察",
        "note": "",
    }
    body.update(overrides)
    return body


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _app(url: str, history: _FakeHistory):
    engine = create_async_engine(url)
    app = create_app(Settings(api_token="pfo-secret"))
    app.state.engine = engine
    app.state.session_factory = async_sessionmaker(engine, expire_on_commit=False)
    app.state.history_service = history
    return app


@pytest.mark.asyncio
async def test_save_freezes_legs_metrics_and_benchmark(pfo_db_url):
    history = _FakeHistory()
    app = _app(pfo_db_url, history)
    async with _client(app) as client:
        res = await client.post(
            "/api/v1/analytics/backtest/portfolio/observations",
            json=_payload(),
            headers=HEADERS,
        )
        assert res.status_code == 200
        body = res.json()
        assert body["strategy"] == "ma_cross"
        assert body["weight_mode"] == "static"
        assert body["rebalance"] == "none"
        assert body["currency"] == "CNY"
        assert body["observation_only"] is True
        # 冻结的是目标权重原值，不是期末漂移后的实际权重；策略一并冻结，异构组合才复现得出来。
        assert body["legs"] == [
            {"symbol": "CN:600519", "weight": "0.5", "strategy": "ma_cross"},
            {"symbol": "CN:000001", "weight": "0.5", "strategy": "ma_cross"},
        ]
        # 逐标的明细与基准必须一起冻结，否则台账无法回答「这两条记录差在哪」。
        assert [asset["target_weight_pct"] for asset in body["assets"]] == ["50.00", "50.00"]
        assert body["benchmark"]["label"].startswith("等权买入持有")
        assert body["from_date"] == str(START)
        assert body["trading_days"] == len(ROWS)
        assert body["params"]["limit"] == 60
        assert body["params"]["adjustment"] == "raw"
        assert isinstance(body["metrics"]["total_return_pct"], str)


@pytest.mark.asyncio
async def test_heterogeneous_strategies_are_frozen_per_leg(pfo_db_url):
    """A 跑均线、B 跑 RSI：逐标的策略必须随权重一起冻结，否则这条记录复现不出来。"""
    app = _app(pfo_db_url, _FakeHistory())
    async with _client(app) as client:
        res = await client.post(
            "/api/v1/analytics/backtest/portfolio/observations",
            json=_payload(
                symbols=[
                    {"symbol": "CN:600519", "weight": "0.5", "strategy": "ma_cross"},
                    {"symbol": "CN:000001", "weight": "0.5", "strategy": "rsi_reversal"},
                ],
                rsi_period=2,
            ),
            headers=HEADERS,
        )
        assert res.status_code == 200
        body = res.json()
        assert [leg["strategy"] for leg in body["legs"]] == ["ma_cross", "rsi_reversal"]
        assert [asset["strategy"] for asset in body["assets"]] == ["ma_cross", "rsi_reversal"]
        # 记录级 strategy 仍是默认策略，逐标的以 legs/assets 为准。
        assert body["strategy"] == "ma_cross"


@pytest.mark.asyncio
async def test_legacy_rows_without_per_leg_strategy_are_backfilled(pfo_db_url):
    """0020 落库的旧记录没有逐标的策略，读取时用记录级策略等价补齐。"""
    app = _app(pfo_db_url, _FakeHistory())
    async with _client(app) as client:
        saved = (
            await client.post(
                "/api/v1/analytics/backtest/portfolio/observations",
                json=_payload(),
                headers=HEADERS,
            )
        ).json()

        async with app.state.session_factory() as session:
            row = await session.get(PortfolioBacktestObservation, saved["id"])
            row.legs = [{k: v for k, v in leg.items() if k != "strategy"} for leg in row.legs]
            row.assets = [
                {k: v for k, v in asset.items() if k != "strategy"} for asset in row.assets
            ]
            await session.commit()

        listed = (
            await client.get(
                "/api/v1/analytics/backtest/portfolio/observations", headers=HEADERS
            )
        ).json()

    item = listed["items"][0]
    assert [leg["strategy"] for leg in item["legs"]] == ["ma_cross", "ma_cross"]
    assert [asset["strategy"] for asset in item["assets"]] == ["ma_cross", "ma_cross"]


@pytest.mark.asyncio
async def test_repeat_request_id_replays_without_second_row(pfo_db_url):
    history = _FakeHistory()
    app = _app(pfo_db_url, history)
    async with _client(app) as client:
        first = await client.post(
            "/api/v1/analytics/backtest/portfolio/observations",
            json=_payload(),
            headers=HEADERS,
        )
        calls_after_first = history.calls
        second = await client.post(
            "/api/v1/analytics/backtest/portfolio/observations",
            json=_payload(),
            headers=HEADERS,
        )
        assert first.status_code == second.status_code == 200
        assert first.json()["id"] == second.json()["id"]
        # 幂等重放不重跑回测：多标的取数一次都不该多花。
        assert history.calls == calls_after_first

        listed = await client.get(
            "/api/v1/analytics/backtest/portfolio/observations", headers=HEADERS
        )
        assert listed.json()["total"] == 1


@pytest.mark.asyncio
async def test_list_filters_by_rebalance_and_keeps_latest_first(pfo_db_url):
    app = _app(pfo_db_url, _FakeHistory())
    async with _client(app) as client:
        for index, rebalance in enumerate(["none", "monthly", "monthly"]):
            res = await client.post(
                "/api/v1/analytics/backtest/portfolio/observations",
                json=_payload(
                    request_id=f"00000000-0000-4000-8000-0000000c00{index:02d}",
                    rebalance=rebalance,
                    label=f"第{index}次",
                ),
                headers=HEADERS,
            )
            assert res.status_code == 200

        everything = (
            await client.get(
                "/api/v1/analytics/backtest/portfolio/observations", headers=HEADERS
            )
        ).json()
        assert everything["total"] == 3
        assert everything["items"][0]["label"] == "第2次"

        monthly = (
            await client.get(
                "/api/v1/analytics/backtest/portfolio/observations?rebalance=monthly",
                headers=HEADERS,
            )
        ).json()
        assert monthly["total"] == 2
        assert all(item["rebalance"] == "monthly" for item in monthly["items"])


@pytest.mark.asyncio
async def test_delete_removes_row_then_404(pfo_db_url):
    app = _app(pfo_db_url, _FakeHistory())
    async with _client(app) as client:
        saved = (
            await client.post(
                "/api/v1/analytics/backtest/portfolio/observations",
                json=_payload(),
                headers=HEADERS,
            )
        ).json()

        deleted = await client.delete(
            f"/api/v1/analytics/backtest/portfolio/observations/{saved['id']}",
            headers=HEADERS,
        )
        assert deleted.status_code == 204

        again = await client.delete(
            f"/api/v1/analytics/backtest/portfolio/observations/{saved['id']}",
            headers=HEADERS,
        )
        assert again.status_code == 404
        assert again.json()["code"] == "PORTFOLIO_OBSERVATION_NOT_FOUND"


@pytest.mark.asyncio
async def test_failed_backtest_writes_nothing(pfo_db_url):
    app = _app(pfo_db_url, _FakeHistory(broken={"CN:000001"}))
    async with _client(app) as client:
        res = await client.post(
            "/api/v1/analytics/backtest/portfolio/observations",
            json=_payload(),
            headers=HEADERS,
        )
        assert res.status_code == 422
        assert res.json()["code"] == "HISTORY_UNAVAILABLE"

        listed = await client.get(
            "/api/v1/analytics/backtest/portfolio/observations", headers=HEADERS
        )
        assert listed.json()["total"] == 0


@pytest.mark.asyncio
async def test_mixed_currency_observation_is_rejected(pfo_db_url):
    """跨币种组合在回测层就被拒，台账不能把它写进去。"""

    class _Mixed(_FakeHistory):
        async def get_history(self, symbol: str, limit: int = 120, adjustment: str = "raw", **kw):
            data = await super().get_history(symbol, limit, adjustment, **kw)
            if symbol == "CN:000001":
                data.currency = "HKD"
            return data

    app = _app(pfo_db_url, _Mixed())
    async with _client(app) as client:
        res = await client.post(
            "/api/v1/analytics/backtest/portfolio/observations",
            json=_payload(),
            headers=HEADERS,
        )
        assert res.status_code == 422
        assert res.json()["code"] == "PORTFOLIO_CURRENCY_MISMATCH"
