"""定时趋势播报与 5 分钟滚动锚点 / 飞书卡片 / Telegram 分段专项测试。"""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import fakeredis.aioredis
import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from PIL import Image
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cross_market.modules.exchange_trends.domain.trends import (
    anchor_5m_price,
    build_contract_trend,
    empty_anchor,
    update_anchor,
)
from cross_market.modules.exchange_trends.infrastructure.models import ExchangeTrendCandidate
from cross_market.modules.notifications.application import service as notif_service
from cross_market.modules.notifications.application.symbol_names import (
    DEFAULT_SYMBOL_NAMES,
    display_symbol,
    load_symbol_names,
    normalize_symbol_code,
    short_symbol,
    update_symbol_names,
)
from cross_market.modules.notifications.application.trend_digest import (
    DigestServices,
    _append_tables,
    build_trend_digest,
    current_slot,
    run_due_trend_digests,
    send_trend_digest_now,
)
from cross_market.modules.notifications.infrastructure import channels
from cross_market.modules.notifications.infrastructure.kline_image import (
    change_style,
    render_candlestick_png,
)
from cross_market.modules.notifications.infrastructure.models import (
    InboxMessage,
    NotificationDelivery,
    NotificationOutbox,
)
from cross_market.modules.notifications.interfaces.router import router as notif_router
from cross_market.modules.portfolio.infrastructure.models import Account, PositionProjection
from cross_market.modules.securities.infrastructure.models import Security
from cross_market.modules.system.application.trend_digest_settings import (
    TrendDigestRuleInput,
    create_trend_digest,
    list_trend_digests,
)
from cross_market.modules.system.infrastructure.models import SystemSetting
from cross_market.modules.watchlist.infrastructure.models import WatchlistGroup, WatchlistItem
from cross_market.shared.exceptions import register_exception_handlers

TABLES = [
    SystemSetting.__table__,
    Security.__table__,
    WatchlistGroup.__table__,
    WatchlistItem.__table__,
    Account.__table__,
    PositionProjection.__table__,
    ExchangeTrendCandidate.__table__,
    NotificationOutbox.__table__,
    NotificationDelivery.__table__,
    InboxMessage.__table__,
]
TOKEN = {"Authorization": "Bearer test-token"}


def test_five_minute_rolling_anchor_computes_change_5m_pct():
    t0 = datetime(2026, 12, 19, 4, 0, tzinfo=UTC)
    anchor = empty_anchor()
    # 连续推进 6 分钟，第 0 分钟价格 100，第 5 分钟价格 102.5 -> +2.50%
    for minute, price in [(0, "100"), (1, "100.5"), (2, "101"), (3, "101.2"), (4, "102")]:
        anchor = update_anchor(anchor, price, t0 + timedelta(minutes=minute))
    t5 = t0 + timedelta(minutes=5)
    assert anchor_5m_price(anchor, t5) == "100"
    dto, updated = build_contract_trend(
        {
            "symbol": "BTCUSDT",
            "last_price": "102.5",
            "change_24h_raw": "0.025",
            "source_time_raw": "1797653100000",
        },
        anchor,
        t5,
    )
    assert dto["change_5m_pct"] == "2.50"
    assert len(updated["minute_points"]) == 6


