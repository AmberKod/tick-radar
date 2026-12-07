"""通达信报价备用源（标准市场 TCP 7709 / 扩展市场 MAC-EX TCP 7727）。

**为什么需要它**：本机网络出口的应用管控拦截了新浪与东方财富——`hq.sinajs.cn` 的
TLS 握手被直接丢弃、HTTP 返回 `Application Control Violation` 拦截页，东方财富的
`/api/qt/ulist.np/get` 一律 `RemoteDisconnected`。于是「腾讯 → 新浪」降级链的后半段
在生产环境里根本接不通，而腾讯一直成功又让这个洞长期静默。通达信走二进制 TCP，
不受同一策略影响，实测与腾讯收盘价逐位一致、盘中差一个 tick、延迟更低。

本模块只做三件事：
1. 把阻塞的 TCP 客户端放进线程池，避免阻塞事件循环；
2. 把 DataFrame 行序列化成 JSON 作为「原始记录」，交给 domain 层统一解析；
3. 把上游不稳定的异常收敛成稳定的 `ProviderFailure` 错误码。

口径（写死，不许放宽）：
- **不带源端时间戳**：报价字段里没有时间列。`parse_tdx_quote` 因此把
  `source_time_raw` / `market_timestamp` 记为 None、时区基准记 `UNAVAILABLE`，
  绝不拿接收时刻冒充来源时刻。
- **延迟按市场分别声明**（2026-12-07 开盘时段实测，见 `tdx_lag_scan.py` 与进度表
  V2.74）：美股 900 秒、港股 900 秒、沪深 5 秒。该源不带时间戳，若只按缓存接收时间判
  新鲜度，接收时刻就是当前时刻，15 分钟前的价格会被当成实时价。因此
  `declared_delay_seconds` 按市场返回实测值，由服务层把来源时间折算为
  「接收时刻 − 延迟」，交给既有 180 秒阈值判定——美股与港股自动落 `STALE`，告警与
  归因不会误用；沪深折算后约 5 秒，正常判为新鲜。
  **未实测的市场返回 None 而不是 0**：None 是「不知道」，0 是「确认无延迟」，两者
  在时效判定上是相反的含义。
- **float32**：协议返回单精度浮点（205.02 会取成 205.02000427246094），统一量化到
  0.0001 再定点输出，禁止 `normalize()` 直接输出科学计数法。
- **代码映射**：CN 按代码首位分沪(1)/深(0)；北交所未验证，`tdx_symbol_key` 直接返回
  None 不发请求。港美走 `ExMarket.HK_MAIN_BOARD` / `ExMarket.US_STOCK`。
"""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from cross_market.modules.market_data.application.ports import ProviderFailure
from cross_market.modules.market_data.domain.quotes import (
    TDX_MARKETS,
    parse_tdx_quote,
    tdx_symbol_key,
)

# 单次请求最多 50 个代码，与 QuoteSource 端口约定一致。
MAX_SYMBOLS = 50
PRICE_QUANTUM = Decimal("0.0001")
# 报价字段里没有时间列，这条说明会写进证据与文档，避免被当成「零延迟」。
TIME_BASIS = "NO_SOURCE_TIMESTAMP"


def tdx_price(value) -> str | None:
    """float32 量化到 0.0001 后定点输出；非正数与 NaN 一律返回 None。"""
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite() or number <= 0:
        return None
    quantized = number.quantize(PRICE_QUANTUM, rounding=ROUND_HALF_UP).normalize()
    # 只调 normalize() 会得到 1.513E+3；必须再走定点格式（与 V2.63 同一个坑）。
    return format(quantized, "f")


