"""富途历史 K 线适配器与「富途优先、腾讯兜底」降级链测试。

重点钉住四件事：
1. 腾讯 provider（`sh600519`）能正确转成富途代码，且**不猜美股交易所后缀**；
2. `volume_precision` 必须还原，否则成交量会放大 1000 倍；
3. 单次上限 370，超出靠 `next_time` 往前翻，翻完仍是升序；
4. 富途任何失败都不能把原本可用的历史查询弄成 503。
"""

import json
from datetime import UTC, date, datetime

import httpx
import pytest

from cross_market.modules.market_data.application.history import HistoryService
from cross_market.modules.market_data.infrastructure.futu_history import (
    FutuHistoryFailure,
    FutuHistorySource,
    futu_code_from_provider,
    parse_futu_bars,
)
from cross_market.modules.market_data.infrastructure.futu_token import FutuTokenStore
from cross_market.shared.config import Settings

FUTU_HOST = "webapi.futunn.com"
TENCENT_HOST = "web.ifzq.gtimg.cn"


@pytest.fixture(autouse=True)
def fixed_history_time(monkeypatch):
    """固定「当地昨天」，避免测试随真实日期漂移。"""

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 13, 12, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr("cross_market.modules.market_data.application.history.datetime", Clock)


def bar(day=20261211, open_=1542.0, close=1542.0, high=1550.0, low=1530.0, volume=1000):
    return {
        "date": day,
        "open": open_,
        "close": close,
        "high": high,
        "low": low,
        "volume": volume,
    }


def page(*bars, next_time=None, precision=0, ret_code=0):
    if ret_code != 0:
        return {"ret_code": ret_code, "ret_msg": "failed"}
    data = {"kline_list": list(bars), "volume_precision": precision}
    if next_time is not None:
        data["next_time"] = next_time
    return {"ret_code": 0, "ret_msg": "success", "data": data}


def tencent_page(rows):
    document = {"code": 0, "data": {"sh600519": {"day": rows}}}
    return f"kline_day_sh600519={json.dumps(document)};".encode()


def token_file(tmp_path, **overrides):
    record = {"access_token": "tok", "refresh_token": "", "client_id": ""}
    record.update(overrides)
    path = tmp_path / "futu_token.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


# --- 代码映射 ---------------------------------------------------------------


@pytest.mark.parametrize(
    "provider,expected",
    [
        ("sh600519", "SH.600519"),
        ("sz000001", "SZ.000001"),
        ("bj920001", "BJ.920001"),
        ("hk00700", "HK.00700"),
        ("usAAPL", "US.AAPL"),
        ("usBRK.B", "US.BRK.B"),
        # 过短或未知前缀不映射
        ("sh", None),
        ("xx600519", None),
        ("", None),
    ],
)
def test_futu_code_from_provider(provider, expected):
    assert futu_code_from_provider(provider) == expected


def test_futu_code_keeps_us_exchange_suffix_ambiguous():
    """`BRK.A` 与 AMEX 后缀 `.A` 无法区分，宁可原样传给富途让它拒绝，也不猜。"""
    assert futu_code_from_provider("usBRK.A") == "US.BRK.A"


# --- 记录解析 ---------------------------------------------------------------


def test_parse_bars_basic_and_ordering():
    bars = parse_futu_bars([bar(20261210), bar(20261211)], 2, end=date(2026, 12, 12))
    assert [b.date.isoformat() for b in bars] == ["2026-12-10", "2026-12-11"]
    assert bars[-1].close == "1542"
    assert bars[-1].volume == "1000"


def test_parse_bars_restores_volume_precision():
    bars = parse_futu_bars([bar(volume=1500)], 1, volume_precision=3)
    assert bars[0].volume == "1.5"


@pytest.mark.parametrize(
    "rows",
    [
        [bar(20261211), bar(20261210)],  # 日期倒序
        [bar(low=1600.0)],  # 最低价高于收盘价
        [bar(high=1400.0)],  # 最高价低于收盘价
        [bar(open_=0)],  # 价格非正
        [{"date": "20261211"}],  # 日期类型错误
        [{"date": 2026121}],  # 日期位数错误
        ["not-a-dict"],
    ],
)
def test_parse_bars_rejects_invalid(rows):
    with pytest.raises(FutuHistoryFailure):
        parse_futu_bars(rows, 5, end=date(2026, 12, 12))


def test_parse_bars_rejects_rows_beyond_end():
    with pytest.raises(FutuHistoryFailure):
        parse_futu_bars([bar(20261211)], 1, end=date(2026, 12, 10))


# --- 抓取 -------------------------------------------------------------------


async def test_fetch_single_page_passes_adjustment_and_token():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["ktype"] = request.url.params.get("ktype")
        seen["autype"] = request.url.params.get("autype")
        seen["num"] = request.url.params.get("num")
        seen["end"] = request.url.params.get("end")
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json=page(bar(20261210), bar(20261211)))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = FutuHistorySource(client, FutuTokenStore(client, access_token="tok"))
        bars = await source.fetch("sh600519", "qfq", 2, end=date(2026, 12, 12))

    assert seen == {
        "ktype": "2",
        "autype": "1",
        "num": "2",
        "end": "2026-12-12",
        "auth": "Bearer tok",
    }
    assert len(bars) == 2