async def test_feishu_interactive_card_and_telegram_chunking():
    seen_feishu = []

    def feishu_handler(request):
        seen_feishu.append(json.loads(request.content))
        return httpx.Response(200, json={"code": 0})

    sender = channels.ChannelSender(transport=httpx.MockTransport(feishu_handler))
    sender.configs = {
        "FEISHU": {"webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/qa", "secret": "s"}
    }
    card = {
        "config": {"wide_screen_mode": True},
        "header": {"title": {"tag": "plain_text", "content": "趋势卡片"}, "template": "red"},
        "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": "**BTCUSDT** +2.50%"}}],
    }
    async with sender:
        await sender.send("FEISHU", "标题", "短正文", {"feishu_card": card})
    assert seen_feishu[0]["msg_type"] == "interactive"
    assert seen_feishu[0]["card"]["header"]["template"] == "red"
    assert "sign" in seen_feishu[0]

    # Telegram 超长消息按换行自动拆分为多段发送
    seen_tg = []

    def tg_handler(request):
        seen_tg.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    long_text = "\n".join(f"LINE-{idx:03d}: " + ("X" * 90) for idx in range(60))
    tg_sender = channels.ChannelSender(transport=httpx.MockTransport(tg_handler))
    tg_sender.configs = {
        "TELEGRAM": {
            "bot_token": "123456:AAaaBBbbCCccDDddEEeeFFffGGgg",
            "chat_id": "99",
            "proxy_url": "",
        }
    }
    async with tg_sender:
        await tg_sender.send("TELEGRAM", "长报告", "短正文", {"full_text": long_text})
    assert len(seen_tg) >= 2
    assert all(len(item["text"]) <= 3800 for item in seen_tg)


@pytest.fixture
async def factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'digest.db'}")
    async with engine.begin() as conn:
        for table in TABLES:
            await conn.run_sync(table.create)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def _fake_services(redis):
    bitget_pos = SimpleNamespace(
        account=SimpleNamespace(account_equity="568.04", unrealized_pl="-12.30"),
        positions=[
            SimpleNamespace(
                symbol="BTCUSDT",
                hold_side="long",
                leverage="20",
                mark_price="95200",
                unrealized_pl="18.50",
            ),
            SimpleNamespace(
                symbol="ETHUSDT",
                hold_side="short",
                leverage="10",
                mark_price="3400",
                unrealized_pl="-30.80",
            ),
        ],
    )
    bitget_trends = SimpleNamespace(
        contracts=[
            SimpleNamespace(
                symbol="BTCUSDT",
                last_price="95200",
                change_5m_pct="1.85",
                change_1h_pct="2.40",
                change_24h_pct="3.10",
                change_7d_pct="5.00",
            ),
            SimpleNamespace(
                symbol="ETHUSDT",
                last_price="3400",
                change_5m_pct="-0.60",
                change_1h_pct="-1.10",
                change_24h_pct="-2.00",
                change_7d_pct="-4.00",
            ),
            SimpleNamespace(
                symbol="SOLUSDT",
                last_price="210",
                change_5m_pct="3.20",
                change_1h_pct="4.50",
                change_24h_pct="6.80",
                change_7d_pct="12.00",
            ),
        ]
    )
    stock_quotes = SimpleNamespace(
        quotes=[
            SimpleNamespace(
                symbol="CN:600519",
                name="贵州茅台",
                price="1542.00",
                change_percent="2.15",
            )
        ]
    )
    return DigestServices(
        exchange_account_bitget=SimpleNamespace(get_positions=AsyncMock(return_value=bitget_pos)),
        exchange_trends_bitget=SimpleNamespace(get_trends=AsyncMock(return_value=bitget_trends)),
        quote_service=SimpleNamespace(snapshot=AsyncMock(return_value=stock_quotes)),
        redis=redis,
    )


