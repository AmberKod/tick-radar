"""V2.57 策略观察台账专项：冻结语义、幂等、过滤、删除与「不落半条记录」。"""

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
from cross_market.shared.config import Settings
from cross_market.shared.exceptions import AppError

ROOT = Path(__file__).resolve().parents[1]
START = date(2026, 10, 1)
HEADERS = {"Authorization": "Bearer obs-secret"}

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

    def __init__(self, rows=None, broken: set[str] | None = None):
        self._rows = rows or ROWS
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
            for index, (open_price, close) in enumerate(self._rows)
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
def obs_db_url(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'observation.db'}"
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.attributes["connection_url"] = url
    command.upgrade(cfg, "head")
    return url


def _payload(symbol: str = "CN:600519", request_id: str | None = None, **overrides) -> dict:
    body = {
        "request_id": request_id or "00000000-0000-4000-8000-00000000c001",
        "symbol": symbol,
        "limit": 60,
        "adjustment": "raw",
        "fast": 2,
        "slow": 3,
        "label": "快慢均线观察",
        "note": "",
    }
    body.update(overrides)
    return body


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _app(url: str, history: _FakeHistory):
    engine = create_async_engine(url)
    app = create_app(Settings(api_token="obs-secret"))
    app.state.engine = engine
    app.state.session_factory = async_sessionmaker(engine, expire_on_commit=False)
    app.state.history_service = history
    return app


@pytest.mark.asyncio
async def test_save_freezes_metrics_params_and_window(obs_db_url):
    history = _FakeHistory()
    app = _app(obs_db_url, history)
    async with _client(app) as client:
        res = await client.post(
            "/api/v1/analytics/backtest/observations", json=_payload(), headers=HEADERS
        )
        assert res.status_code == 200
        body = res.json()
        assert body["symbol"] == "CN:600519"
        assert body["strategy"] == "ma_cross"
        assert body["observation_only"] is True
        assert body["metrics"]["trade_count"] == 1
        assert body["bars_used"] == 10
        assert body["from_date"] == str(START)
        assert body["data_source"] == "tencent_history_public"
        # 参数必须带上样本上限与复权口径，否则收益数字没有可比性。
        assert body["params"]["limit"] == 60
        assert body["params"]["adjustment"] == "raw"
        assert body["params"]["fast"] == 2 and body["params"]["slow"] == 3
        assert body["label"] == "快慢均线观察"
        # 指标一律字符串，避免前端浮点误差。
        assert isinstance(body["metrics"]["total_return_pct"], str)


@pytest.mark.asyncio
async def test_repeat_request_id_replays_without_second_row(obs_db_url):
    history = _FakeHistory()
    app = _app(obs_db_url, history)
    async with _client(app) as client:
        first = await client.post(
            "/api/v1/analytics/backtest/observations", json=_payload(), headers=HEADERS
        )
        second = await client.post(
            "/api/v1/analytics/backtest/observations", json=_payload(), headers=HEADERS
        )
        assert first.status_code == second.status_code == 200
        assert first.json()["id"] == second.json()["id"]
        # 幂等重放不重跑回测，省一次外部取数。
        assert history.calls == 1

        listed = await client.get("/api/v1/analytics/backtest/observations", headers=HEADERS)
        assert listed.json()["total"] == 1


@pytest.mark.asyncio
async def test_list_filters_by_symbol_and_keeps_latest_first(obs_db_url):
    app = _app(obs_db_url, _FakeHistory())
    async with _client(app) as client:
        for index, symbol in enumerate(["CN:600519", "CN:000001", "CN:600519"]):
            res = await client.post(
                "/api/v1/analytics/backtest/observations",
                json=_payload(
                    symbol=symbol,
                    request_id=f"00000000-0000-4000-8000-00000000d00{index}",
                    label=f"第{index}次",
                ),
                headers=HEADERS,
            )
            assert res.status_code == 200

        everything = (
            await client.get("/api/v1/analytics/backtest/observations", headers=HEADERS)
        ).json()
        assert everything["total"] == 3
        assert everything["items"][0]["label"] == "第2次"

        only_maotai = (
            await client.get(
                "/api/v1/analytics/backtest/observations?symbol=CN:600519", headers=HEADERS
            )
        ).json()
        assert only_maotai["total"] == 2
        assert {item["symbol"] for item in only_maotai["items"]} == {"CN:600519"}

        other_strategy = (
            await client.get(
                "/api/v1/analytics/backtest/observations?strategy=ma_cross", headers=HEADERS
            )
        ).json()
        assert other_strategy["total"] == 3


