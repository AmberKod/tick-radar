import asyncio
from datetime import UTC, datetime, timedelta
from time import monotonic

import httpx

from cross_market.modules.market_data.application.minute_schemas import (
    MinuteBar,
    MinuteHistoryResponse,
)
from cross_market.modules.market_data.domain.quotes import provider_symbol
from cross_market.modules.market_data.domain.session_closure import select_session_bars
from cross_market.modules.market_data.infrastructure.alpaca_minute import AlpacaMinuteSource
from cross_market.modules.market_data.infrastructure.tdx_ex_minute import (
    TdxExFailure,
    TdxExMinuteSource,
)
from cross_market.modules.market_data.infrastructure.tencent_minute import (
    MinuteSourceFailure,
    TencentMinuteSource,
)
from cross_market.shared.config import Settings
from cross_market.shared.exceptions import AppError

CN_WARNINGS = [
    "供应商来源：腾讯公开分钟接口（tencent_minute_public）",
    "复权口径vendor_unverified：接口无复权参数，不能确认不复权或前后复权",
    "Asia/Shanghai时区由市场推断；供应商时间标签起止语义未经核实",
    "成交量保留供应商原始字符串，股或手等单位尚未核实",
    "不补午休、夜间或缺失Bar，不保证历史连续；仅剔除不落在常规交易时段内的记录",
]
TDX_WARNINGS = [
    "供应商来源：通达信扩展行情协议（tdx_mac_ex，TCP 7727），非官方公开接口",
    "上游单次最多 700 根，分钟线仅覆盖近 1–3 个交易日，不代表完整历史",
    "日期为交易所交易日、时间分量为北京时钟，已按市场偏移归一到 UTC；跨夏令时按日期判定",
    "价格为 float32，已量化到 4 位小数；港股分钟成交量按 1 手=100 股放大",
    "来源授权与实时性未核验，仅作观察数据源，不构成投资建议",
]