class TdxQuoteSource:
    """通达信报价源；进程内复用两条连接（标准市场与扩展市场各一条）。

    实现 `application.ports.QuoteSource`：`fetch` 返回 `{供应商代码: 序列化记录}`，
    `parse` 交给 `domain.quotes.parse_tdx_quote`。供应商代码是「市场号:代码」，
    与腾讯的 `sh600519` 同级，会原样进 `provider_symbol`，因此不能拿统一 symbol 冒充。
    """

    name = "tdx"
    time_basis = TIME_BASIS

    def __init__(
        self,
        ex_hosts: list[str] | None = None,
        *,
        timeout: float = 10.0,
        us_delay_seconds: int | None = 900,
        hk_delay_seconds: int | None = 900,
        cn_delay_seconds: int | None = 5,
    ):
        # ex_hosts 只用于港美（7727）；CN 走标准市场 7709，主机列表来自协议自带配置。
        # 两个端口的主机不能混用——拿 7727 的地址去连 7709 会直接握手失败。
        self.ex_hosts = ex_hosts or []
        self.timeout = timeout
        # 三个市场的延迟都是 2026-12-07 开盘时段实测值（滞后对齐扫描，各约 300 轮）：
        # 美股 900 秒是交易所对免费行情的 15 分钟规则；港股同样约 907 秒，与腾讯同慢，
        # 说明中国香港在现有免费源里没有实时路径；沪深约 4.6 秒，按 5 秒声明。
        # None / 0 表示不声明，此时报价不会带来源时间，age 也就无从计算。
        self.us_delay_seconds = us_delay_seconds
        self.hk_delay_seconds = hk_delay_seconds
        self.cn_delay_seconds = cn_delay_seconds
        self._clients: dict[str, object] = {}
        self._lock = threading.Lock()

    def symbol_key(self, symbol: str) -> str | None:
        return tdx_symbol_key(symbol)

    def parse(self, symbol: str, raw: str) -> dict:
        return parse_tdx_quote(symbol, raw)

    def declared_delay_seconds(self, market: str) -> int | None:
        """源端已知的固定延迟；未实测的市场返回 None，不猜 0。

        2026-12-07 开盘时段用滞后对齐扫描实测（各约 300 轮、网格 ±1200 秒步长 20 秒）：
        - 美股 900 秒：交易所对免费行情的 15 分钟规则。
        - 港股约 907 秒：与腾讯同慢，中国香港在现有免费源里没有实时路径，只能作延迟
          行情监视。声明 900 让它自动落 STALE，避免被当成实时价。
        - 沪深约 4.6 秒：相对腾讯自身 4.59 秒的源龄，对齐滞后为 0 且中位偏差 0.0 bps，
          即通达信沪深是实时的。按 5 秒声明，折算后仍远低于 180 秒阈值。

        返回 None 表示「不知道」，与 0（确认无延迟）是相反的含义——不要为了「看起来
        新鲜」而把未实测的市场声明成 0。
        """
        declared = {
            "US": self.us_delay_seconds,
            "HK": self.hk_delay_seconds,
            "CN": self.cn_delay_seconds,
        }
        return declared.get(market) or None

    def _connect(self, kind: str):
        """按市场类别建连并缓存；失败不缓存，下一次调用重试。"""
        client = self._clients.get(kind)
        if client is not None:
            return client
        if kind == "cn":
            from cross_market.modules.market_data.infrastructure.tdx_protocol.mac.client import (
                MacClient,
            )

            # best_host 会漂移（实测 111.229.247.189 已握手超时），一律按延迟重选。
            client = MacClient.from_best_host(None, timeout=self.timeout, ping_timeout=3)
        else:
            from cross_market.modules.market_data.infrastructure.tdx_protocol.ex.mac_client import (
                MacExClient,
            )

            client = MacExClient.from_best_host(
                self.ex_hosts or None, timeout=self.timeout, ping_timeout=3
            )
        client.connect()
        self._clients[kind] = client
        return client

    def _reset(self) -> None:
        for client in self._clients.values():
            try:
                client.close()
            except Exception:  # noqa: BLE001 - 关闭失败不该掩盖真正的错误码
                pass
        self._clients.clear()

    def _fetch_sync(self, keys: list[str]) -> dict[str, str]:
        from cross_market.modules.market_data.infrastructure.tdx_protocol.mac.enums import (
            ExMarket,
        )

        # 键形如「市场号:代码」，市场号来自 domain.quotes.TDX_MARKETS。
        cn_ids = {TDX_MARKETS["SH"], TDX_MARKETS["SZ"]}
        cn = [key for key in keys if int(key.split(":")[0]) in cn_ids]
        hk = [key for key in keys if int(key.split(":")[0]) == TDX_MARKETS["HK"]]
        us = [key for key in keys if int(key.split(":")[0]) == TDX_MARKETS["US"]]
        records: dict[str, str] = {}
        with self._lock:
            try:
                if cn:
                    frame = self._connect("cn").get_stock_quotes(
                        [
                            (int(key.split(":")[0]), key.split(":")[1])
                            for key in cn
                        ]
                    )
                    records.update(self._rows_to_records(frame, cn))
                for kind, group, enum in (
                    ("hk", hk, ExMarket.HK_MAIN_BOARD),
                    ("us", us, ExMarket.US_STOCK),
                ):
                    if not group:
                        continue
                    frame = self._connect(kind).goods_quotes(
                        [(enum, key.split(":")[1]) for key in group]
                    )
                    records.update(self._rows_to_records(frame, group))
            except Exception as exc:  # 上游异常类型不稳定，统一收敛为稳定失败
                self._reset()
                raise ProviderFailure(f"PROVIDER_UNAVAILABLE:{type(exc).__name__}") from exc
        return records

    @staticmethod
    def _rows_to_records(frame, keys: list[str]) -> dict[str, str]:
        """只保留本次请求的标的，其余行（上游可能多给）直接丢弃。"""
        by_market = {key.split(":")[1]: key.split(":")[0] for key in keys}
        records: dict[str, str] = {}
        if frame is None or getattr(frame, "empty", True):
            return records
        for _, row in frame.iterrows():
            code = str(row.get("code") or "").strip()
            market_id = by_market.get(code)
            if market_id is None:
                continue
            price = tdx_price(row.get("close"))
            previous = tdx_price(row.get("pre_close"))
            if price is None or previous is None:
                continue
            name = row.get("name")
            records[f"{market_id}:{code}"] = json.dumps(
                {
                    "price": price,
                    "prev_close": previous,
                    "name": str(name).strip() if name is not None else None,
                },
                ensure_ascii=False,
            )
        return records

    async def fetch(self, symbols: list[str]) -> tuple[dict[str, str], datetime]:
        if not 1 <= len(symbols) <= MAX_SYMBOLS:
            raise ProviderFailure("PROVIDER_SYMBOL_LIMIT")
        keys = [key for key in (tdx_symbol_key(symbol) for symbol in symbols) if key]
        # 未验证覆盖的证券不猜测代码，也不为它们发出请求。
        if not keys:
            return {}, datetime.now(UTC)
        try:
            async with asyncio.timeout(self.timeout * 2):
                records = await asyncio.to_thread(self._fetch_sync, keys)
        except TimeoutError as exc:
            raise ProviderFailure("PROVIDER_TIMEOUT") from exc
        return records, datetime.now(UTC)