@pytest.mark.asyncio
async def test_delete_removes_row_then_returns_404(obs_db_url):
    app = _app(obs_db_url, _FakeHistory())
    async with _client(app) as client:
        created = (
            await client.post(
                "/api/v1/analytics/backtest/observations", json=_payload(), headers=HEADERS
            )
        ).json()
        deleted = await client.delete(
            f"/api/v1/analytics/backtest/observations/{created['id']}", headers=HEADERS
        )
        assert deleted.status_code == 204
        assert (
            await client.get("/api/v1/analytics/backtest/observations", headers=HEADERS)
        ).json()["total"] == 0

        again = await client.delete(
            f"/api/v1/analytics/backtest/observations/{created['id']}", headers=HEADERS
        )
        assert again.status_code == 404
        assert again.json()["code"] == "OBSERVATION_NOT_FOUND"


@pytest.mark.asyncio
async def test_invalid_params_rejected_without_writing(obs_db_url):
    app = _app(obs_db_url, _FakeHistory())
    async with _client(app) as client:
        bad = await client.post(
            "/api/v1/analytics/backtest/observations",
            json=_payload(fast=20, slow=5),
            headers=HEADERS,
        )
        assert bad.status_code == 422
        assert (
            await client.get("/api/v1/analytics/backtest/observations", headers=HEADERS)
        ).json()["total"] == 0


@pytest.mark.asyncio
async def test_history_failure_leaves_no_half_record(obs_db_url):
    app = _app(obs_db_url, _FakeHistory(broken={"CN:600519"}))
    async with _client(app) as client:
        res = await client.post(
            "/api/v1/analytics/backtest/observations", json=_payload(), headers=HEADERS
        )
        assert res.status_code == 422
        assert res.json()["code"] == "HISTORY_UNAVAILABLE"
        assert (
            await client.get("/api/v1/analytics/backtest/observations", headers=HEADERS)
        ).json()["total"] == 0


@pytest.mark.asyncio
async def test_unrecognized_symbol_is_422_not_500(obs_db_url):
    class _BadSymbol(_FakeHistory):
        async def get_history(self, symbol: str, *_, **__):
            raise ValueError("无法识别的标的代码")

    app = _app(obs_db_url, _BadSymbol())
    async with _client(app) as client:
        res = await client.post(
            "/api/v1/analytics/backtest/observations", json=_payload(), headers=HEADERS
        )
        # 用户输错代码时必须看到「查不到」，而不是 500 服务器内部错误。
        assert res.status_code == 422
        assert res.json()["code"] == "BACKTEST_SYMBOL_INVALID"
        assert "无法识别的标的代码" in res.json()["message"]


@pytest.mark.asyncio
async def test_endpoints_require_auth(obs_db_url):
    app = _app(obs_db_url, _FakeHistory())
    async with _client(app) as client:
        assert (
            await client.post("/api/v1/analytics/backtest/observations", json=_payload())
        ).status_code == 401
        assert (await client.get("/api/v1/analytics/backtest/observations")).status_code == 401
        assert (
            await client.delete("/api/v1/analytics/backtest/observations/whatever")
        ).status_code == 401


RSI_ROWS = [("10", "10")] * 4 + [("5", "5")] * 3 + [("30", "30")] * 3


@pytest.mark.asyncio
async def test_two_strategies_can_be_observed_side_by_side(obs_db_url):
    """台账的 `strategy` 维度必须真的能区分策略，否则「多策略并行观察」是空话。"""
    app = _app(obs_db_url, _FakeHistory())
    async with _client(app) as client:
        ma = await client.post(
            "/api/v1/analytics/backtest/observations",
            json=_payload(request_id="00000000-0000-4000-8000-00000000e001", label="均线"),
            headers=HEADERS,
        )
        assert ma.status_code == 200
        assert ma.json()["strategy"] == "ma_cross"
        # 均线策略下 RSI 参数必须留空，避免前端把无关参数当生效参数展示。
        assert ma.json()["params"]["rsi_period"] is None

    app_rsi = _app(obs_db_url, _FakeHistory(rows=RSI_ROWS))
    async with _client(app_rsi) as client:
        rsi = await client.post(
            "/api/v1/analytics/backtest/observations",
            json=_payload(
                request_id="00000000-0000-4000-8000-00000000e002",
                label="RSI",
                strategy="rsi_reversal",
                rsi_period=2,
                oversold="20",
                overbought="80",
            ),
            headers=HEADERS,
        )
        assert rsi.status_code == 200
        body = rsi.json()
        assert body["strategy"] == "rsi_reversal"
        assert body["params"]["rsi_period"] == 2
        assert body["params"]["oversold"] == "20.00"
        assert body["metrics"]["trade_count"] == 1

        only_rsi = (
            await client.get(
                "/api/v1/analytics/backtest/observations?strategy=rsi_reversal", headers=HEADERS
            )
        ).json()
        assert only_rsi["total"] == 1
        assert only_rsi["items"][0]["label"] == "RSI"

        only_ma = (
            await client.get(
                "/api/v1/analytics/backtest/observations?strategy=ma_cross", headers=HEADERS
            )
        ).json()
        assert only_ma["total"] == 1
        assert only_ma["items"][0]["label"] == "均线"
