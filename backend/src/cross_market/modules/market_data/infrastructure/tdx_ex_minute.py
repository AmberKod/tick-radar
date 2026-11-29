"""港/美股 15 分钟 K：通达信 MAC-EX（TCP 7727）只读适配器。

协议来自 vendored `tdx_protocol`（easy-tdx 1.20.8，MIT）。本模块只做三件事：
1. 把阻塞的 TCP 客户端放进线程池执行，避免阻塞事件循环；
2. 把上游「日期=交易所交易日、时间=北京时钟」的标签还原为 UTC 时间戳；
3. 量化 float32 价格、保留供应商原始字符串，失败只抛稳定异常。

已知上游限制（参考项目实测，本模块不掩盖）：
- 单次最多 700 根，分钟线仅覆盖近 1–3 个交易日；
- 价格为 float32，需量化到 4 位小数；
- 港股分钟成交量需 ×100（1 手 = 100 股口径差异）；
- 协议非官方、授权与实时性未核验，仅作观察数据源。
"""

from __future__ import annotations

import asyncio
import threading
from datetime import UTC, date, datetime, timedelta
from datetime import time as dtime
from decimal import Decimal
from zoneinfo import ZoneInfo

from cross_market.modules.market_data.application.minute_schemas import MinuteBar

MAX_BARS_PER_REQUEST = 700
_OVERFETCH = 20
_BEIJING = ZoneInfo("Asia/Shanghai")
_NEW_YORK = ZoneInfo("America/New_York")
_MARKETS = {"HK": ("HK_MAIN_BOARD", "HKEX"), "US": ("US_STOCK", "NYSE")}


class TdxExFailure(RuntimeError):
    """上游不可达、协议错误或返回空集；调用方统一转 503，不透传原始异常。"""


def _us_timestamp(session_day: date, clock: dtime) -> datetime:
    """还原美股分钟线时间。

    上游日期是美股交易日、时间分量是北京时钟：例如 `11-27 02:00` 实为
    美东 11-27 13:00（半日市收盘）。先按当日美东偏移回推，再换算 UTC。
    """
    et_offset = datetime.combine(session_day, dtime(12, 0), tzinfo=_NEW_YORK).utcoffset()
    hours = 8 - int((et_offset or timedelta(0)).total_seconds() // 3600)
    naive = datetime.combine(session_day, clock) - timedelta(hours=hours)
    if naive.date() != session_day:
        # 凌晨标签属于同一交易日的下午时段，回推后需归位到交易日当天。
        naive += timedelta(days=1)
    return naive.replace(tzinfo=_NEW_YORK).astimezone(UTC)


def _hk_timestamp(session_day: date, clock: dtime) -> datetime:
    return datetime.combine(session_day, clock, tzinfo=_BEIJING).astimezone(UTC)


def _price(value: float) -> str:
    # float32 尾数噪声必须量化，否则前端会出现随机末位抖动。
    return format(Decimal(str(round(float(value), 4))), "f")


def _volume(value: float, *, market: str) -> str:
    scaled = float(value) * 100 if market == "HK" else float(value)
    return format(Decimal(str(round(scaled, 4))), "f")


class TdxExMinuteSource:
    """进程内单连接 + 线程串行；连接失败自动丢弃并允许下次重建。"""

    def __init__(self, hosts: list[str], *, timeout: float = 10.0):
        self.hosts = hosts
        self.timeout = timeout
        self._client = None
        self._lock = threading.Lock()

    def _connect(self):
        from cross_market.modules.market_data.infrastructure.tdx_protocol.ex.mac_client import (
            MacExClient,
        )

        if self._client is None:
            self._client = MacExClient.from_best_host(
                self.hosts, timeout=self.timeout, ping_timeout=3
            )
            self._client.connect()
        return self._client

    def _reset(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
        self._client = None

    def _fetch_sync(self, symbol: str, count: int) -> list[MinuteBar]:
        from cross_market.modules.market_data.infrastructure.tdx_protocol.mac.enums import (
            ExMarket,
            Period,
        )

        market, _, code = symbol.partition(":")
        if market not in _MARKETS:
            raise TdxExFailure("仅支持 HK/US")
        enum_name = _MARKETS[market][0]
        with self._lock:
            try:
                client = self._connect()
                frame = client.goods_kline(
                    getattr(ExMarket, enum_name), code, Period.MIN_15, count=count
                )
            except Exception as exc:  # 上游异常类型不稳定，统一收敛为稳定失败
                self._reset()
                raise TdxExFailure(f"{type(exc).__name__}") from exc
        if frame is None or frame.empty:
            raise TdxExFailure("上游返回空集")

        rows: list[MinuteBar] = []
        for _, row in frame.iterrows():
            label = row.get("datetime")
            if not isinstance(label, datetime):
                continue
            session_day, clock = label.date(), label.time().replace(second=0, microsecond=0)
            if market == "US":
                stamp = _us_timestamp(session_day, clock)
            else:
                stamp = _hk_timestamp(session_day, clock)
            rows.append(
                MinuteBar(
                    timestamp=stamp,
                    source_time_raw=label.strftime("%Y%m%d%H%M%S"),
                    open=_price(row.get("open")),
                    high=_price(row.get("high")),
                    low=_price(row.get("low")),
                    close=_price(row.get("close")),
                    volume=_volume(row.get("vol"), market=market),
                )
            )
        if not rows:
            raise TdxExFailure("上游返回无有效Bar")
        rows.sort(key=lambda bar: bar.timestamp)
        # 同一时间戳只保留最后一根，防止上游重复下发。
        deduped: dict[datetime, MinuteBar] = {bar.timestamp: bar for bar in rows}
        return [deduped[key] for key in sorted(deduped)]

    async def fetch(self, symbol: str, limit: int = 320) -> list[MinuteBar]:
        count = min(MAX_BARS_PER_REQUEST, max(1, limit) + _OVERFETCH)
        return await asyncio.to_thread(self._fetch_sync, symbol, count)
