"""Bitget / 币安合约账户只读持仓观察服务。

- 凭据每轮从系统设置页读取并解密（两所分别加密保存），保存后无需重启 Worker/API；
- Redis 缓存最后一次成功快照（按场所隔离缓存键与刷新租约），GET 命中新鲜缓存直接返回；
  POST/Worker 强制刷新；
- 失败语义：有旧快照则保留原数值并降 STALE 附错误码；无旧快照返回空列表，
  绝不补零、不伪造持仓、不缓存失败结果。
"""

from datetime import UTC, datetime
from uuid import uuid4

from cross_market.modules.exchange_account.application.schemas import (
    DISCLOSURES,
    SPOT_WARNING,
    STALE_WARNING,
    WARNING,
    ExchangeAccountError,
    ExchangeAccountSummaryDTO,
    ExchangePositionDTO,
    ExchangePositionsResponse,
    ExchangeSpotBalanceDTO,
)
from cross_market.modules.exchange_account.infrastructure.binance_private import (
    BinancePrivateSource,
)
from cross_market.modules.exchange_account.infrastructure.bitget_private import (
    BitgetPrivateSource,
    ExchangeAccountFailure,
)
from cross_market.modules.system.application.exchange_account_settings import (
    load_binance_credentials,
    load_bitget_credentials,
)

CACHE_TTL_SECONDS = 3600
LOCK_TTL_SECONDS = 45
DISABLED_MESSAGE = "合约持仓观察域已停用，未请求私有接口"
VENUES = {
    "BITGET": {
        "label": "Bitget",
        "source": "bitget_usdt_futures_private",
        "load": load_bitget_credentials,
        "updated": "BITGET_ACCOUNT_UPDATED",
        "auth": "Bitget 鉴权失败，请检查 API Key、Secret、Passphrase 及只读权限",
        "rejected": "平台拒绝了只读查询，请检查 API Key 权限或账户模式",
        "timeout": "Bitget 私有接口请求超时",
        "unavailable": "Bitget 私有接口不可达",
        "http": "Bitget 私有接口返回非成功状态",
        "rate_limit": "Bitget 私有接口触发限流",
        "too_large": "Bitget 私有接口响应体过大",
        "invalid": "Bitget 私有接口原始记录无效",
    },
    "BINANCE": {
        "label": "币安",
        "source": "binance_usdm_private",
        "load": load_binance_credentials,
        "updated": "BINANCE_ACCOUNT_UPDATED",
        "auth": "币安鉴权失败，请检查 API Key、Secret 及只读权限",
        "rejected": "平台拒绝了只读查询，请检查 API Key 权限",
        "timeout": "币安私有接口请求超时",
        "unavailable": "币安私有接口不可达（请检查网络出口或代理配置）",
        "http": "币安私有接口返回非成功状态",
        "rate_limit": "币安私有接口触发限流",
        "too_large": "币安私有接口响应体过大",
        "invalid": "币安私有接口原始记录无效",
    },
}
COMMON_MESSAGES = {
    "OBSERVATION_DISABLED": DISABLED_MESSAGE,
    "SETTINGS_UNAVAILABLE": "读取系统设置失败，未发起私有接口请求",
    "UNSUPPORTED_ACCOUNT_MODE": "账户模式暂不支持，未能切换到统一交易账户只读端点",
    "LOCATION_RESTRICTED": "该端点在当前出口被平台条款地域限制拒绝，未绕过、未补数",
    "REFRESH_IN_PROGRESS": "另一刷新正在进行，返回已有持仓快照",
    "CLOCK_SKEW": "与交易所服务器时钟偏差过大，已重试仍未通过签名校验",
    "CLOCK_UNRELIABLE": "与交易所服务器时钟偏差过大，未发起签名请求",
}


def _error_message(venue: str, code: str) -> str:
    spec = VENUES[venue]
    if code == "NOT_CONFIGURED":
        return f"尚未在系统设置页配置 {spec['label']} 只读 API 凭据"
    if code in COMMON_MESSAGES:
        return COMMON_MESSAGES[code]
    key = {
        "AUTH_FAILED": "auth",
        "PROVIDER_REJECTED": "rejected",
        "PROVIDER_TIMEOUT": "timeout",
        "PROVIDER_UNAVAILABLE": "unavailable",
        "PROVIDER_HTTP_ERROR": "http",
        "PROVIDER_RATE_LIMIT": "rate_limit",
        "PROVIDER_BODY_TOO_LARGE": "too_large",
        "INVALID_PROVIDER_RECORD": "invalid",
    }.get(code)
    return spec[key] if key else f"{spec['label']} 私有接口请求失败"