async def test_trend_digest_builds_contracts_candidates_stocks_and_dispatches_to_selected_channels(
    factory,
):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    services = _fake_services(redis)
    now = datetime(2026, 12, 19, 4, 7, tzinfo=UTC)  # 北京时间 12:07 -> 5m slot = 12:05

    async with factory() as session:
        async with session.begin():
            sec = Security(
                id="sec-1",
                symbol="CN:600519",
                name="贵州茅台",
                market="CN",
                exchange="SSE",
                security_type="STOCK",
                currency="CNY",
                status="ACTIVE",
                asset_class="EQUITY",
            )
            grp = WatchlistGroup(id="grp-1", name="核心", position=1)
            wl = WatchlistItem(id="wl-1", group_id="grp-1", security_id="sec-1", position=1)
            cand = ExchangeTrendCandidate(venue="BITGET", symbol="SOLUSDT")
            session.add_all([sec, grp, wl, cand])
            rule = await create_trend_digest(
                session,
                TrendDigestRuleInput(
                    name="5分钟全监控快报",
                    enabled=True,
                    interval_minutes=5,
                    channels=["FEISHU", "EMAIL"],
                    scopes=["BITGET_POSITIONS", "BITGET_CANDIDATES", "STOCK_WATCHLIST"],
                    min_change_pct="1.5",
                    top_n=10,
                ),
            )

    # 第 1 轮运行：命中槽位 12:05，且最大异动 SOLUSDT +3.20% >= 1.5% -> 仅写入 FEISHU 与 EMAIL
    async with factory() as session:
        async with session.begin():
            outcome = await run_due_trend_digests(session, services, now=now)
            assert outcome == {"enqueued": 1, "skipped": 0, "enabled": 1}

    async with factory() as session:
        rows = list(
            await session.scalars(select(NotificationOutbox).order_by(NotificationOutbox.channel))
        )
        assert [row.channel for row in rows] == ["EMAIL", "FEISHU"]
        assert rows[0].payload["explicit_channels"] is True
        assert "BTCUSDT" in rows[0].payload["full_text"]
        assert "SOLUSDT" in rows[0].payload["full_text"]
        assert "CN:600519" in rows[0].payload["full_text"]
        assert rows[0].payload["feishu_card"]["header"]["template"] == "red"
        card = rows[0].payload["feishu_card"]
        assert card["schema"] == "2.0"
        tables = [elem for elem in card["body"]["elements"] if elem.get("tag") == "table"]
        # 合约持仓 + 合约候选 + 股票自选各一张原生表格
        assert len(tables) == 3
        assert [row["symbol"] for row in tables[0]["rows"]] == [
            "**比特币 BTCUSDT**",
            "**以太坊 ETHUSDT**",
        ]
        assert tables[1]["rows"][0]["symbol"] == "**Solana SOLUSDT**"
        assert tables[2]["rows"][0]["symbol"] == "**CN:600519**"
        saved = (await list_trend_digests(session)).items[0]
        assert saved.last_slot == current_slot(5, now)
        assert saved.last_status == "SENT"

    # 同槽位再次运行：幂等跳过，不重复入队
    async with factory() as session:
        async with session.begin():
            second = await run_due_trend_digests(session, services, now=now + timedelta(seconds=30))
            assert second == {"enqueued": 0, "skipped": 0, "enabled": 1}

    # 验证显式渠道不向未选中的 TELEGRAM/BARK 自动派生
    async with factory() as session:
        async with session.begin():
            manual = await send_trend_digest_now(session, rule.id, services, now=now)
            assert manual.channels == ["FEISHU", "EMAIL"]
            await notif_service.dispatch_pending(
                session, now=now, channels=("FEISHU", "EMAIL", "TELEGRAM", "BARK")
            )
            all_channels = sorted(
                set(await session.scalars(select(NotificationOutbox.channel)))
            )
            assert all_channels == ["EMAIL", "FEISHU"]


