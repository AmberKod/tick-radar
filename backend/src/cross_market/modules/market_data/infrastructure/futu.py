"""富途 OpenAPI 行情快照适配器（REST）。

端点 `POST /api/v1.0/quote/snapshot`，请求头 `Authorization: Bearer <AccessToken>`，
单次支持 1..400 个标的；本适配器按项目现有源契约限制在 1..50，与腾讯/新浪/Finnhub
一致，避免不同源对同一批自选给出不同的截断行为。

三条与公开源不同的口径，必须按它处理，否则会误判：

1. **业务失败通常仍返回 HTTP 200**，必须读 `ret_code`，不能只看状态码；
2. **部分标的无权限时进顶层 `skipped`**，其余照常返回——按标的降级，不整批失败；
3. **只有全部标的都失败才给错误码**，此时抛 `ProviderFailure` 交给上层整体降级。

`ret_code=-9 permission_denied` 与 `-11 rate_limited` 分开抛：前者是「账户没这个权限，
重试也没用」，后者是「这一轮太密，退避后可用」。上层据此决定降级还是重试，把两者
混成一个错误码，会让「没权限」被反复重试、把「限频」误判成永久失效。
"""

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import httpx

from cross_market.modules.market_data.application.ports import ProviderFailure
from cross_market.modules.market_data.domain.futu import futu_symbol_key, parse_futu_snapshot

SNAPSHOT_URL = "https://webapi.futunn.com/api/v1.0/quote/snapshot"
# 50 个标的的快照约 100–150KB；留 3 倍余量，同时防止异常响应撑爆内存。
MAX_BODY = 512 * 1024
REQUEST_TIMEOUT = 8

# 业务错误码 → 稳定错误码。未列出的按 PROVIDER_BUSINESS_ERROR 处理，不透传上游原文。
_ERROR_CODES = {
    -3: "PROVIDER_REQUEST_INVALID",
    -5: "PROVIDER_INTERNAL_ERROR",
    -7: "PROVIDER_SYMBOL_INVALID",
    -8: "PROVIDER_UNSUPPORTED",
    -9: "PROVIDER_PERMISSION_DENIED",
    -11: "PROVIDER_RATE_LIMIT",
    -13: "PROVIDER_QUOTA_UNAVAILABLE",
}


class _AuthRequired(Exception):
    """内部信号：401/403。用于在 stream 上下文外触发一次 token 刷新重试。"""


class FutuRestSource:
    """富途快照适配器；实现与 TencentSource/SinaSource/FinnhubRestSource 相同的源契约。

    `access_token` 由调用方注入（OAuth 2.0 换取的 Bearer Token）。富途的 Token 有时效，
    因此可选传入 `refresh`：收到 401/403 时**只重试一次**，成功则用新 Token 继续，
    失败则如实抛 `PROVIDER_AUTH_FAILED`——不在请求路径里做无上限重试，避免 Token 失效
    时把一轮采集拖成多次超时。
    """

    name = "futu_openapi"

    def __init__(
        self,
        client: httpx.AsyncClient,
        access_token: str,
        *,
        refresh: Callable[[], Awaitable[str]] | None = None,
        token_getter: Callable[[], str] | None = None,
        url: str = SNAPSHOT_URL,
    ):
        self.client = client
        self._access_token = access_token.strip()
        self._refresh = refresh
        self._token_getter = token_getter
        self._url = url

    def symbol_key(self, symbol: str) -> str | None:
        return futu_symbol_key(symbol)

    def parse(self, symbol: str, raw: str) -> dict:
        return parse_futu_snapshot(symbol, raw)

    async def fetch(self, symbols: list[str]) -> tuple[dict[str, str], datetime]:
        if not 1 <= len(symbols) <= 50:
            raise ValueError("单次请求必须包含1至50个代码")
        codes = list(dict.fromkeys(k for s in symbols if (k := futu_symbol_key(s)) is not None))
        # 未验证覆盖的证券不猜测代码，也不为它们发出请求。
        if not codes:
            return {}, datetime.now(UTC)
        items = await self._post(codes)
        received_at = datetime.now(UTC)
        records: dict[str, str] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            code = item.get("code")
            # 只接受本轮请求过的代码：上游若多返回记录，不把它带进缓存。
            if not isinstance(code, str) or code not in codes:
                continue
            records[code] = json.dumps(item, ensure_ascii=False)
        # 全部标的都被 skipped（无权限/不支持/代码无效）时，本轮等同无记录，
        # 交给上层整体降级；部分成功则只返回取到的部分。
        if not records:
            raise ProviderFailure("PROVIDER_NO_RECORD")
        return records, received_at

    async def _token(self) -> str:
        if self._token_getter is not None:
            latest = self._token_getter().strip()
            if latest:
                self._access_token = latest
        if not self._access_token and self._refresh is not None:
            self._access_token = (await self._refresh()).strip()
        return self._access_token

    async def _post(self, codes: list[str], *, retried: bool = False) -> list:
        token = await self._token()
        if not token:
            raise ProviderFailure("PROVIDER_AUTH_FAILED")
        try:
            body = await self._request(codes, token)
        except _AuthRequired:
            if retried or self._refresh is None:
                raise ProviderFailure("PROVIDER_AUTH_FAILED") from None
            self._access_token = (await self._refresh()).strip()
            return await self._post(codes, retried=True)
        try:
            envelope = json.loads(body)
        except ValueError as exc:
            raise ProviderFailure("PROVIDER_BODY_INVALID") from exc
        if not isinstance(envelope, dict):
            raise ProviderFailure("PROVIDER_BODY_INVALID")
        code = envelope.get("ret_code")
        # 业务成功恒为 0；个别网关会把数字写成字符串，按文本比较一并接受。
        if str(code) != "0":
            raise ProviderFailure(_ERROR_CODES.get(code, "PROVIDER_BUSINESS_ERROR"))
        data = envelope.get("data")
        items = data.get("snapshot_list") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ProviderFailure("PROVIDER_BODY_INVALID")
        return items

    async def _request(self, codes: list[str], token: str) -> str:
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with self.client.stream(
                    "POST",
                    self._url,
                    json={"code_list": codes},
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=httpx.Timeout(REQUEST_TIMEOUT, connect=4),
                    follow_redirects=False,
                ) as response:
                    if response.status_code in {401, 403}:
                        raise _AuthRequired
                    if response.status_code == 429:
                        raise ProviderFailure("PROVIDER_RATE_LIMIT")
                    if response.status_code != 200:
                        raise ProviderFailure("PROVIDER_HTTP_ERROR")
                    payload = bytearray()
                    async for chunk in response.aiter_bytes():
                        payload.extend(chunk)
                        if len(payload) > MAX_BODY:
                            raise ProviderFailure("PROVIDER_BODY_TOO_LARGE")
            return bytes(payload).decode("utf-8")
        except ProviderFailure:
            raise
        except _AuthRequired:
            raise
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise ProviderFailure("PROVIDER_TIMEOUT") from exc
        except (httpx.HTTPError, UnicodeError) as exc:
            raise ProviderFailure("PROVIDER_UNAVAILABLE") from exc
