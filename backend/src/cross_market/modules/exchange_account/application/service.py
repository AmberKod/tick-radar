"""Bitget 合约账户只读持仓观察服务。

- 凭据每轮从系统设置页读取并解密，保存后无需重启 Worker/API；
- Redis 缓存最后一次成功快照，GET 命中新鲜缓存直接返回；POST/Worker 强制刷新；
- 刷新带短期租约，避免 API 与 Worker 同时请求；
- 失败语义：有旧快照则保留原数值并降 STALE 附错误码；无旧快照返回空列表，
  绝不补零、不伪造持仓、不缓存失败结果。
"""

from datetime import UTC, datetime
from uuid import uuid4

from cross_market.modules.exchange_account.application.schemas import (
    STALE_WARNING,
    WARNING,
    ExchangeAccountError,
    ExchangeAccountSummaryDTO,
    ExchangePositionDTO,
    ExchangePositionsResponse,
)
from cross_market.modules.exchange_account.infrastructure.bitget_private import (
    BitgetPrivateSource,
    ExchangeAccountFailure,
)
from cross_market.modules.system.application.exchange_account_settings import (
    load_bitget_credentials,
)

CACHE_KEY = "exchange_account:bitget:v1"
LOCK_KEY = "lock:exchange_account:bitget"
CACHE_TTL_SECONDS = 3600
LOCK_TTL_SECONDS = 45
DISABLED_MESSAGE = "合约持仓观察域已停用，未请求私有接口"
ERROR_MESSAGES = {
    "NOT_CONFIGURED": "尚未在系统设置页配置 Bitget 只读 API 凭据",
    "OBSERVATION_DISABLED": DISABLED_MESSAGE,
    "SETTINGS_UNAVAILABLE": "读取系统设置失败，未发起私有接口请求",
    "AUTH_FAILED": "Bitget 鉴权失败，请检查 API Key、Secret、Passphrase 及只读权限",
    "PROVIDER_REJECTED": "平台拒绝了只读查询，请检查 API Key 权限或账户模式",
    "UNSUPPORTED_ACCOUNT_MODE": "账户模式暂不支持，未能切换到统一交易账户只读端点",
    "PROVIDER_TIMEOUT": "Bitget 私有接口请求超时",
    "PROVIDER_UNAVAILABLE": "Bitget 私有接口不可达",
    "PROVIDER_HTTP_ERROR": "Bitget 私有接口返回非成功状态",
    "PROVIDER_RATE_LIMIT": "Bitget 私有接口触发限流",
    "PROVIDER_BODY_TOO_LARGE": "Bitget 私有接口响应体过大",
    "INVALID_PROVIDER_RECORD": "Bitget 私有接口原始记录无效",
    "LOCATION_RESTRICTED": "该端点在当前出口被平台条款地域限制拒绝，未绕过、未补数",
    "REFRESH_IN_PROGRESS": "另一刷新正在进行，返回已有持仓快照",
}


class ExchangeAccountService:
    """只读持仓快照；每次调用独立处理，任何失败都不影响已有缓存的安全性。"""

    def __init__(self, client, redis, settings, session_factory, key_file: str):
        self.client = client
        self.redis = redis
        self.enabled = getattr(settings, "exchange_account_enabled", True)
        self.stale_seconds = getattr(settings, "exchange_account_stale_seconds", 180)
        self.session_factory = session_factory
        self.key_file = key_file

    async def _load_credentials(self) -> dict[str, str] | None:
        async with self.session_factory() as session:
            return await load_bitget_credentials(session, self.key_file)

    async def _read_cache(self) -> ExchangePositionsResponse | None:
        try:
            raw = await self.redis.get(CACHE_KEY)
            if not raw:
                return None
            return ExchangePositionsResponse.model_validate_json(raw)
        except Exception:  # noqa: BLE001 - 缓存损坏按未命中处理，仍可直连上游
            return None

    async def _write_cache(self, response: ExchangePositionsResponse) -> None:
        await self.redis.set(CACHE_KEY, response.model_dump_json(), ex=CACHE_TTL_SECONDS)

    async def _acquire_lease(self) -> str | None:
        owner = uuid4().hex
        try:
            acquired = await self.redis.set(LOCK_KEY, owner, nx=True, ex=LOCK_TTL_SECONDS)
        except Exception:  # noqa: BLE001 - 缓存不可用时允许直连，避免整体不可用
            return owner
        return owner if acquired else None

    async def _release_lease(self, owner: str) -> None:
        try:
            if await self.redis.get(LOCK_KEY) == owner:
                await self.redis.delete(LOCK_KEY)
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

    async def get_positions(self, refresh: bool = False) -> ExchangePositionsResponse:
        now = datetime.now(UTC)
        if not self.enabled:
            return self._fallback(
                configured=False,
                old=None,
                now=now,
                code="OBSERVATION_DISABLED",
                message=DISABLED_MESSAGE,
            )
        try:
            credentials = await self._load_credentials()
        except Exception:  # noqa: BLE001 - 设置读取/解密失败不发起私有请求
            return self._fallback(
                configured=False,
                old=None,
                now=now,
                code="SETTINGS_UNAVAILABLE",
                message=ERROR_MESSAGES["SETTINGS_UNAVAILABLE"],
            )
        if credentials is None:
            return self._fallback(
                configured=False,
                old=None,
                now=now,
                code="NOT_CONFIGURED",
                message=ERROR_MESSAGES["NOT_CONFIGURED"],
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
                message=ERROR_MESSAGES["REFRESH_IN_PROGRESS"],
            )
        try:
            source = BitgetPrivateSource(
                self.client,
                api_key=credentials["api_key"],
                api_secret=credentials["api_secret"],
                passphrase=credentials["passphrase"],
            )
            try:
                positions, account, received_at, account_mode = await source.fetch_snapshot()
            except ExchangeAccountFailure as exc:
                return self._fallback(
                    configured=True,
                    old=old,
                    now=now,
                    code=exc.code,
                    message=ERROR_MESSAGES.get(exc.code, "Bitget 私有接口请求失败"),
                )
            response = ExchangePositionsResponse(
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
            try:
                await self._write_cache(response)
            except Exception:  # noqa: BLE001 - 缓存写入失败不阻断本次只读响应
                pass
            return response
        finally:
            await self._release_lease(owner)