async def test_trend_digest_positions_sorted_by_signed_change_and_card_fields(factory):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    services = _fake_services(redis)
    now = datetime(2026, 12, 19, 4, 7, tzinfo=UTC)
    async with factory() as session:
        async with session.begin():
            rule = await create_trend_digest(
                session,
                TrendDigestRuleInput(
                    name="每小时持仓",
                    enabled=True,
                    interval_minutes=60,
                    channels=["FEISHU"],
                    scopes=["BITGET_POSITIONS"],
                    top_n=10,
                ),
            )
        async with session.begin():
            preview = await build_trend_digest(session, rule, services, now=now)

    # 按 1 小时涨跌幅从高到低：BTC +2.40% 在 ETH -1.10% 之前，带序号且 1 小时周期不重复 1h 列。
    ranked = [line for line in preview.full_text.splitlines() if line[:1].isdigit()]
    assert [line.split(". ", 1)[1].split(" ", 1)[0] for line in ranked] == [
        "比特币",
        "以太坊",
    ]
    card = preview.feishu_card
    assert card["schema"] == "2.0"
    assert card["config"]["width_mode"] == "fill"
    elements = card["body"]["elements"]
    assert all(elem.get("tag") != "div" for elem in elements)
    tables = [elem for elem in elements if elem.get("tag") == "table"]
    assert len(tables) == 1
    table = tables[0]
    assert table["page_size"] == 10
    assert [col["name"] for col in table["columns"]] == [
        "symbol",
        "side",
        "price",
        "window",
        "day24",
        "pnl",
    ]
    rows = table["rows"]
    assert [row["symbol"] for row in rows] == ["**比特币 BTCUSDT**", "**以太坊 ETHUSDT**"]
    assert rows[0]["side"] == [{"text": "多20x", "color": "blue"}]
    assert rows[1]["side"] == [{"text": "空10x", "color": "orange"}]
    assert rows[0]["window"] == [{"text": "▲ +2.40%", "color": "red"}]
    assert rows[1]["window"] == [{"text": "▼ -1.10%", "color": "green"}]
    assert rows[0]["pnl"] == [{"text": "▲ +18.50U", "color": "red"}]
    assert rows[1]["pnl"] == [{"text": "▼ -30.80U", "color": "green"}]
    card_text = json.dumps(card, ensure_ascii=False)
    assert "1h <font" not in card_text
    # 指标块：账户权益 / 持仓浮盈亏 / 持仓笔数 / 涨跌分布
    grids = [elem for elem in elements if elem.get("tag") == "column_set"]
    assert len(grids) == 2
    assert "568.04 U" in card_text
    assert "多 1 · 空 1" in card_text
    assert "▲ 1 · ▼ 1" in card_text
    # 异动 TOP 彩色标签（带 ▲/▼）
    assert "<text_tag color='red'>▲ 比特币 +2.40%</text_tag>" in card_text
    assert "<text_tag color='green'>▼ 以太坊 -1.10%</text_tag>" in card_text


def test_append_tables_respects_card_table_budget():
    elements: list[dict] = []
    budget = [1]
    columns = [{"name": "symbol", "display_name": "合约", "data_type": "text", "width": "100%"}]
    rows = [{"symbol": f"SYM{i}"} for i in range(25)]
    consumed = _append_tables(elements, columns, rows, budget)
    # 全部行写入同一张表（超过 page_size 由客户端自动分页）；单卡最多 5 个表格，预算用尽后回退。
    assert consumed == 25
    assert budget[0] == 0
    assert len(elements) == 1
    table = elements[0]
    assert table["tag"] == "table"
    assert table["page_size"] == 10
    assert len(table["rows"]) == 25
    assert _append_tables(elements, columns, rows, budget) == 0
    assert len(elements) == 1