class ExchangeAccountService:
    """只读持仓快照；每次调用独立处理，任何失败都不影响已有缓存的安全性。"""

    def __init__(self, client, redis, settings, session_factory, key_file: str, *, venue="BITGET"):
        if venue not in VENUES:
            raise ValueError(f"unsupported exchange account venue: {venue}")
        self.venue = venue
        self.spec = VENUES[venue]
        self.cache_key = f"exchange_account:{venue.lower()}:v1"
        self.lock_key = f"lock:exchange_account:{venue.lower()}"
        self.client = client
        self.redis = redis
        self.enabled = getattr(settings, "exchange_account_enabled", True)
        self.stale_seconds = getattr(settings, "exchange_account_stale_seconds", 180)
        self.session_factory = session_factory
        self.key_file = key_file

    async def _load_credentials(self) -> dict[str, str] | None:
        async with self.session_factory() as session:
            return await self.spec["load"](session, self.key_file)

    async def _read_cache(self) -> ExchangePositionsResponse | None:
        try:
            raw = await self.redis.get(self.cache_key)
            if not raw:
                return None
            cached = ExchangePositionsResponse.model_validate_json(raw)
        except Exception:  # noqa: BLE001 - 缓存损坏按未命中处理，仍可直连上游
            return None
        return cached if cached.venue == self.venue else None

    async def _write_cache(self, response: ExchangePositionsResponse) -> None:
        await self.redis.set(self.cache_key, response.model_dump_json(), ex=CACHE_TTL_SECONDS)

    async def invalidate_cache(self) -> None:
        """凭据更新或删除后立刻清理旧账户持仓快照，防止跨账户串号展示。"""
        try:
            await self.redis.delete(self.cache_key)
        except Exception:  # noqa: BLE001 - Redis 不可用不阻断设置保存
            pass

    async def _acquire_lease(self) -> str | None:
        owner = uuid4().hex
        try:
            acquired = await self.redis.set(self.lock_key, owner, nx=True, ex=LOCK_TTL_SECONDS)
        except Exception:  # noqa: BLE001 - 缓存不可用时允许直连，避免整体不可用
            return owner
        return owner if acquired else None

    async def _release_lease(self, owner: str) -> None:
        try:
            if await self.redis.get(self.lock_key) == owner:
                await self.redis.delete(self.lock_key)
        except Exception:  # noqa: BLE001 - 释放失败由 TTL 兜底
            pass

    def _from_cache(
        self, old: ExchangePositionsResponse, now: datetime
    ) -> ExchangePositionsResponse:
        age = (
            max(0.0, (now - old.received_at).total_seconds())
            if old.received_at is not None
            else None
        )
        status = old.quality_status
        warnings = list(old.warnings)
        if age is not None and age > self.stale_seconds:
            status = "STALE"
            if STALE_WARNING not in warnings:
                warnings.append(STALE_WARNING)
        return old.model_copy(
            deep=True,
            update={
                "cache_age_seconds": age,
                "quality_status": status,
                "warnings": warnings,
                "checked_at": now,
            },
        )

    def _fallback(
        self,
        *,
        configured: bool,
        old: ExchangePositionsResponse | None,
        now: datetime,
        code: str,
        message: str,
    ) -> ExchangePositionsResponse:
        error = ExchangeAccountError(code=code, message=message)
        if old is None or old.received_at is None:
            status = "INVALID" if code == "INVALID_PROVIDER_RECORD" else "UNAVAILABLE"
            return ExchangePositionsResponse(
                venue=self.venue,
                # 兜底响应同样按场所标注产品与默认持仓模式，避免币安响应沿用 Bitget 默认值。
                product_type="USDM-PERPETUAL" if self.venue == "BINANCE" else "USDT-FUTURES",
                account_mode="ONE_WAY" if self.venue == "BINANCE" else "CLASSIC",
                source=self.spec["source"],
                disclosure=DISCLOSURES[self.venue],
                configured=configured,
                attempted_at=now,
                quality_status=status,
                error=error,
                warnings=[WARNING, message, "不构成投资建议"],
                checked_at=now,
            )
        age = max(0.0, (now - old.received_at).total_seconds())
        warnings = [w for w in old.warnings if w != STALE_WARNING]
        warnings.extend([STALE_WARNING, message])
        return old.model_copy(
            deep=True,
            update={
                "configured": configured,
                "attempted_at": now,
                "cache_age_seconds": age,
                "quality_status": "STALE",
                "error": error,
                "warnings": warnings,
                "checked_at": now,
            },
        )

    def _is_fresh(self, old: ExchangePositionsResponse, now: datetime) -> bool:
        if (
            old.received_at is None
            or old.error is not None
            or old.quality_status in {"STALE", "UNAVAILABLE", "INVALID"}
        ):
            return False
        age = (now - old.received_at).total_seconds()
        return 0 <= age <= self.stale_seconds

    def _empty_error(self, now: datetime, code: str, message: str) -> ExchangePositionsResponse:
        return self._fallback(configured=False, old=None, now=now, code=code, message=message)

    def _upstream_failure(
        self, old: ExchangePositionsResponse | None, now: datetime, code: str
    ) -> ExchangePositionsResponse:
        return self._fallback(
            configured=True,
            old=old,
            now=now,
            code=code,
            message=_error_message(self.venue, code),
        )

    async def _fetch_bitget(self, credentials: dict[str, str], now: datetime):
        source = BitgetPrivateSource(
            self.client,
            api_key=credentials["api_key"],
            api_secret=credentials["api_secret"],
            passphrase=credentials["passphrase"],
        )
        positions, account, received_at, account_mode = await source.fetch_snapshot()
        return ExchangePositionsResponse(
            venue=self.venue,
            source=self.spec["source"],
            disclosure=DISCLOSURES[self.venue],
            configured=True,
            account_mode=account_mode,
            account=ExchangeAccountSummaryDTO(**account) if account is not None else None,
            positions=[ExchangePositionDTO(**item) for item in positions],
            received_at=received_at,
            attempted_at=now,
            cache_age_seconds=0.0,
            quality_status="UNKNOWN",
            checked_at=now,
        )

    async def _fetch_binance(self, credentials: dict[str, str], now: datetime):
        source = BinancePrivateSource(
            self.client, api_key=credentials["api_key"], api_secret=credentials["api_secret"]
        )
        positions, account, spot, received_at, account_mode, spot_error = (
            await source.fetch_snapshot()
        )
        warnings = [WARNING, "只读展示，不含交易能力", "不构成投资建议"]
        if spot_error is not None:
            # 现货余额失败不丢弃已成功的合约快照，但明确标注缺失原因。
            warnings.append(f"{SPOT_WARNING}（{_error_message(self.venue, spot_error.code)}）")
        return ExchangePositionsResponse(
            venue=self.venue,
            product_type="USDM-PERPETUAL",
            source=self.spec["source"],
            disclosure=DISCLOSURES[self.venue],
            configured=True,
            account_mode=account_mode,
            account=ExchangeAccountSummaryDTO(**account),
            positions=[ExchangePositionDTO(**item) for item in positions],
            spot_balances=[ExchangeSpotBalanceDTO(**item) for item in spot],
            received_at=received_at,
            attempted_at=now,
            cache_age_seconds=0.0,
            quality_status="UNKNOWN",
            checked_at=now,
            warnings=warnings,
        )

    async def get_positions(self, refresh: bool = False) -> ExchangePositionsResponse:
        now = datetime.now(UTC)
        if not self.enabled:
            return self._empty_error(now, "OBSERVATION_DISABLED", DISABLED_MESSAGE)
        try:
            credentials = await self._load_credentials()
        except Exception:  # noqa: BLE001 - 设置读取/解密失败不发起私有请求
            return self._empty_error(
                now, "SETTINGS_UNAVAILABLE", COMMON_MESSAGES["SETTINGS_UNAVAILABLE"]
            )
        if credentials is None:
            return self._empty_error(
                now, "NOT_CONFIGURED", _error_message(self.venue, "NOT_CONFIGURED")
            )

        old = await self._read_cache()
        if old is not None and not refresh and self._is_fresh(old, now):
            return self._from_cache(old, now)

        owner = await self._acquire_lease()
        if owner is None:
            return self._fallback(
                configured=True,
                old=old,
                now=now,
                code="REFRESH_IN_PROGRESS",
                message=COMMON_MESSAGES["REFRESH_IN_PROGRESS"],
            )
        try:
            try:
                response = await (
                    self._fetch_binance(credentials, now)
                    if self.venue == "BINANCE"
                    else self._fetch_bitget(credentials, now)
                )
            except ExchangeAccountFailure as exc:
                return self._upstream_failure(old, now, exc.code)
            try:
                await self._write_cache(response)
            except Exception:  # noqa: BLE001 - 缓存写入失败不阻断本次只读响应
                pass
            return response
        finally:
            await self._release_lease(owner)