async def test_fetch_pages_backwards_and_keeps_ascending_order():
    seen: list = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params.get("next_time"))
        if len(seen) == 1:
            return httpx.Response(
                200,
                json=page(bar(20261210), bar(20261211), bar(20261212), next_time=1795000000000),
            )
        return httpx.Response(200, json=page(bar(20261207), bar(20261208), bar(20261209)))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = FutuHistorySource(client, FutuTokenStore(client, access_token="tok"))
        bars = await source.fetch("sh600519", "raw", 5, end=date(2026, 12, 12))

    assert len(bars) == 5
    assert [b.date.day for b in bars] == [8, 9, 10, 11, 12]
    assert seen[0] is None
    assert seen[1] == "1795000000000"


async def test_fetch_stops_when_pages_overlap():
    """游标重叠时立刻停下，不能靠同一批数据把循环撑满。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=page(bar(20261211), next_time=1795000000000))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = FutuHistorySource(client, FutuTokenStore(client, access_token="tok"))
        bars = await source.fetch("sh600519", "raw", 10, end=date(2026, 12, 12))

    assert [b.date.day for b in bars] == [11]


async def test_fetch_quota_exceeded_has_its_own_code():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=page(ret_code=-12))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = FutuHistorySource(client, FutuTokenStore(client, access_token="tok"))
        with pytest.raises(FutuHistoryFailure) as exc:
            await source.fetch("sh600519", "raw", 5, end=date(2026, 12, 12))

    assert exc.value.code == "FUTU_HISTORY_QUOTA_EXCEEDED"


async def test_fetch_permission_denied_has_its_own_code():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=page(ret_code=-9))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = FutuHistorySource(client, FutuTokenStore(client, access_token="tok"))
        with pytest.raises(FutuHistoryFailure) as exc:
            await source.fetch("sh600519", "raw", 5, end=date(2026, 12, 12))

    assert exc.value.code == "FUTU_HISTORY_PERMISSION_DENIED"


async def test_fetch_unauthorized_without_refresh_token():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = FutuHistorySource(client, FutuTokenStore(client, access_token="tok"))
        with pytest.raises(FutuHistoryFailure) as exc:
            await source.fetch("sh600519", "raw", 5, end=date(2026, 12, 12))

    assert exc.value.code == "FUTU_HISTORY_AUTH"


async def test_fetch_refreshes_token_and_retries_once(tmp_path):
    path = token_file(tmp_path, access_token="old", refresh_token="r", client_id="c")

    def handler(request: httpx.Request) -> httpx.Response:
        if "oauth2/token" in str(request.url):
            return httpx.Response(200, json={"access_token": "new", "expires_in": 7200})
        if request.headers.get("authorization") == "Bearer old":
            return httpx.Response(401)
        return httpx.Response(200, json=page(bar()))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = FutuHistorySource(client, FutuTokenStore(client, path=path))
        bars = await source.fetch("sh600519", "raw", 1, end=date(2026, 12, 12))

    assert len(bars) == 1
    assert json.loads(path.read_text(encoding="utf-8"))["access_token"] == "new"


async def test_fetch_rejects_unsupported_adjustment():
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("不支持的复权方式不应发出请求")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = FutuHistorySource(client, FutuTokenStore(client, access_token="tok"))
        with pytest.raises(FutuHistoryFailure) as exc:
            await source.fetch("sh600519", "hfq2", 5, end=date(2026, 12, 12))

    assert exc.value.code == "FUTU_HISTORY_UNSUPPORTED"


# --- 与 HistoryService 的降级链 ---------------------------------------------


async def test_service_prefers_futu_and_labels_source(tmp_path):
    path = token_file(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == FUTU_HOST:
            return httpx.Response(200, json=page(bar(20261210), bar(20261211)))
        return httpx.Response(
            200, content=tencent_page([["2026-12-11", "10.00", "11.00", "12.00", "9.00", "100"]])
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = HistoryService(client, Settings(futu_token_file=str(path)))
        result = await service.get_history("CN:600519", 2)

    assert result.source == "futu_openapi"
    assert [b.date.isoformat() for b in result.bars] == ["2026-12-10", "2026-12-11"]
    assert any("富途" in warning for warning in result.warnings)


async def test_service_falls_back_to_tencent_when_futu_quota_exhausted(tmp_path):
    path = token_file(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == FUTU_HOST:
            return httpx.Response(200, json=page(ret_code=-12))
        return httpx.Response(
            200, content=tencent_page([["2026-12-11", "10.00", "11.00", "12.00", "9.00", "100"]])
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = HistoryService(client, Settings(futu_token_file=str(path)))
        result = await service.get_history("CN:600519", 1)

    assert result.source == "tencent_history_public"
    assert len(result.bars) == 1
    assert any("腾讯" in warning for warning in result.warnings)


async def test_service_without_token_never_calls_futu():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host != FUTU_HOST
        return httpx.Response(
            200, content=tencent_page([["2026-12-11", "10.00", "11.00", "12.00", "9.00", "100"]])
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = HistoryService(client, Settings())
        result = await service.get_history("CN:600519", 1)

    assert result.source == "tencent_history_public"


async def test_service_disables_futu_by_switch(tmp_path):
    path = token_file(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host != FUTU_HOST
        return httpx.Response(
            200, content=tencent_page([["2026-12-11", "10.00", "11.00", "12.00", "9.00", "100"]])
        )

    settings = Settings(futu_token_file=str(path), futu_history_enabled=False)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = HistoryService(client, settings)
        result = await service.get_history("CN:600519", 1)

    assert result.source == "tencent_history_public"