async def test_trend_digest_merges_hedge_positions_by_symbol(factory):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    positions = [
        SimpleNamespace(
            symbol="ANTUSDT",
            hold_side="long",
            leverage="20",
            mark_price="150",
            unrealized_pl="0.52",
        ),
        SimpleNamespace(
            symbol="ANTUSDT",
            hold_side="short",
            leverage="20",
            mark_price="150",
            unrealized_pl="-7.12",
        ),
        SimpleNamespace(
            symbol="BTCUSDT",
            hold_side="long",
            leverage="10",
            mark_price="46000",
            unrealized_pl="2.00",
        ),
    ]
    contracts = [
        SimpleNamespace(
            symbol="ANTUSDT",
            last_price="151.77",
            change_5m_pct="0.10",
            change_1h_pct="0.34",
            change_24h_pct="-1.31",
            change_7d_pct="0.00",
        ),
        SimpleNamespace(
            symbol="BTCUSDT",
            last_price="46502.6",
            change_5m_pct="0.10",
            change_1h_pct="0.31",
            change_24h_pct="-1.55",
            change_7d_pct="0.00",
        ),
    ]
    services = DigestServices(
        exchange_account_bitget=SimpleNamespace(
            get_positions=AsyncMock(
                return_value=SimpleNamespace(
                    account=SimpleNamespace(account_equity="583.26", unrealized_pl="-6.60"),
                    positions=positions,
                )
            )
        ),
        exchange_trends_bitget=SimpleNamespace(
            get_trends=AsyncMock(return_value=SimpleNamespace(contracts=contracts))
        ),
        redis=redis,
    )
    now = datetime(2026, 12, 19, 4, 7, tzinfo=UTC)
    async with factory() as session:
        async with session.begin():
            rule = await create_trend_digest(
                session,
                TrendDigestRuleInput(
                    name="每小时持仓",
                    enabled=True,
                    interval_minutes=60,
                    channels=["FEISHU"],
                    scopes=["BITGET_POSITIONS"],
                    top_n=10,
                ),
            )
        async with session.begin():
            preview = await build_trend_digest(session, rule, services, now=now)

    elements = preview.feishu_card["body"]["elements"]
    tables = [elem for elem in elements if elem.get("tag") == "table"]
    # 3 笔持仓（2 个合约）只生成 1 张表，不再按 10 行拆分
    assert len(tables) == 1
    rows = tables[0]["rows"]
    assert [row["symbol"] for row in rows] == ["**Anthropic ANTUSDT**", "**比特币 BTCUSDT**"]
    ant = rows[0]
    assert ant["side"] == [
        {"text": "多20x", "color": "blue"},
        {"text": "空20x", "color": "orange"},
    ]
    assert ant["pnl"] == [{"text": "▼ -6.60U", "color": "green"}]
    card_text = json.dumps(preview.feishu_card, ensure_ascii=False)
    assert "多 2 · 空 1" in card_text
    assert "浮盈亏-6.60U" in preview.title
    assert preview.item_count == 3


def test_render_candlestick_png_returns_valid_png():
    bars = [
        {
            "t": f"12-19 {i:02d}:00",
            "o": 100.0 + i,
            "h": 103.0 + i,
            "l": 98.0 + i,
            "c": 101.0 + i,
            "v": 10.0 + i,
        }
        for i in range(12)
    ]
    png = render_candlestick_png("BTCUSDT", "1H", bars)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    img = Image.open(io.BytesIO(png))
    assert img.size == (600, 380)
    with pytest.raises(ValueError):
        render_candlestick_png("BTCUSDT", "1H", [])
    # 显式传入涨跌幅时覆盖由 bars 推导的口径
    override = render_candlestick_png("BTCUSDT", "1H", bars, change_pct=-3.5)
    assert override[:8] == b"\x89PNG\r\n\x1a\n"
    flat = render_candlestick_png("BTCUSDT", "1H", bars, change_pct=0.0)
    assert flat[:8] == b"\x89PNG\r\n\x1a\n"
    titled = render_candlestick_png(
        "ZHIPUUSDT", "1H", bars, title="智谱 ZHIPUUSDT", change_pct=0.11
    )
    assert titled[:8] == b"\x89PNG\r\n\x1a\n"
    assert Image.open(io.BytesIO(titled)).size == (600, 380)
    assert change_style(2.404) == ("+2.40%", "#F53F3F", 1)
    assert change_style(-1.1) == ("-1.10%", "#00B42A", -1)
    assert change_style(0.0) == ("0.00%", "#86909C", 0)
    assert change_style(0.001) == ("0.00%", "#86909C", 0)


