import asyncio
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo

import httpx

from cross_market.modules.market_data.application.history_schemas import HistoryResponse
from cross_market.modules.market_data.domain.quotes import CURRENCIES, TIMEZONES, provider_symbol
from cross_market.modules.market_data.infrastructure.futu_history import (
    FutuHistoryFailure,
    FutuHistorySource,
)
from cross_market.modules.market_data.infrastructure.futu_token import FutuTokenStore
from cross_market.modules.market_data.infrastructure.tencent_history import (
    HistorySourceFailure,
    TencentHistorySource,
)
from cross_market.shared.config import Settings
from cross_market.shared.exceptions import AppError

# 来源标注分开写：富途是持牌券商授权下发，腾讯是未授权公开接口。用同一句话描述两者，
# 等于把「有授权」和「没授权」混为一谈。
_SOURCE_NOTE = {
    "futu_openapi": "供应商来源：富途 OpenAPI（持牌券商下发，需本人授权）",
    "tencent_history_public": "供应商来源：腾讯公开历史接口（tencent_history_public）",
}
_AUTHORIZATION_NOTE = {
    "futu_openapi": "行情经本人 OAuth 授权取得，仅限本人使用；本批只用60秒进程缓存",
    "tencent_history_public": "来源授权及长期存储许可尚未核实；本批只用60秒进程缓存",
}
_VOLUME_NOTE = {
    "futu_openapi": "成交量为股数，已按供应商 volume_precision 还原",
    "tencent_history_public": "成交量保留供应商原始字符串，单位尚未核实",
}


def _build_futu_history(client: httpx.AsyncClient, settings: Settings) -> FutuHistorySource | None:
    """只有拿到 Token 才启用富途，否则返回 None，链路与接入前完全一致。"""
    if not getattr(settings, "futu_history_enabled", True):
        return None
    token = getattr(settings, "futu_access_token", None)
    raw = token.get_secret_value().strip() if token is not None else ""
    path_text = (getattr(settings, "futu_token_file", "") or "").strip()
    tokens = FutuTokenStore(client, access_token=raw, path=Path(path_text) if path_text else None)
    if not tokens.available:
        return None
    return FutuHistorySource(client, tokens)


class HistoryService:
    def __init__(self, client: httpx.AsyncClient, settings: Settings):
        self.source = TencentHistorySource(client)
        self.futu = _build_futu_history(client, settings)
        self.settings = settings
        self._cache: dict[tuple, tuple[float, HistoryResponse]] = {}
        self._lock = asyncio.Lock()

    async def _fetch_bars(
        self, provider: str, adjustment: str, limit: int, end: date
    ) -> tuple[list, str]:
        """富途优先、腾讯兜底。富途的任何失败（额度、权限、网络）都不外抛。

        这样做的理由：富途是「更好但更脆」的源——依赖 Token 有效期、账户额度与 IP
        判定；腾讯是「更差但更稳」的源。让富途的失败直接变成 503，等于用一个可选
        增强把原本可用的功能弄坏。
        """
        if self.futu is not None:
            try:
                async with asyncio.timeout(12):
                    bars = await self.futu.fetch(provider, adjustment, limit, end=end)
                if bars:
                    return bars, "futu_openapi"
            except (FutuHistoryFailure, TimeoutError):
                pass
        async with asyncio.timeout(12):
            bars = await self.source.fetch(provider, adjustment, limit, end=end)
        return bars, "tencent_history_public"

    async def get_history(
        self, symbol: str, limit: int = 120, adjustment: str = "raw", *, end: date | None = None
    ) -> HistoryResponse:
        provider = provider_symbol(symbol)
        if type(limit) is not int or not 1 <= limit <= 640:
            raise ValueError("历史日线数量必须为1至640")
        if adjustment not in {"raw", "qfq", "hfq"}:
            raise ValueError("历史复权方式无效")
        market = symbol.partition(":")[0]
        if market == "US" and adjustment == "hfq":
            raise AppError(422, "ADJUSTMENT_UNSUPPORTED", "当前历史数据源不支持美股后复权")
        # 本批只呈现当地日期早于今天的历史Bar，避免把仍会变化的当日Bar当成最终日线。
        local_yesterday = (
            datetime.now(UTC).astimezone(ZoneInfo(TIMEZONES[market])).date() - timedelta(days=1)
        )
        if end is not None and (
            type(end) is not date or not date(1900, 1, 1) <= end <= local_yesterday
        ):
            raise AppError(
                422, "HISTORY_END_NOT_AVAILABLE", "指定截止仅支持交易所本地日期早于今天的历史日线"
            )
        effective_end = local_yesterday if end is None else end
        key = (provider, adjustment, limit, effective_end, end)

        def cached():
            entry = self._cache.get(key)
            if entry and monotonic() - entry[0] < 60:
                return entry[1].model_copy(deep=True)
            return None

        result = cached()
        if result is not None:
            return result
        try:
            await asyncio.wait_for(self._lock.acquire(), timeout=1)
        except TimeoutError as exc:
            raise AppError(503, "HISTORY_BUSY", "历史查询繁忙，请稍后重试") from exc
        try:
            result = cached()
            if result is not None:
                return result
            try:
                bars, source_name = await self._fetch_bars(
                    provider, adjustment, limit, effective_end
                )
            except (HistorySourceFailure, TimeoutError) as exc:
                raise AppError(
                    503, "HISTORY_UNAVAILABLE", "历史日线数据暂不可用或该口径未覆盖"
                ) from exc
            latest = bars[-1].date if bars else None
            complete = len(bars) >= limit
            result = HistoryResponse(
                symbol=symbol,
                market=market,
                currency=CURRENCIES[market],
                source=source_name,
                adjustment=adjustment,
                bars=bars,
                requested_limit=limit,
                actual_count=len(bars),
                latest_date=latest,
                earliest_date=bars[0].date if bars else None,
                requested_end=end,
                effective_end=effective_end,
                checked_at=datetime.now(UTC),
                data_as_of=latest,
                warnings=[
                    "历史日线，仅供观察，非实时行情；不拼接当前报价",
                    (
                        "仅包含交易所本地日期早于今天的日线，当日Bar不纳入本批"
                        if end is None
                        else f"指定截止日期为 {end.isoformat()}（含），不含交易所当地今天的日线"
                    ),
                    _SOURCE_NOTE[source_name],
                    f"复权口径：{adjustment}（raw不复权、qfq前复权、hfq后复权）",
                    _AUTHORIZATION_NOTE[source_name],
                    _VOLUME_NOTE[source_name],
                    "达到请求根数不代表交易所完整历史、无缺日或公司行动全部正确",
                ],
                history_complete=complete,
                coverage_reason=(
                    "已达到请求条数，仅表示本次条数覆盖，不代表完整上市历史或无缺日"
                    if complete
                    else "供应商返回条数少于请求条数，历史覆盖不足"
                ),
            )
            # 有界缓存，不把历史Bar落到报价key、Pub/Sub或数据库。
            if len(self._cache) >= 32:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = (monotonic(), result.model_copy(deep=True))
            return result
        finally:
            self._lock.release()
