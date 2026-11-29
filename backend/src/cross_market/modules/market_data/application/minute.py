import asyncio
from datetime import UTC, datetime, timedelta
from time import monotonic

import httpx

from cross_market.modules.market_data.application.minute_schemas import (
    MinuteBar,
    MinuteHistoryResponse,
)
from cross_market.modules.market_data.domain.quotes import provider_symbol
from cross_market.modules.market_data.infrastructure.alpaca_minute import AlpacaMinuteSource
from cross_market.modules.market_data.infrastructure.tencent_minute import (
    MinuteSourceFailure,
    TencentMinuteSource,
)
from cross_market.shared.config import Settings
from cross_market.shared.exceptions import AppError


class MinuteHistoryService:
    def __init__(
        self,
        client: httpx.AsyncClient,
        settings: Settings,
        *,
        alpaca_client: httpx.AsyncClient | None = None,
    ):
        self.source = TencentMinuteSource(client)
        self.settings = settings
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
        self._cache: dict[str, tuple[float, datetime, list[MinuteBar]]] = {}
        self._lock = asyncio.Lock()

    def _present(self, symbol, limit, checked_at, bars, *, is_us: bool = False):
        cutoff = datetime.now(UTC) - timedelta(minutes=15)
        eligible = [bar for bar in bars if bar.timestamp <= cutoff]
        excluded = len(bars) - len(eligible)
        visible = [bar.model_copy(deep=True) for bar in eligible[-limit:]]
        latest = visible[-1].timestamp if visible else None
        complete = len(visible) >= limit
        if is_us:
            feed = getattr(self.settings, "alpaca_data_feed", "iex")
            return MinuteHistoryResponse(
                symbol=symbol,
                market="US",
                currency="USD",
                source="alpaca_minute_iex",
                adjustment="raw",
                timezone="America/New_York",
                timestamp_semantics="UTC_BAR_OPEN",
                bars=visible,
                requested_limit=limit,
                actual_count=len(visible),
                earliest_timestamp=visible[0].timestamp if visible else None,
                latest_timestamp=latest,
                checked_at=checked_at,
                data_as_of=latest,
                history_complete=complete,
                coverage_reason=(
                    "已达到请求条数，仅表示本次条数覆盖，不代表连续、无缺失或完整历史"
                    if complete
                    else "可呈现美股分钟历史少于请求条数，覆盖不足"
                ),
                warnings=[
                    "15分钟历史仅供观察，非实时行情；不拼接实时报价",
                    f"供应商来源：Alpaca Market Data v2（feed={feed}）",
                    "复权口径 raw（不复权）；免费 IEX 仅覆盖 IEX 交易所成交量，非全市场 SIP 汇总",
                    "时间戳为供应商显式 UTC Bar 起始时间，前端按北京时间展示",
                    "仅呈现时间标签不晚于当前UTC减15分钟的Bar，不保证Bar已最终完成",
                    f"本次排除{excluded}根近期或未来时间标签Bar",
                    "仅使用60秒进程缓存，不落库",
                ],
            )
        return MinuteHistoryResponse(
            symbol=symbol,
            bars=visible,
            requested_limit=limit,
            actual_count=len(visible),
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
                "供应商来源：腾讯公开分钟接口（tencent_minute_public）",
                "复权口径vendor_unverified：接口无复权参数，不能确认不复权或前后复权",
                "Asia/Shanghai时区由市场推断；供应商时间标签起止语义未经核实",
                "仅呈现时间标签不晚于当前UTC减15分钟的Bar，不保证Bar已最终完成",
                f"本次排除{excluded}根近期或未来时间标签Bar",
                "来源授权及长期存储许可尚未核实；仅使用60秒进程缓存",
                "成交量保留供应商原始字符串，股或手等单位尚未核实",
                "不补午休、夜间或缺失Bar，不保证历史连续；不按日历丢弃供应商记录",
            ],
        )

    async def get_history(self, symbol: str, limit: int = 120) -> MinuteHistoryResponse:
        provider = provider_symbol(symbol)
        if type(limit) is not int or not 1 <= limit <= 320:
            raise ValueError("分钟历史数量必须为1至320")
        is_us = provider.startswith("us")
        if is_us:
            if self.alpaca_source is None:
                raise AppError(
                    422,
                    "MINUTE_MARKET_UNSUPPORTED",
                    "美股15分钟历史需配置 TR_ALPACA_API_KEY / TR_ALPACA_API_SECRET 后启用",
                )
        elif not provider.startswith(("sh", "sz")):
            raise AppError(
                422,
                "MINUTE_MARKET_UNSUPPORTED",
                "分钟历史仅支持沪深CN及已配置Alpaca的美股US；港股及北京BSE暂不支持",
            )

        def cached():
            entry = self._cache.get(provider)
            if entry and monotonic() - entry[0] < 60:
                return self._present(symbol, limit, entry[1], entry[2], is_us=is_us)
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
                if is_us and self.alpaca_source is not None:
                    ticker = symbol.partition(":")[2]
                    bars = await self.alpaca_source.fetch(ticker, limit=320)
                else:
                    bars = await self.source.fetch(provider)
            except MinuteSourceFailure as exc:
                raise AppError(
                    503, "MINUTE_HISTORY_UNAVAILABLE", "分钟历史数据暂不可用或未覆盖"
                ) from exc
            checked_at = datetime.now(UTC)
            if len(self._cache) >= 32:
                self._cache.pop(next(iter(self._cache)))
            self._cache[provider] = (monotonic(), checked_at, bars)
            return self._present(symbol, limit, checked_at, bars, is_us=is_us)
        finally:
            self._lock.release()