async def test_trend_digest_attaches_kline_chart_payload(factory):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    services = _fake_services(redis)
    base_time = datetime(2026, 12, 19, 0, tzinfo=UTC)
    bars = [
        SimpleNamespace(
            open_time_utc=base_time + timedelta(hours=i),
            open="100",
            high="102",
            low="98",
            close="101",
            volume="10",
        )
        for i in range(3)
    ]
    candle_service = SimpleNamespace(
        get_candles=AsyncMock(return_value=SimpleNamespace(bars=bars))
    )
    services.candle_service = candle_service
    now = datetime(2026, 12, 19, 4, 7, tzinfo=UTC)
    async with factory() as session:
        async with session.begin():
            rule = await create_trend_digest(
                session,
                TrendDigestRuleInput(
                    name="每小时持仓",
                    enabled=True,
                    interval_minutes=60,
                    channels=["FEISHU"],
                    scopes=["BITGET_POSITIONS"],
                    top_n=10,
                ),
            )
        async with session.begin():
            preview = await build_trend_digest(session, rule, services, now=now)
        async with session.begin():
            await send_trend_digest_now(session, rule.id, services, now=now)

    # 涨幅第一 BTCUSDT、跌幅第一 ETHUSDT 各生成一张 K 线图规格
    assert [spec["key"] for spec in preview._kline_charts] == [
        "BITGET:BTCUSDT",
        "BITGET:ETHUSDT",
    ]
    first = preview._kline_charts[0]
    assert first["interval"] == "1H"
    assert first["title"] == "比特币 BTCUSDT"
    assert preview._kline_charts[1]["title"] == "以太坊 ETHUSDT"
    # 图头涨跌幅与表格同口径（取持仓快照的 1 小时涨跌幅）
    assert first["change_pct"] == 2.4
    assert preview._kline_charts[1]["change_pct"] == -1.1
    assert first["bars"][0] == {
        "t": "12-19 08:00",
        "o": 100.0,
        "h": 102.0,
        "l": 98.0,
        "c": 101.0,
        "v": 10.0,
    }
    card_text = json.dumps(preview.feishu_card, ensure_ascii=False)
    assert '"img_key": "__kline__:BITGET:BTCUSDT"' in card_text
    assert '"img_key": "__kline__:BITGET:ETHUSDT"' in card_text
    assert "_kline_charts" not in preview.model_dump()

    async with factory() as session:
        rows = list(await session.scalars(select(NotificationOutbox)))
        digest_rows = [row for row in rows if row.payload.get("kind") == "TREND_DIGEST"]
        assert digest_rows
        assert len(digest_rows[-1].payload["feishu_kline_charts"]) == 2


@pytest.mark.parametrize("top_n,ok", [(3, True), (50, True), (2, False), (51, False)])
def test_trend_digest_top_n_bounds(top_n, ok):
    payload = dict(
        name="t",
        enabled=False,
        interval_minutes=60,
        channels=["FEISHU"],
        scopes=["BITGET_POSITIONS"],
        top_n=top_n,
    )
    if ok:
        assert TrendDigestRuleInput(**payload).top_n == top_n
    else:
        with pytest.raises(ValueError):
            TrendDigestRuleInput(**payload)


async def test_trend_digest_http_crud_and_preview(factory):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    services = _fake_services(redis)
    app = FastAPI()
    app.state.settings = SimpleNamespace(api_token=SecretStr("test-token"))
    app.state.session_factory = factory
    app.state.engine = factory.kw["bind"]
    app.state.redis = redis
    app.state.exchange_account_service = services.exchange_account_bitget
    app.state.exchange_trends_service = services.exchange_trends_bitget
    app.state.quote_service = services.quote_service
    register_exception_handlers(app)
    app.include_router(notif_router)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post(
            "/api/v1/notifications/trend-digests",
            headers=TOKEN,
            json={
                "name": "每小时趋势汇总",
                "enabled": False,
                "interval_minutes": 60,
                "channels": ["FEISHU", "TELEGRAM"],
                "scopes": ["BITGET_POSITIONS"],
                "min_change_pct": "0",
                "top_n": 10,
                "quiet_start": "01:00",
                "quiet_end": "08:00",
            },
        )
        assert created.status_code == 201
        rule_id = created.json()["id"]

        listed = await client.get("/api/v1/notifications/trend-digests", headers=TOKEN)
        assert listed.status_code == 200 and len(listed.json()["items"]) == 1

        preview = await client.post(
            f"/api/v1/notifications/trend-digests/{rule_id}/preview", headers=TOKEN
        )
        assert preview.status_code == 200
        body = preview.json()
        assert body["item_count"] == 2
        assert "BTCUSDT" in body["full_text"]
        assert body["feishu_card"]["header"]["title"]["content"] == body["title"]

        sent = await client.post(
            f"/api/v1/notifications/trend-digests/{rule_id}/send-now", headers=TOKEN
        )
        assert sent.status_code == 200
        assert sent.json()["channels"] == ["FEISHU", "TELEGRAM"]

        deleted = await client.delete(
            f"/api/v1/notifications/trend-digests/{rule_id}", headers=TOKEN
        )
        assert deleted.status_code == 204


