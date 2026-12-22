import asyncio
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic

from cross_market.modules.market_calendar.application.schemas import (
    CalendarState,
    Exchange,
    SessionSnapshot,
)
from cross_market.modules.market_calendar.application.service import (
    MARKET_EXCHANGE,
    CalendarService,
)
from cross_market.modules.market_data.application.capabilities import build_capabilities
from cross_market.modules.market_data.application.capabilities_schemas import (
    CapabilitiesResponse,
)
from cross_market.modules.market_data.application.ports import ProviderFailure
from cross_market.modules.market_data.application.schemas import (
    QuoteDTO,
    QuoteError,
    QuotesResponse,
    SourceHealthItem,
    SourcesHealthResponse,
)
from cross_market.modules.market_data.domain.quotes import (
    CURRENCIES,
    infer_exchange,
    provider_symbol,
    source_time_age,
    source_time_status,
)
from cross_market.modules.market_data.infrastructure.cache import LEASE_SECONDS, RedisQuoteCache
from cross_market.modules.market_data.infrastructure.circuit_breaker import SourceCircuitBreaker
from cross_market.modules.market_data.infrastructure.finnhub import FinnhubRestSource
from cross_market.modules.market_data.infrastructure.futu import FutuRestSource
from cross_market.modules.market_data.infrastructure.futu_token import FutuTokenStore
from cross_market.modules.market_data.infrastructure.sina import SinaSource
from cross_market.modules.market_data.infrastructure.tdx_quote import TdxQuoteSource
from cross_market.modules.market_data.infrastructure.tencent import TencentSource
from cross_market.modules.market_data.infrastructure.usmart import (
    UsmartRestSource,
    load_usmart_session,
)

# Redis故障时，同进程所有服务实例共享保守预算。
_local_budget_window = -1
_local_budget_count = 0