class MinuteHistoryService:
    def __init__(
        self,
        client: httpx.AsyncClient,
        settings: Settings,
        *,
        alpaca_client: httpx.AsyncClient | None = None,
        tdx_source: TdxExMinuteSource | None = None,
        calendar=None,
    ):
        self.source = TencentMinuteSource(client)
        self.settings = settings
        # 交易日历可选注入：缺失时只做时间差过滤，不因日历不可用而拒答。
        self.calendar = calendar
        api_key = getattr(settings, "alpaca_api_key", None)
        api_secret = getattr(settings, "alpaca_api_secret", None)
        key_val = api_key.get_secret_value().strip() if api_key is not None else ""
        secret_val = api_secret.get_secret_value().strip() if api_secret is not None else ""
        self.alpaca_source: AlpacaMinuteSource | None = (
            AlpacaMinuteSource(
                alpaca_client or client,
                api_key=key_val,
                api_secret=secret_val,
                feed=getattr(settings, "alpaca_data_feed", "iex"),
            )
            if key_val and secret_val
            else None
        )
        if tdx_source is not None:
            self.tdx_source: TdxExMinuteSource | None = tdx_source
        elif getattr(settings, "tdx_ex_enabled", False):
            # 兼容只含字段快照的 Settings（SimpleNamespace），不依赖 property。
            hosts = getattr(settings, "tdx_ex_host_list", None)
            if not hosts:
                raw = getattr(settings, "tdx_ex_hosts", "")
                hosts = [item.strip() for item in raw.split(",") if item.strip()]
            self.tdx_source = TdxExMinuteSource(hosts or ["121.37.232.167"])
        else:
            self.tdx_source = None
        self._cache: dict[str, tuple[float, datetime, list[MinuteBar]]] = {}
        self._lock = asyncio.Lock()

    def _route(self, provider: str) -> tuple[str, str]:
        """返回 (market, source_kind)，不支持的市场给出可执行的中文提示。"""
        if provider.startswith(("sh", "sz")):
            return "CN", "tencent"
        market = provider[:2]
        if market == "hk":
            if self.tdx_source is None:
                raise AppError(
                    422,
                    "MINUTE_MARKET_UNSUPPORTED",
                    "港股15分钟历史需启用通达信扩展行情（TR_TDX_EX_ENABLED=true）",
                )
            return "HK", "tdx"
        if market == "us":
            if self.alpaca_source is not None:
                return "US", "alpaca"
            if self.tdx_source is not None:
                return "US", "tdx"
            raise AppError(
                422,
                "MINUTE_MARKET_UNSUPPORTED",
                "美股15分钟历史需配置 Alpaca Key 或启用通达信扩展行情",
            )
        raise AppError(
            422,
            "MINUTE_MARKET_UNSUPPORTED",
            "分钟历史仅支持沪深CN、港股HK与美股US；北京BSE暂不支持",
        )

    def _segments_resolver(self, market: str):
        """按交易所本地日期缓存会话段，避免逐根 Bar 重复换算时区。"""
        calendar = self.calendar
        if calendar is None:
            return lambda _bar: None
        cache: dict = {}

        def resolve(bar):
            try:
                day = calendar.trading_date(market, bar.timestamp)
            except (TypeError, ValueError):
                # 日历字段异常时按「无信息」处理，保留数据而不是静默丢 Bar。
                return None
            if day not in cache:
                cache[day] = calendar.session_segments(market, day)
            return cache[day]

        return resolve

    def _present(self, symbol, limit, checked_at, bars, *, market, source_kind):
        # 先按常规交易时段收敛：剔除盘前/盘后/午休空档，再按「已走完宽限期」过滤未收盘 Bar。
        session_bars, off_hours = select_session_bars(bars, self._segments_resolver(market))
        grace = getattr(self.settings, "minute_bar_grace_seconds", 900)
        cutoff = datetime.now(UTC) - timedelta(seconds=grace)
        eligible = [bar for bar in session_bars if bar.timestamp <= cutoff]
        excluded = len(bars) - len(eligible)
        visible = [bar.model_copy(deep=True) for bar in eligible[-limit:]]
        latest = visible[-1].timestamp if visible else None
        complete = len(visible) >= limit
        meta = {
            "tencent": {
                "currency": "CNY",
                "source": "tencent_minute_public",
                "timezone": "Asia/Shanghai",
                "semantics": "VENDOR_BAR_LABEL_UNVERIFIED",
                "adjustment": "vendor_unverified",
                "warnings": CN_WARNINGS,
            },
            "alpaca": {
                "currency": "USD",
                "source": "alpaca_minute_iex",
                "timezone": "America/New_York",
                "semantics": "UTC_BAR_OPEN",
                "adjustment": "raw",
                "warnings": [
                    "供应商来源：Alpaca Market Data v2"
                    f"（feed={getattr(self.settings, 'alpaca_data_feed', 'iex')}）",
                    "复权口径 raw（不复权）；免费 IEX 仅覆盖 IEX 交易所成交量，非全市场 SIP 汇总",
                    "时间戳为供应商显式 UTC Bar 起始时间，前端按北京时间展示",
                ],
            },
            "tdx": {
                "currency": "HKD" if market == "HK" else "USD",
                "source": "tdx_mac_ex",
                "timezone": "Asia/Hong_Kong" if market == "HK" else "America/New_York",
                "semantics": "SESSION_DATE_WITH_BEIJING_CLOCK_NORMALIZED",
                "adjustment": "vendor_unverified",
                "warnings": TDX_WARNINGS,
            },
        }[source_kind]
        return MinuteHistoryResponse(
            symbol=symbol,
            market=market,
            currency=meta["currency"],
            source=meta["source"],
            adjustment=meta["adjustment"],
            timezone=meta["timezone"],
            timestamp_semantics=meta["semantics"],
            bars=visible,
            requested_limit=limit,
            actual_count=len(visible),
            bar_grace_seconds=grace,
            earliest_timestamp=visible[0].timestamp if visible else None,
            latest_timestamp=latest,
            checked_at=checked_at,
            data_as_of=latest,
            history_complete=complete,
            coverage_reason=(
                "已达到请求条数，仅表示本次条数覆盖，不代表连续、无缺失或完整历史"
                if complete
                else "可呈现分钟历史少于请求条数，覆盖不足"
            ),
            warnings=[
                "15分钟历史仅供观察，非实时行情；不拼接实时报价",
                *meta["warnings"],
                f"仅呈现时间标签不晚于当前UTC减{grace}秒的Bar，不保证Bar已最终完成",
                f"本次排除{excluded}根近期或未来时间标签Bar",
                *(
                    [f"其中{off_hours}根不落在常规交易时段内，已剔除（盘前/盘后/午休空档）"]
                    if off_hours
                    else []
                ),
                "仅使用60秒进程缓存，不落库",
            ],
        )

    async def get_history(self, symbol: str, limit: int = 120) -> MinuteHistoryResponse:
        provider = provider_symbol(symbol)
        if type(limit) is not int or not 1 <= limit <= 320:
            raise ValueError("分钟历史数量必须为1至320")
        market, source_kind = self._route(provider)

        def cached():
            entry = self._cache.get(provider)
            if entry and monotonic() - entry[0] < 60:
                return self._present(
                    symbol, limit, entry[1], entry[2], market=market, source_kind=source_kind
                )
            return None

        result = cached()
        if result is not None:
            return result
        try:
            await asyncio.wait_for(self._lock.acquire(), timeout=1)
        except TimeoutError as exc:
            raise AppError(503, "MINUTE_HISTORY_BUSY", "分钟历史查询繁忙，请稍后重试") from exc
        try:
            result = cached()
            if result is not None:
                return result
            try:
                async with asyncio.timeout(20):
                    if source_kind == "alpaca":
                        ticker = symbol.partition(":")[2]
                        bars = await self.alpaca_source.fetch(ticker, limit=320)
                    elif source_kind == "tdx":
                        bars = await self.tdx_source.fetch(symbol, limit=min(320, limit + 20))
                    else:
                        bars = await self.source.fetch(provider)
            except (MinuteSourceFailure, TdxExFailure, TimeoutError) as exc:
                raise AppError(
                    503, "MINUTE_HISTORY_UNAVAILABLE", "分钟历史数据暂不可用或未覆盖"
                ) from exc
            checked_at = datetime.now(UTC)
            if len(self._cache) >= 32:
                self._cache.pop(next(iter(self._cache)))
            self._cache[provider] = (monotonic(), checked_at, bars)
            return self._present(
                symbol, limit, checked_at, bars, market=market, source_kind=source_kind
            )
        finally:
            self._lock.release()