def test_symbol_name_helpers_fall_back_to_code():
    assert normalize_symbol_code("ZHIPUUSDT") == "ZHIPU"
    assert normalize_symbol_code("TENCENTHKDUSDT") == "TENCENTHKD"
    assert normalize_symbol_code("BTCUSDC") == "BTC"
    assert display_symbol("ZHIPUUSDT", DEFAULT_SYMBOL_NAMES) == "智谱 ZHIPUUSDT"
    assert display_symbol("UNKNOWNUSDT", DEFAULT_SYMBOL_NAMES) == "UNKNOWNUSDT"
    assert short_symbol("NFLXUSDT", DEFAULT_SYMBOL_NAMES) == "奈飞"
    assert short_symbol("UNKNOWNUSDT", DEFAULT_SYMBOL_NAMES) == "UNKNOWNUSDT"


async def test_trend_digest_uses_symbol_name_overrides_and_falls_back(factory):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    positions = [
        SimpleNamespace(
            symbol="BTCUSDT",
            hold_side="long",
            leverage="10",
            mark_price="46000",
            unrealized_pl="2.00",
        ),
        SimpleNamespace(
            symbol="ZZZZUSDT",
            hold_side="short",
            leverage="5",
            mark_price="10",
            unrealized_pl="-1.00",
        ),
    ]
    contracts = [
        SimpleNamespace(
            symbol="BTCUSDT",
            last_price="46502.6",
            change_5m_pct="0.10",
            change_1h_pct="2.40",
            change_24h_pct="-1.55",
            change_7d_pct="0.00",
        ),
        SimpleNamespace(
            symbol="ZZZZUSDT",
            last_price="9.9",
            change_5m_pct="-0.10",
            change_1h_pct="-1.10",
            change_24h_pct="0.50",
            change_7d_pct="0.00",
        ),
    ]
    services = DigestServices(
        exchange_account_bitget=SimpleNamespace(
            get_positions=AsyncMock(
                return_value=SimpleNamespace(
                    account=SimpleNamespace(account_equity="583.26", unrealized_pl="1.00"),
                    positions=positions,
                )
            )
        ),
        exchange_trends_bitget=SimpleNamespace(
            get_trends=AsyncMock(return_value=SimpleNamespace(contracts=contracts))
        ),
        redis=redis,
    )
    now = datetime(2026, 12, 19, 4, 7, tzinfo=UTC)
    async with factory() as session:
        async with session.begin():
            rule = await create_trend_digest(
                session,
                TrendDigestRuleInput(
                    name="每小时持仓",
                    enabled=True,
                    interval_minutes=60,
                    channels=["FEISHU"],
                    scopes=["BITGET_POSITIONS"],
                    top_n=10,
                ),
            )
        async with session.begin():
            await update_symbol_names(session, {"BTC": "大饼"})
        async with factory() as session:
            names = await load_symbol_names(session)
        assert names["BTC"] == "大饼"
        assert names["NFLX"] == "奈飞"
        async with session.begin():
            preview = await build_trend_digest(session, rule, services, now=now)

    card_text = json.dumps(preview.feishu_card, ensure_ascii=False)
    assert "**大饼 BTCUSDT**" in card_text
    # 未命中映射的合约只显示代码，不报错
    assert "**ZZZZUSDT**" in card_text
    assert "▲ 大饼 +2.40%" in card_text
    assert "▼ ZZZZUSDT -1.10%" in card_text