def take_local_budget() -> bool:
    global _local_budget_window, _local_budget_count
    window = int(monotonic() // 60)
    if window != _local_budget_window:
        _local_budget_window, _local_budget_count = window, 0
    if _local_budget_count >= 10:
        return False
    _local_budget_count += 1
    return True


def _build_futu_quote_source(client, settings) -> FutuRestSource | None:
    """按配置构建富途快照主源；未启用或拿不到 Token 时返回 None（链路保持原样）。

    与历史源同一套 Token 口径：优先读 `futu_token_file`（`scripts/futu_login.py` 产物），
    其次 `futu_access_token`；401 时用 refresh_token 续期一次。**拿不到 Token 就不建这个源**
    ——否则每个标的都会先吃一次 `PROVIDER_AUTH_FAILED` 再降级，白多一轮超时。
    """
    if not getattr(settings, "futu_quote_enabled", True):
        return None
    token = getattr(settings, "futu_access_token", None)
    raw = token.get_secret_value().strip() if token is not None else ""
    path_text = (getattr(settings, "futu_token_file", "") or "").strip()
    tokens = FutuTokenStore(client, access_token=raw, path=Path(path_text) if path_text else None)
    if not tokens.available:
        return None
    return FutuRestSource(
        client,
        tokens.current,
        refresh=tokens.refresh,
        token_getter=lambda: tokens.current,
    )


def _build_usmart_quote_source(client, settings) -> tuple[UsmartRestSource | None, str]:
    """按配置构建 uSMART 行情源；不可用时返回 (None, 原因)，原因可安全展示在健康页。"""
    if not getattr(settings, "usmart_quote_enabled", True):
        return None, "已关闭（TR_USMART_QUOTE_ENABLED=false）"
    token_text = (getattr(settings, "usmart_token_file", "") or "").strip()
    key_text = (getattr(settings, "usmart_private_key_file", "") or "").strip()
    session, reason = load_usmart_session(
        Path(token_text) if token_text else None,
        Path(key_text) if key_text else None,
    )
    if session is None:
        return None, reason
    return (
        UsmartRestSource(
            client,
            session,
            token_file=Path(token_text) if token_text else None,
            private_key_file=Path(key_text) if key_text else None,
        ),
        session.expiry_note(),
    )


def _merge_with_ws_tick(
    symbol: str, fields: dict, source_name: str, old: QuoteDTO | None
) -> tuple[dict, str]:
    """缓存里已有更新的 Finnhub WS 逐笔时，不拿更旧的 REST 快照倒退现价。

    WS 逐笔是秒级推流，REST 快照最长有 30 秒采集间隔；两者都带「最后成交时刻」，
    比较时间戳即可判断谁更新，保留更新的那条并只吸收 REST 的昨收等静态字段。
    """
    if old is None:
        return fields, source_name
    merged = dict(fields)
    if source_name == "finnhub_rest":
        if not merged.get("name") and old.name:
            merged["name"] = old.name
        if not merged.get("provider_exchange") and old.provider_exchange:
            merged["provider_exchange"] = old.provider_exchange
    new_ts = merged.get("market_timestamp")
    if (
        old.source == "finnhub_ws"
        and old.price
        and old.market_timestamp is not None
        and (new_ts is None or old.market_timestamp > new_ts)
    ):
        from cross_market.modules.market_data.domain.quotes import parse_finnhub_trade_update

        ws_ms = int(old.market_timestamp.timestamp() * 1000)
        merged = parse_finnhub_trade_update(
            symbol,
            old.price,
            ws_ms,
            existing_prev_close=merged.get("prev_close") or old.prev_close,
            existing_name=merged.get("name"),
            existing_exchange=merged.get("provider_exchange"),
        )
        source_name = "finnhub_ws"
    return merged, source_name


def _build_fallback_source(settings, client):
    """按配置装配备用源；未知取值直接拒绝，不在启动时静默退回某一源。

    备用源的**逻辑**都一样，差别只在能不能连上——这正是「配错了不报错」最容易长期
    潜伏的地方：腾讯一直成功，降级分支从不触发，等到真要降级才发现源是死的。
    """
    name = getattr(settings, "quote_fallback_source", "sina")
    if name == "sina":
        return SinaSource(client)
    if name == "tdx":
        hosts = getattr(settings, "tdx_ex_hosts", "")
        return TdxQuoteSource(
            [part.strip() for part in hosts.split(",") if part.strip()],
            us_delay_seconds=getattr(settings, "tdx_us_delay_seconds", 900),
            hk_delay_seconds=getattr(settings, "tdx_hk_delay_seconds", 900),
            cn_delay_seconds=getattr(settings, "tdx_cn_delay_seconds", 5),
        )
    raise ValueError(f"未知的备用源配置：{name}")


def _apply_declared_delay(source, symbol: str, fields: dict, received_at: datetime) -> dict:
    """把源端**已知**的固定延迟折算成来源时间，交给既有时效阈值判定。

    通达信不带源端时间戳，而它的延迟是分市场的：美股与港股各约 15 分钟，沪深约 5 秒。
    若不折算，`market_timestamp` 是 None、`source_time_age` 返回 None、
    `source_time_status` 记 UNKNOWN，报价看起来和实时价一样新——这正是「不知道」被读成
    「零延迟」的典型路径。折算后美股/港股 age≈900 秒自动超过 180 秒阈值，落 STALE，
    告警与归因就不会拿它当实时价用；沪深折算后约 5 秒，正常判为新鲜。

    只对**声明了延迟**的源生效；未声明的市场保持原样（None = 不知道，不是 0）。
    """
    declared = getattr(source, "declared_delay_seconds", None)
    if declared is None:
        return fields
    delay = declared(symbol.partition(":")[0])
    if not delay:
        return fields
    return {
        **fields,
        "market_timestamp": received_at - timedelta(seconds=delay),
        "timestamp_timezone_basis": "SOURCE_DECLARED_DELAY",
    }


# 通达信降级说明的文案表。三个市场的延迟都是 2026-12-07 开盘时段实测值（见
# tdx_quote.declared_delay_seconds）：美股与港股约 15 分钟，沪深约 5 秒。
# 必须分开写，因为「15 分钟延迟」与「5 秒」对用户意味着完全不同的用法——
# 前者只能看，后者能实时用；用同一句话覆盖两者，等于把可用的和不可用的混为一谈。
_TDX_DELAY_NOTE = {
    "US": ("美股报价为免费行情的 15 分钟延迟（实测 900 秒）", "不可用于实时告警"),
    "HK": ("港股报价为约 15 分钟延迟（实测约 907 秒，与腾讯同慢）", "只能作延迟行情监视"),
    "CN": ("沪深报价的实测链路延迟约 5 秒", "可作实时使用，但授权仍未核验"),
}


def _calendar_state(
    calendar: CalendarService | None, quote: QuoteDTO, checked_at: datetime
) -> tuple[str, str, str] | None:
    """按交易所日历判定常规时段状态；无法判定返回 None。"""
    if calendar is None:
        return None
    exchange = quote.provider_exchange or infer_exchange(quote.symbol)
    if exchange is None:
        # 美股标的推不出具体交易所（infer_exchange 只认沪深港前缀），但
        # NYSE/NASDAQ/AMEX 共享同一份 XNYS 常规日历（见 EXCHANGE_CONFIG），
        # 按市场映射足以判定常规时段与美东夏令时。
        mapped = MARKET_EXCHANGE.get(quote.market)
        exchange = mapped.value if mapped is not None else None
    if exchange is None:
        return None
    try:
        status = calendar.get_status(Exchange(exchange), checked_at)
    except (ValueError, KeyError):
        return None
    return (
        getattr(status.state, "value", status.state),
        status.reason,
        getattr(status.basis, "value", status.basis),
    )


def _apply_market_state(
    quote: QuoteDTO,
    checked_at: datetime,
    us_session: SessionSnapshot | None,
    calendar: CalendarService | None,
) -> None:
    quote.market_state = "UNKNOWN"
    quote.market_state_reason = "交易所身份或日历尚无法确认"
    quote.market_state_basis = "UNAVAILABLE"
    quote.market_status = "UNKNOWN"
    calendar_state = _calendar_state(calendar, quote, checked_at)
    if calendar_state is not None:
        state, reason, basis = calendar_state
        quote.market_state = state
        quote.market_state_reason = reason
        quote.market_state_basis = basis
        if state == CalendarState.CLOSED:
            quote.market_status = "MARKET_CLOSED"
    if us_session is not None and quote.market == "US":
        # 日历只建模常规时段：UNKNOWN 时由探针补位；日历判为常规时段之外时，
        # 探针若能明确给出盘前/盘后/夜盘，则用更细的标签细化（依据如实标成
        # VENDOR_SESSION_PROBE）。日历判定的常规/休市不被供应商时段覆盖。
        refine = quote.market_state == "UNKNOWN" or (
            quote.market_state == "OUTSIDE_REGULAR_SESSION"
            and us_session.state
            in {
                CalendarState.PRE_MARKET,
                CalendarState.AFTER_HOURS,
                CalendarState.OVERNIGHT_SESSION,
            }
        )
        if refine:
            quote.market_state = us_session.state.value
            quote.market_state_reason = us_session.reason
            quote.market_state_basis = us_session.basis.value
            if us_session.state in {CalendarState.CLOSED, CalendarState.OVERNIGHT_SESSION}:
                # 夜盘与休市对「这条报价能不能用」是同一件事：供应商的 isOpen=false，
                # 报价的源端时间仍停在上一交易日收盘。若只改状态不改可交易性，界面会
                # 出现一个「夜盘」标签配一条陈旧价，反而比 UNKNOWN 更误导。
                quote.market_status = "MARKET_CLOSED"
            if us_session.state == CalendarState.OVERNIGHT_SESSION:
                quote.warnings.append(
                    "供应商报告处于夜盘时段，但该时段不提供报价（isOpen=false），"
                    "当前价为上一交易日收盘价，不可用于实时判断"
                )


class QuoteService:
    def __init__(
        self,
        client,
        redis,
        settings,
        calendar: CalendarService | None = None,
        *,
        finnhub_client=None,
        circuit_breaker: SourceCircuitBreaker | None = None,
        us_session=None,
    ):
        # 沪深/港股主源为腾讯；备用源按配置取新浪或通达信（两者实现同一份源契约，
        # 但可达性随网络出口而变，见 settings.quote_fallback_source 的说明）。
        # 配置 Finnhub Key 后，美股优先走 Finnhub REST，失败或超预算时按标的降级。
        # 配置富途 Token 后，富途作为三市场统一的**首选**主源（持牌券商授权），
        # 失败/未覆盖的标的再走下面这条原有链路，原有链路一行不改。
        self.futu_source: FutuRestSource | None = _build_futu_quote_source(client, settings)
        self.usmart_source, self.usmart_note = _build_usmart_quote_source(client, settings)
        self.source = TencentSource(client)
        self.fallback_source = _build_fallback_source(settings, client)
        finnhub_key = getattr(settings, "finnhub_api_key", None)
        api_key = finnhub_key.get_secret_value().strip() if finnhub_key is not None else ""
        self.finnhub_source: FinnhubRestSource | None = (
            FinnhubRestSource(finnhub_client or client, api_key) if api_key else None
        )
        self.circuit_breaker = circuit_breaker or SourceCircuitBreaker()
        self.calendar = calendar
        # 美股交易所身份推不出来，日历给不出状态；由交易所时段探针补位。
        # 未配置时为 None，行为与接入前完全一致（UNKNOWN）。
        self.us_session = us_session
        self.cache = RedisQuoteCache(redis)
        self.settings = settings
        self._lock = asyncio.Lock()
        self._local: dict[str, QuoteDTO] = {}
        self._attempts: dict[str, float] = {}

    @staticmethod
    def empty(symbol: str, code: str, message: str) -> QuoteDTO:
        market = symbol.split(":")[0]
        return QuoteDTO(
            symbol=symbol,
            market=market,
            currency=CURRENCIES[market],
            provider_symbol=provider_symbol(symbol),
            error=QuoteError(code=code, message=message),
        )

    async def _read(self, symbol: str) -> QuoteDTO | None:
        payload = await self.cache.read(symbol)
        if not payload:
            return None
        quote = QuoteDTO.model_validate_json(payload)
        if quote.symbol != symbol:
            raise ValueError("缓存证券标识不匹配")
        return quote

    async def _us_session_snapshot(self) -> SessionSnapshot | None:
        """取一次美股时段快照；探针异常绝不能影响报价本身。"""
        if self.us_session is None:
            return None
        try:
            return await self.us_session.status()
        except Exception:  # noqa: BLE001 - 时段标签是附加信息，失败退回 UNKNOWN 即可
            return None

    def present(
        self,
        quote: QuoteDTO,
        checked_at: datetime,
        us_session: SessionSnapshot | None = None,
    ) -> QuoteDTO:
        quote = quote.model_copy(deep=True)
        # 降级说明按本轮标记动态生成，避免旧价降级为 STALE 后仍带着误导性的 warning。
        # 先清掉上一轮留下的同类说明：缓存里的 DTO 可能已经带过一条，直接 append 会
        # 每次呈现都多出一句，越滚越长。
        generic_unknown_source = "来源未提供授权及实时时效证明，市场显示授权尚未冻结"
        quote.warnings = [
            warning
            for warning in quote.warnings
            if "已降级到" not in warning
            and not warning.startswith("报价来源：富途 OpenAPI")
            and not warning.startswith("报价来源：uSMART SG OpenAPI")
            and not (
                quote.source in {"futu_openapi", "usmart_openapi"}
                and warning == generic_unknown_source
            )
        ]
        if quote.fallback_used:
            if quote.source == "sina_public":
                quote.warnings.append(
                    "主源未返回可用报价，已降级到新浪公开候选源；授权与实时时效仍未核验"
                )
            elif quote.source == "tdx":
                # 通达信不带源端时间戳，这一条必须说清楚，否则「降级成功」会被读成
                # 「时效已验证」。三个市场的延迟都是 2026-12-07 的实测值，必须点名
                # 具体市场与秒数——只说「时效未核验」听起来像「可能是实时的」。
                # 文案按市场分开写，因为 15 分钟和 5 秒对用户意味着完全不同的用法：
                # 前者只能看，后者能实时用。
                if quote.timestamp_timezone_basis == "SOURCE_DECLARED_DELAY":
                    note, usage = _TDX_DELAY_NOTE.get(
                        quote.market, ("延迟已按实测值折算", "授权仍未核验")
                    )
                    quote.warnings.append(
                        f"主源未返回可用报价，已降级到通达信源；该源{note}，"
                        f"已按延迟折算时效，{usage}"
                    )
                else:
                    quote.warnings.append(
                        "主源未返回可用报价，已降级到通达信源；该源不提供源端时间戳，"
                        "时效只能按接收时间判断，授权仍未核验"
                    )
            elif quote.source == "tencent_public" and quote.market == "US":
                quote.warnings.append(
                    "Finnhub 美股主源暂不可用，已降级到腾讯公开源；授权与实时时效仍未核验"
                )
            elif quote.source == "tencent_public":
                quote.warnings.append(
                    "主源未返回可用报价，已降级到腾讯公开源；授权与实时时效仍未核验"
                )
            elif quote.source == "finnhub_rest":
                quote.warnings.append(
                    "富途主源未返回可用报价，已降级到 Finnhub 美股源；仍属授权来源，"
                    "但本轮时效以该源返回为准"
                )
            elif quote.source == "usmart_openapi":
                quote.warnings.append(
                    "主源未返回可用报价，已降级到 uSMART SG 行情源；时效以该源 latestTime 为准，"
                    "沪市暂未接入"
                )
        if quote.source == "futu_openapi":
            quote.warnings.append(
                "报价来源：富途 OpenAPI（持牌券商授权下发，经本人 OAuth 取得）；"
                "时效按源端 update_time 判定"
            )
        elif quote.source == "usmart_openapi":
            quote.warnings.append(
                "报价来源：uSMART SG OpenAPI（券商登录态授权，覆盖港股/美股/深市）；"
                "时效按源端 latestTime 判定"
            )
        quote.source_age_seconds = source_time_age(
            quote.market,
            quote.market_timestamp,
            checked_at,
            timezone_basis=quote.timestamp_timezone_basis,
        )
        quote.source_time_status = source_time_status(quote.source_age_seconds)
        _apply_market_state(quote, checked_at, us_session, self.calendar)
        if quote.source_time_status != "UNKNOWN":
            if quote.source == "futu_openapi":
                quote.warnings.append(
                    "富途 update_time 是行情更新时间/最后成交时点；源端年龄不等于端到端网络延迟，"
                    "实时权限等级请以本人账号的行情权限为准"
                )
            elif quote.source == "usmart_openapi":
                quote.warnings.append(
                    "uSMART latestTime 是行情更新时间/最后成交时点；源端年龄不等于端到端网络延迟"
                )
            else:
                quote.warnings.append("供应商来源时间语义未核验，不等同于网络延迟或实时报价授权")
            if quote.timestamp_timezone_basis == "MARKET_INFERRED":
                quote.warnings.append("来源时间按市场时区推定")
        source_warning = {
            "STALE": "来源时间戳超过180秒，常规交易时段报价已降级",
            "FUTURE": "来源时间戳超前当前时间超过5秒，常规交易时段报价已降级",
        }.get(quote.source_time_status)
        if source_warning and quote.market_state == "REGULAR_SESSION":
            quote.warnings.append(source_warning)
        if quote.received_at:
            quote.cache_age_seconds = max(0, (checked_at - quote.received_at).total_seconds())
            if quote.quality_status in {"INVALID", "UNAVAILABLE"}:
                pass
            elif quote.error or quote.cache_age_seconds > 180:
                quote.quality_status = "STALE"
            elif (
                quote.timestamp_timezone_basis == "SOURCE_DECLARED_DELAY"
                and quote.source_time_status in {"STALE", "FUTURE"}
            ):
                # 源端已声明固定延迟且超出 180s 阈值（港美 15 分钟 = 900s）：按定义过期，
                # 不依赖 market_state 即可落 STALE；沪深实测 5 秒（RECENT）保持可正常使用。
                quote.quality_status = "STALE"
            elif (
                quote.market_state == "REGULAR_SESSION"
                and quote.source_time_status in {"STALE", "FUTURE"}
            ):
                quote.quality_status = "STALE"
            else:
                quote.quality_status = quote.market_status
        return quote

    async def snapshot(self, symbols: list[str]) -> QuotesResponse:
        """纯缓存快照：订阅、心跳与重连均不能触发供应商请求。"""
        checked_at = datetime.now(UTC)
        if not self.settings.market_observation_enabled:
            return QuotesResponse(
                checked_at=checked_at,
                quotes=[
                    self.empty(symbol, "OBSERVATION_DISABLED", "报价查询已关闭")
                    for symbol in symbols
                ],
            )
        async with asyncio.timeout(3):
            payloads = await self.cache.read_many(symbols)
        # 时段快照一轮只取一次：它是交易所级的，与标的数量无关。
        us_session = await self._us_session_snapshot()
        result = []
        for symbol, payload in zip(symbols, payloads, strict=True):
            try:
                quote = QuoteDTO.model_validate_json(payload) if payload else None
                if quote and quote.symbol != symbol:
                    raise ValueError("缓存证券标识不匹配")
            except ValueError:
                quote = self.empty(symbol, "INVALID_CACHE_RECORD", "共享报价无效")
                quote.quality_status = "INVALID"
            if (
                quote
                and quote.received_at
                and (checked_at - quote.received_at).total_seconds() > 3600
            ):
                quote = None
            quote = quote or self.empty(symbol, "CACHE_PENDING", "等待后台采集报价")
            result.append(self.present(quote, checked_at, us_session))
        return QuotesResponse(quotes=result, checked_at=checked_at)

    def _due(self, quote: QuoteDTO | None, refresh: bool) -> bool:
        if quote is None:
            return True
        if refresh:
            return True
        stamp = quote.attempted_at if quote.error else quote.received_at
        interval = LEASE_SECONDS if quote.error else self.settings.quote_refresh_interval_seconds
        return stamp is None or (datetime.now(UTC) - stamp).total_seconds() >= interval

    @staticmethod
    def _parse_attempt(source, symbol, records, received_at, failure):
        """尝试用指定源解析一个标的；失败返回 None，由调用方决定是否降级。"""
        if failure is not None or received_at is None:
            return None
        try:
            key = source.symbol_key(symbol)
        except ValueError:
            return None
        if key is None or key not in records or not records[key]:
            return None
        try:
            fields = source.parse(symbol, records[key])
        except ValueError:
            return None
        fields = _apply_declared_delay(source, symbol, fields, received_at)
        return source.name, fields, received_at, key

    @staticmethod
    def _has_record(source, symbol, records, failure) -> bool:
        """主源确有记录但解析失败时保留 INVALID 分类，不与无记录混为一谈。"""
        if failure is not None:
            return False
        try:
            key = source.symbol_key(symbol)
        except ValueError:
            return False
        return key is not None and key in records and bool(records[key])

    async def get_quotes(
        self,
        symbols: list[str],
        refresh: bool = False,
        *,
        publication_guard: tuple[str, str] | None = None,
    ) -> QuotesResponse:
        if not 1 <= len(symbols) <= min(50, self.settings.quote_max_symbols):
            raise ValueError("单次请求代码数量超出限制")
        for symbol in symbols:
            provider_symbol(symbol)
        if not self.settings.market_observation_enabled:
            return QuotesResponse(
                checked_at=datetime.now(UTC),
                quotes=[
                    self.empty(symbol, "OBSERVATION_DISABLED", "报价查询已关闭")
                    for symbol in symbols
                ],
            )
        quotes = {}
        candidates = []
        cache_failed = False
        for symbol in dict.fromkeys(symbols):
            quote = self._local.get(symbol)
            try:
                quote = await self._read(symbol) or quote
            except Exception:
                cache_failed = True
            if (
                quote
                and quote.received_at
                and (datetime.now(UTC) - quote.received_at).total_seconds() > 3600
            ):
                quote = None
            quotes[symbol] = quote
            if self._due(quote, refresh) and (
                monotonic() - self._attempts.get(symbol, -float("inf")) >= LEASE_SECONDS
            ):
                candidates.append(symbol)
        # 缓存读取不进入网络请求锁；忙时立即返回现有报价。
        if candidates and not self._lock.locked():
            await self._lock.acquire()
            try:
                pending = {}
                for symbol in candidates:
                    if monotonic() - self._attempts.get(symbol, -float("inf")) < LEASE_SECONDS:
                        continue
                    try:
                        owner = await self.cache.acquire(symbol)
                        # 获取租约前缓存可能已由另一进程更新，失败回退必须基于最新值。
                        quotes[symbol] = await self._read(symbol) or quotes[symbol]
                        if owner is None:
                            continue
                    except Exception:
                        cache_failed = True
                        owner = None
                        if publication_guard is not None:
                            # Worker 无法确认实例所有权时，不通过本地降级绕过发布约束。
                            continue
                    self._attempts[symbol] = monotonic()
                    pending[symbol] = owner
                if pending:
                    parsed: dict[str, tuple] = {}
                    invalid: set[str] = set()
                    # 富途首选：持牌券商授权下发，三市场统一；失败或未覆盖的标的继续走原链路。
                    futu_symbols: list[str] = []
                    futu_failure: str | None = None
                    if self.futu_source is not None:
                        futu_symbols = [
                            symbol
                            for symbol in pending
                            if self.futu_source.symbol_key(symbol) is not None
                        ]
                    if futu_symbols and self.futu_source is not None:
                        if not self.circuit_breaker.allow(self.futu_source.name):
                            futu_failure = "PROVIDER_CIRCUIT_OPEN"
                        else:
                            futu_recorded = False
                            try:
                                try:
                                    futu_allowed = await self.cache.take_budget()
                                except Exception:
                                    cache_failed = True
                                    futu_allowed = take_local_budget()
                                if futu_allowed:
                                    ft_records: dict[str, str] = {}
                                    ft_received: datetime | None = None
                                    try:
                                        ft_records, ft_received = await self.futu_source.fetch(
                                            futu_symbols
                                        )
                                        self.circuit_breaker.record_success(self.futu_source.name)
                                        futu_recorded = True
                                    except ProviderFailure as exc:
                                        futu_failure = exc.code
                                        self.circuit_breaker.record_failure(
                                            self.futu_source.name, exc.code
                                        )
                                        futu_recorded = True
                                    for symbol in futu_symbols:
                                        outcome = self._parse_attempt(
                                            self.futu_source,
                                            symbol,
                                            ft_records,
                                            ft_received,
                                            futu_failure,
                                        )
                                        if outcome is not None:
                                            parsed[symbol] = outcome
                                        elif self._has_record(
                                            self.futu_source, symbol, ft_records, futu_failure
                                        ):
                                            invalid.add(symbol)
                                else:
                                    futu_failure = "UPSTREAM_BUDGET_EXCEEDED"
                            finally:
                                if not futu_recorded:
                                    self.circuit_breaker.release_half_open(self.futu_source.name)
                    # uSMART 第二顺位：富途未覆盖/失败时补位（港股、美股、深市），
                    # 仍失败再走 Finnhub/腾讯链路。令牌过期或未配置时不构造该源。
                    usmart_symbols: list[str] = []
                    usmart_failure: str | None = None
                    if self.usmart_source is not None:
                        usmart_symbols = [
                            symbol
                            for symbol in pending
                            if symbol not in parsed
                            and self.usmart_source.symbol_key(symbol) is not None
                        ]
                    if usmart_symbols and self.usmart_source is not None:
                        if not self.circuit_breaker.allow(self.usmart_source.name):
                            usmart_failure = "PROVIDER_CIRCUIT_OPEN"
                        else:
                            usmart_recorded = False
                            try:
                                try:
                                    usmart_allowed = await self.cache.take_budget()
                                except Exception:
                                    cache_failed = True
                                    usmart_allowed = take_local_budget()
                                if usmart_allowed:
                                    us_records: dict[str, str] = {}
                                    us_received: datetime | None = None
                                    try:
                                        us_records, us_received = await self.usmart_source.fetch(
                                            usmart_symbols
                                        )
                                        self.circuit_breaker.record_success(self.usmart_source.name)
                                        usmart_recorded = True
                                    except ProviderFailure as exc:
                                        usmart_failure = exc.code
                                        self.circuit_breaker.record_failure(
                                            self.usmart_source.name, exc.code
                                        )
                                        usmart_recorded = True
                                    for symbol in usmart_symbols:
                                        outcome = self._parse_attempt(
                                            self.usmart_source,
                                            symbol,
                                            us_records,
                                            us_received,
                                            usmart_failure,
                                        )
                                        if outcome is not None:
                                            parsed[symbol] = outcome
                                        elif self._has_record(
                                            self.usmart_source, symbol, us_records, usmart_failure
                                        ):
                                            invalid.add(symbol)
                                else:
                                    usmart_failure = "UPSTREAM_BUDGET_EXCEEDED"
                            finally:
                                if not usmart_recorded:
                                    self.circuit_breaker.release_half_open(self.usmart_source.name)
                    finnhub_us_symbols: list[str] = []
                    finnhub_failure: str | None = None
                    if self.finnhub_source is not None:
                        finnhub_us_symbols = [
                            symbol
                            for symbol in pending
                            if symbol not in parsed
                            and self.finnhub_source.symbol_key(symbol) is not None
                        ]
                    if finnhub_us_symbols and self.finnhub_source is not None:
                        if not self.circuit_breaker.allow(self.finnhub_source.name):
                            finnhub_failure = "PROVIDER_CIRCUIT_OPEN"
                        else:
                            fh_recorded = False
                            try:
                                finnhub_budget = getattr(
                                    self.settings, "finnhub_budget_per_minute", 50
                                )
                                try:
                                    fh_allowed = await self.cache.take_finnhub_budget(
                                        cost=len(finnhub_us_symbols), limit=finnhub_budget
                                    )
                                except Exception:
                                    cache_failed = True
                                    fh_allowed = take_local_budget()
                                if fh_allowed:
                                    fh_records: dict[str, str] = {}
                                    fh_received: datetime | None = None
                                    try:
                                        fh_records, fh_received = await self.finnhub_source.fetch(
                                            finnhub_us_symbols
                                        )
                                        self.circuit_breaker.record_success(
                                            self.finnhub_source.name
                                        )
                                        fh_recorded = True
                                    except ProviderFailure as exc:
                                        finnhub_failure = exc.code
                                        self.circuit_breaker.record_failure(
                                            self.finnhub_source.name, exc.code
                                        )
                                        fh_recorded = True
                                    for symbol in finnhub_us_symbols:
                                        outcome = self._parse_attempt(
                                            self.finnhub_source,
                                            symbol,
                                            fh_records,
                                            fh_received,
                                            finnhub_failure,
                                        )
                                        if outcome is not None:
                                            parsed[symbol] = outcome
                                        elif self._has_record(
                                            self.finnhub_source, symbol, fh_records, finnhub_failure
                                        ):
                                            invalid.add(symbol)
                                else:
                                    finnhub_failure = "UPSTREAM_BUDGET_EXCEEDED"
                            finally:
                                if not fh_recorded:
                                    self.circuit_breaker.release_half_open(self.finnhub_source.name)

                    finnhub_failed_us = {s for s in finnhub_us_symbols if s not in parsed}
                    remaining_for_tencent = [symbol for symbol in pending if symbol not in parsed]

                    allowed = True
                    failure: str | None = finnhub_failure
                    primary_records: dict[str, str] = {}
                    primary_received: datetime | None = None
                    if remaining_for_tencent:
                        if not self.circuit_breaker.allow(self.source.name):
                            failure = "PROVIDER_CIRCUIT_OPEN"
                        else:
                            primary_recorded = False
                            try:
                                try:
                                    allowed = await self.cache.take_budget()
                                except Exception:
                                    cache_failed = True
                                    allowed = take_local_budget()
                                # 主源与必要时的备用源各申请一次预算，两次请求都计入共享上限。
                                failure = None if allowed else "UPSTREAM_BUDGET_EXCEEDED"
                                if allowed:
                                    try:
                                        primary_records, primary_received = await self.source.fetch(
                                            remaining_for_tencent
                                        )
                                        self.circuit_breaker.record_success(self.source.name)
                                        primary_recorded = True
                                    except ProviderFailure as exc:
                                        failure = exc.code
                                        self.circuit_breaker.record_failure(
                                            self.source.name, exc.code
                                        )
                                        primary_recorded = True
                            finally:
                                if not primary_recorded:
                                    self.circuit_breaker.release_half_open(self.source.name)

                    unresolved: list[str] = []
                    for symbol in remaining_for_tencent:
                        outcome = self._parse_attempt(
                            self.source, symbol, primary_records, primary_received, failure
                        )
                        if outcome is not None:
                            parsed[symbol] = outcome
                            invalid.discard(symbol)
                        else:
                            unresolved.append(symbol)
                            if self._has_record(
                                self.source, symbol, primary_records, failure
                            ):
                                invalid.add(symbol)
                    # 仅主源请求失败、缺记录或记录无效时降级；不按源龄/质量择优选源，
                    # 避免把「主备切换状态机」的语义提前混入观察版。
                    # 先确定确实有可降级标的，再申请预算；无标的时不发请求也不扣费。
                    # 备用源请求单独占用预算，防止一轮采集发出两次请求却只扣一次。
                    supported = [
                        symbol
                        for symbol in unresolved
                        if self.fallback_source.symbol_key(symbol) is not None
                    ]
                    fallback_allowed = False
                    fallback_probe_acquired = False
                    fallback_recorded = False
                    if (
                        supported
                        and self.settings.quote_fallback_enabled
                        and allowed
                        and self.circuit_breaker.allow(self.fallback_source.name)
                    ):
                        fallback_probe_acquired = True
                        try:
                            fallback_allowed = await self.cache.take_budget()
                        except Exception:
                            cache_failed = True
                            fallback_allowed = take_local_budget()
                    fallback_records: dict[str, str] = {}
                    fallback_received: datetime | None = None
                    fallback_failure = None
                    try:
                        if fallback_allowed:
                            try:
                                fallback_records, fallback_received = (
                                    await self.fallback_source.fetch(supported)
                                )
                                self.circuit_breaker.record_success(self.fallback_source.name)
                                fallback_recorded = True
                            except ProviderFailure as exc:
                                fallback_failure = exc.code
                                self.circuit_breaker.record_failure(
                                    self.fallback_source.name, exc.code
                                )
                                fallback_recorded = True
                            rescued = 0
                            for symbol in unresolved:
                                outcome = self._parse_attempt(
                                    self.fallback_source,
                                    symbol,
                                    fallback_records,
                                    fallback_received,
                                    fallback_failure,
                                )
                                if outcome is not None:
                                    parsed[symbol] = outcome
                                    invalid.discard(symbol)
                                    rescued += 1
                            if rescued:
                                logging.getLogger(__name__).warning(
                                    "",
                                    extra={"event": "quote_source_fallback", "rescued": rescued},
                                )
                    finally:
                        if fallback_probe_acquired and not fallback_recorded:
                            self.circuit_breaker.release_half_open(self.fallback_source.name)
                    attempted_at = datetime.now(UTC)
                    for symbol, owner in pending.items():
                        old = quotes[symbol]
                        outcome = parsed.get(symbol)
                        symbol_failure = (
                            failure
                            if symbol in remaining_for_tencent
                            else finnhub_failure
                        )
                        quote = self.empty(
                            symbol, symbol_failure or "SYMBOL_UNAVAILABLE", "供应商未返回可用报价"
                        )
                        quote.attempted_at = attempted_at
                        if outcome is not None:
                            source_name, fields, received_at, provider_key = outcome
                            merged_fields, source_name = _merge_with_ws_tick(
                                symbol, fields, source_name, old
                            )
                            if (
                                source_name == "usmart_openapi"
                                and not merged_fields.get("name")
                                and old
                                and old.name
                            ):
                                # uSMART 快照不返回名称；降级时沿用缓存里已有名称。
                                merged_fields = {**merged_fields, "name": old.name}
                            if symbol in futu_symbols:
                                # 富途是主源：其它来源都算降级；但保留更快的 WS 逐笔不算。
                                used_fallback = source_name not in {"futu_openapi", "finnhub_ws"}
                            elif symbol in usmart_symbols:
                                # 未配置富途时 uSMART 是首选券商源；降级到公开源才算 fallback。
                                used_fallback = source_name not in {"usmart_openapi", "finnhub_ws"}
                            elif symbol in finnhub_failed_us:
                                used_fallback = True
                            elif source_name == "finnhub_rest":
                                used_fallback = False
                            else:
                                used_fallback = source_name != self.source.name
                            quote = quote.model_copy(
                                update={
                                    **merged_fields,
                                    "source": source_name,
                                    "provider_symbol": provider_key,
                                    "fallback_used": used_fallback,
                                    "received_at": received_at,
                                    "quality_status": "UNKNOWN",
                                    "error": None,
                                }
                            )
                        elif symbol in invalid:
                            quote.quality_status = "INVALID"
                            quote.error = QuoteError(
                                code="INVALID_PROVIDER_RECORD", message="供应商报价无效"
                            )
                        if quote.error and old and old.price:
                            # 本轮两源均未取到报价：保留旧价但清除本轮不成立的降级标记。
                            quote = old.model_copy(
                                deep=True,
                                update={
                                    "quality_status": "STALE",
                                    "error": quote.error,
                                    "attempted_at": attempted_at,
                                    "fallback_used": False,
                                    "warnings": [
                                        warning
                                        for warning in old.warnings
                                        # 用共同前缀而不是逐条枚举：新增备用源时不会漏删，
                                        # 否则旧价的降级说明会一直挂着误导人。
                                        if "已降级到" not in warning
                                    ],
                                },
                            )
                        published = owner is None
                        if owner is not None:
                            try:
                                published = await self.cache.write(
                                    symbol,
                                    quote.model_dump_json(),
                                    owner=owner,
                                    ttl=3600 if quote.price else LEASE_SECONDS,
                                    publication_guard=publication_guard,
                                )
                            except Exception:
                                cache_failed = True
                        if published:
                            quotes[symbol] = quote
                            self._local[symbol] = quote
                        else:
                            # 失去owner或无法确认写入时，不把旧请求结果放进本地缓存。
                            try:
                                quotes[symbol] = await self._read(symbol) or old
                                if quotes[symbol] is not None:
                                    self._local[symbol] = quotes[symbol]
                            except Exception:
                                cache_failed = True
            finally:
                self._lock.release()
        checked_at = datetime.now(UTC)
        us_session = await self._us_session_snapshot()
        result = []
        for symbol in symbols:
            quote = quotes[symbol]
            if quote is None:
                quote = self.empty(symbol, "REFRESH_THROTTLED", "刷新正在进行，请稍后重试")
            quote = self.present(quote, checked_at, us_session)
            if cache_failed:
                quote.warnings.append("缓存不可用，本次查询使用进程内降级缓存")
            result.append(quote)
        return QuotesResponse(quotes=result, checked_at=checked_at)

    async def publish_finnhub_trade(
        self,
        symbol: str,
        price_value,
        trade_ms,
        *,
        received_at: datetime | None = None,
        publication_guard: tuple[str, str] | None = None,
    ) -> QuoteDTO | None:
        """将 Finnhub WebSocket 单笔实时成交写入共享缓存并广播给 SSE 客户端。

        若共享缓存已有同标的快照，继承其昨收/名称/交易所并即时重算涨跌与涨跌幅。
        """
        from cross_market.modules.market_data.domain.quotes import (
            finnhub_symbol_key,
            parse_finnhub_trade_update,
        )

        ticker = finnhub_symbol_key(symbol)
        if ticker is None:
            return None
        old: QuoteDTO | None = None
        try:
            old = await self._read(symbol)
        except Exception:
            old = self._local.get(symbol)
        fields = parse_finnhub_trade_update(
            symbol,
            price_value,
            trade_ms,
            existing_prev_close=old.prev_close if old else None,
            existing_name=old.name if old else None,
            existing_exchange=old.provider_exchange if old else None,
        )
        now = received_at or datetime.now(UTC)
        base = old.model_copy(deep=True) if old is not None else self.empty(symbol, "", "")
        # WS 逐笔在盘前/盘后同样会推送，时段标签必须跟着更新：否则一笔盘前成交
        # 会顶着上一轮的「常规交易」标签进缓存，被当成盘中价。
        us_session = await self._us_session_snapshot()
        state_probe = base.model_copy()
        _apply_market_state(state_probe, now, us_session, self.calendar)
        state_fields = {
            "market_state": state_probe.market_state,
            "market_state_reason": state_probe.market_state_reason,
            "market_state_basis": state_probe.market_state_basis,
            "market_status": state_probe.market_status,
        }
        quote = base.model_copy(
            update={
                **fields,
                **state_fields,
                "source": "finnhub_ws",
                "provider_symbol": ticker,
                "fallback_used": False,
                "received_at": now,
                "attempted_at": now,
                "quality_status": "UNKNOWN",
                "error": None,
                "warnings": [
                    w
                    for w in base.warnings
                    if "已降级到新浪公开候选源" not in w and "已降级到腾讯公开源" not in w
                ],
            }
        )
        published = await self.cache.publish_stream_quote(
            symbol,
            quote.model_dump_json(),
            ttl=3600,
            publication_guard=publication_guard,
        )
        if not published:
            return None
        self._local[symbol] = quote
        return quote

    def sources_health(self) -> SourcesHealthResponse:
        """汇总所有行情源配置、代理与熔断健康状态（绝不返回任何密钥或代理明文）。"""
        cb = self.circuit_breaker.snapshot()

        def cb_fields(name: str) -> dict:
            state = cb.get(name)
            if not state:
                return {
                    "circuit_status": "closed",
                    "consecutive_failures": 0,
                    "cooldown_remaining_seconds": 0.0,
                    "last_error_code": None,
                }
            return {
                "circuit_status": state["status"],
                "consecutive_failures": state["consecutive_failures"],
                "cooldown_remaining_seconds": state["cooldown_remaining_seconds"],
                "last_error_code": state["last_error_code"],
            }

        s = self.settings
        # 富途是否真的可用以「已构造出源」为准，而不是看配置项写没写——配置了但
        # Token 文件读不到时，链路其实没启用，健康页不能把它显示成可用。
        futu_on = bool(self.futu_source is not None and getattr(s, "futu_quote_enabled", True))
        usmart_on = bool(
            self.usmart_source is not None and getattr(s, "usmart_quote_enabled", True)
        )
        fallback_source = getattr(s, "quote_fallback_source", "sina")
        sina_on = bool(
            s.market_observation_enabled and s.quote_fallback_enabled and fallback_source == "sina"
        )
        tdx_quote_on = bool(
            s.market_observation_enabled and s.quote_fallback_enabled and fallback_source == "tdx"
        )
        finnhub_enabled = getattr(s, "finnhub_enabled", False)
        finnhub_ws = bool(finnhub_enabled and getattr(s, "finnhub_ws_enabled", True))
        alpaca_enabled = getattr(s, "alpaca_enabled", False)
        exchange_enabled = getattr(s, "exchange_quote_enabled", False)
        exchange_ws = bool(exchange_enabled and getattr(s, "exchange_quote_ws_enabled", False))
        finnhub_proxy = bool(
            getattr(s, "finnhub_proxy_url", None) and s.finnhub_proxy_url.get_secret_value()
        )
        alpaca_proxy = bool(
            getattr(s, "alpaca_proxy_url", None) and s.alpaca_proxy_url.get_secret_value()
        )
        cx_proxy = bool(
            getattr(s, "exchange_quote_proxy_url", None)
            and s.exchange_quote_proxy_url.get_secret_value()
        )

        usmart_note = (
            self.usmart_source.session_note()
            if self.usmart_source is not None and hasattr(self.usmart_source, "session_note")
            else self.usmart_note
        )
        items = [
            SourceHealthItem(
                name="futu_openapi",
                label="富途 OpenAPI",
                markets=["CN", "HK", "US"],
                transport="REST",
                enabled=bool(futu_on and s.market_observation_enabled),
                proxy_configured=False,
                note=(
                    "三市场快照首选主源（持牌券商授权，OAuth 令牌）"
                    if futu_on
                    else (
                        "未配置 TR_FUTU_TOKEN_FILE / TR_FUTU_ACCESS_TOKEN"
                        if getattr(s, "futu_quote_enabled", True)
                        else "已关闭（TR_FUTU_QUOTE_ENABLED=false）"
                    )
                ),
                **(cb_fields("futu_openapi") if futu_on else {"circuit_status": "n/a"}),
            ),
            SourceHealthItem(
                name="usmart_openapi",
                label="uSMART SG OpenAPI",
                markets=["HK", "US", "CN(深)"],
                transport="REST",
                enabled=bool(usmart_on and s.market_observation_enabled),
                proxy_configured=False,
                note=(
                    "港股/美股/深市快照第二顺位源（券商登录态，沪市暂未接入）"
                    + (f"；{usmart_note}" if usmart_note else "")
                    if usmart_on
                    else usmart_note or "未配置 uSMART 凭据"
                ),
                **(cb_fields("usmart_openapi") if usmart_on else {"circuit_status": "n/a"}),
            ),
            SourceHealthItem(
                name="tencent_public",
                label="腾讯公开行情",
                markets=["CN", "HK", "US(备)"],
                transport="REST",
                enabled=s.market_observation_enabled,
                proxy_configured=False,
                note="A/港股主源与日线/沪深15m源；直连不经代理",
                **cb_fields("tencent_public"),
            ),
            SourceHealthItem(
                name="sina_public",
                label="新浪公开行情",
                markets=["CN", "HK", "US"],
                transport="REST",
                enabled=sina_on,
                proxy_configured=False,
                note=(
                    "主源技术失败时按标的自动降级补位；直连"
                    if sina_on
                    else (
                        "当前备用源已切换为通达信（TR_QUOTE_FALLBACK_SOURCE=tdx）"
                        if fallback_source == "tdx"
                        else "备用源已关闭（TR_QUOTE_FALLBACK_ENABLED=false）"
                    )
                ),
                **(cb_fields("sina_public") if sina_on else {"circuit_status": "n/a"}),
            ),
            SourceHealthItem(
                name="tdx",
                label="通达信备用行情",
                markets=["CN", "HK(15m)", "US(15m)"],
                transport="REST",
                enabled=tdx_quote_on,
                proxy_configured=False,
                note=(
                    "主源技术失败时按标的自动降级补位（沪深约5秒、港美约15分钟延迟）"
                    if tdx_quote_on
                    else (
                        "当前备用源为新浪（TR_QUOTE_FALLBACK_SOURCE=sina）"
                        if fallback_source != "tdx"
                        else "备用源已关闭（TR_QUOTE_FALLBACK_ENABLED=false）"
                    )
                ),
                **(cb_fields("tdx") if tdx_quote_on else {"circuit_status": "n/a"}),
            ),
            SourceHealthItem(
                name="finnhub",
                label="Finnhub 美股实时",
                markets=["US"],
                transport="REST+WS" if finnhub_ws else "REST",
                enabled=finnhub_enabled,
                proxy_configured=finnhub_proxy,
                note=(
                    "美股主源（REST + Worker WS 实时推流）"
                    if finnhub_ws
                    else ("美股主源（仅 REST）" if finnhub_enabled else "未配置 TR_FINNHUB_API_KEY")
                ),
                **(cb_fields("finnhub_rest") if finnhub_enabled else {"circuit_status": "n/a"}),
            ),
            SourceHealthItem(
                name="alpaca_minute_iex",
                label="Alpaca 美股 15m K 线",
                markets=["US(15m)"],
                transport="REST",
                enabled=alpaca_enabled,
                proxy_configured=alpaca_proxy,
                circuit_status="n/a",
                note=(
                    f"已启用（feed={getattr(s, 'alpaca_data_feed', 'iex')}）"
                    if alpaca_enabled
                    else "未配置 TR_ALPACA_API_KEY / SECRET"
                ),
            ),
            SourceHealthItem(
                name="bitget_cx",
                label="Bitget 币股永续",
                markets=["CX(PERP)"],
                transport="REST+WS" if exchange_ws else "REST",
                enabled=exchange_enabled,
                proxy_configured=cx_proxy,
                circuit_status="n/a",
                note=(
                    "独立观察域（Bitget v2 WS 实时流 + REST 兜底）"
                    if exchange_ws
                    else "独立观察域（仅 REST 轮询）"
                ),
            ),
        ]
        return SourcesHealthResponse(checked_at=datetime.now(UTC), sources=items)

    def capabilities(self) -> CapabilitiesResponse:
        """数据集 × 市场的数据能力视图；只读配置与熔断快照，不触发外部请求。"""
        return build_capabilities(self.settings, self.circuit_breaker.snapshot())
