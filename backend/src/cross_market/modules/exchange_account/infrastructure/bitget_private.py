"""Bitget v2 私有只读接口适配器（持仓与合约账户摘要）。

只调用两个只读 GET 端点，不包含下单、撤单、划转、提币等任何写操作：
- `GET /api/v2/mix/position/all-position`（USDT-FUTURES，marginCoin=USDT）
- `GET /api/v2/mix/account/accounts`（USDT-FUTURES）

签名：`Base64(HMAC-SHA256(timestamp + METHOD + requestPathWithQuery + body, secret))`，
请求头携带 `ACCESS-KEY` / `ACCESS-SIGN` / `ACCESS-TIMESTAMP` / `ACCESS-PASSPHRASE`。
凭据只存在于本次请求内存中，不写日志、不回显、不拼接到异常信息里。
"""

import asyncio
import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime
from urllib.parse import urlencode

import httpx

from cross_market.modules.exchange_account.domain.positions import (
    AccountRecordError,
    parse_bitget_accounts,
    parse_bitget_positions,
    parse_bitget_uta_accounts,
    parse_bitget_uta_positions,
)

# 与公开行情观察域使用同一 Bitget 主机与超时/体积预算，但保持模块自包含，不跨模块引用基础设施层。
BITGET_HOST = "https://api.bitget.com"
MAX_BODY = 64 * 1024
REQUEST_TIMEOUT = 15
PRODUCT_TYPE = "USDT-FUTURES"
MARGIN_COIN = "USDT"
POSITIONS_PATH = "/api/v2/mix/position/all-position"
ACCOUNTS_PATH = "/api/v2/mix/account/accounts"
UTA_POSITIONS_PATH = "/api/v3/position/current-position"
UTA_ACCOUNTS_PATH = "/api/v3/account/assets"


class ExchangeAccountFailure(RuntimeError):
    """私有只读查询失败；只保留稳定错误码，不携带上游原文与凭据。"""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def bitget_signature(
    secret: str, timestamp: str, method: str, request_path: str, body: str = ""
) -> str:
    """Bitget v2 签名：timestamp + method + requestPath(含查询串) + body 的 HMAC-SHA256。"""
    payload = f"{timestamp}{method.upper()}{request_path}{body}"
    digest = hmac.new(
        secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).digest()
    return base64.b64encode(digest).decode("ascii")


def build_bitget_headers(
    api_key: str,
    api_secret: str,
    passphrase: str,
    method: str,
    request_path: str,
    body: str = "",
    *,
    timestamp_ms: int | None = None,
) -> dict[str, str]:
    """构造私有只读请求头；GET 不发送 body，也不额外携带 Content-Type。"""
    timestamp = str(
        timestamp_ms if timestamp_ms is not None else int(datetime.now(UTC).timestamp() * 1000)
    )
    headers = {
        "ACCESS-KEY": api_key,
        "ACCESS-SIGN": bitget_signature(api_secret, timestamp, method, request_path, body),
        "ACCESS-TIMESTAMP": timestamp,
        "ACCESS-PASSPHRASE": passphrase,
    }
    if body:
        headers["Content-Type"] = "application/json"
    return headers


class BitgetPrivateSource:
    """Bitget 私有只读查询；任何失败都映射为稳定错误码，不透出上游原文与凭据。"""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        api_key: str,
        api_secret: str,
        passphrase: str,
    ):
        self.client = client
        self.api_key = api_key
        self.api_secret = api_secret
        self.passphrase = passphrase

    async def _get(self, path: str, params: dict[str, str]) -> tuple[object, datetime]:
        query = urlencode(sorted(params.items()))
        request_path = f"{path}?{query}" if query else path
        headers = build_bitget_headers(
            self.api_key, self.api_secret, self.passphrase, "GET", request_path
        )
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with self.client.stream(
                    "GET",
                    BITGET_HOST + request_path,
                    headers=headers,
                    timeout=httpx.Timeout(REQUEST_TIMEOUT, connect=10),
                    follow_redirects=False,
                ) as response:
                    if response.status_code == 429:
                        raise ExchangeAccountFailure("PROVIDER_RATE_LIMIT")
                    if response.status_code == 451:
                        raise ExchangeAccountFailure("LOCATION_RESTRICTED")
                    if response.status_code in (401, 403):
                        raise ExchangeAccountFailure("AUTH_FAILED")
                    if response.status_code not in (200, 400):
                        raise ExchangeAccountFailure("PROVIDER_HTTP_ERROR")
                    status_code = response.status_code
                    payload = bytearray()
                    async for chunk in response.aiter_bytes():
                        payload.extend(chunk)
                        if len(payload) > MAX_BODY:
                            raise ExchangeAccountFailure("PROVIDER_BODY_TOO_LARGE")
                    received_at = datetime.now(UTC)
                text = bytes(payload).decode("utf-8")
        except ExchangeAccountFailure:
            raise
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise ExchangeAccountFailure("PROVIDER_TIMEOUT") from exc
        except (httpx.HTTPError, UnicodeError) as exc:
            raise ExchangeAccountFailure("PROVIDER_UNAVAILABLE") from exc
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            if status_code == 400:
                raise ExchangeAccountFailure("PROVIDER_HTTP_ERROR") from exc
            raise ExchangeAccountFailure("INVALID_PROVIDER_RECORD") from exc
        if not isinstance(parsed, (dict, list)):
            if status_code == 400:
                raise ExchangeAccountFailure("PROVIDER_HTTP_ERROR")
            raise ExchangeAccountFailure("INVALID_PROVIDER_RECORD")
        # UTA 账户调用经典 v2 接口会返回 HTTP 400 + code 40085，由调用方切换 v3 只读端点。
        if status_code == 400:
            if isinstance(parsed, dict) and parsed.get("code") == "40085":
                raise ExchangeAccountFailure("UNSUPPORTED_ACCOUNT_MODE")
            raise ExchangeAccountFailure("PROVIDER_HTTP_ERROR")
        # 平台业务拒绝（无效 Key、Passphrase 或权限）不重试、不透出上游文案。
        if isinstance(parsed, dict) and parsed.get("code") != "00000":
            raise ExchangeAccountFailure("PROVIDER_REJECTED")
        return parsed, received_at

    async def fetch_positions(self) -> tuple[list[dict], datetime]:
        payload, received_at = await self._get(
            POSITIONS_PATH, {"marginCoin": MARGIN_COIN, "productType": PRODUCT_TYPE}
        )
        try:
            return parse_bitget_positions(payload), received_at
        except AccountRecordError as exc:
            raise ExchangeAccountFailure(exc.code) from exc

    async def fetch_accounts(self) -> tuple[dict | None, datetime]:
        payload, received_at = await self._get(ACCOUNTS_PATH, {"productType": PRODUCT_TYPE})
        try:
            return parse_bitget_accounts(payload), received_at
        except AccountRecordError as exc:
            raise ExchangeAccountFailure(exc.code) from exc

    async def fetch_uta_positions(self) -> tuple[list[dict], datetime]:
        payload, received_at = await self._get(
            UTA_POSITIONS_PATH, {"category": PRODUCT_TYPE}
        )
        try:
            return parse_bitget_uta_positions(payload), received_at
        except AccountRecordError as exc:
            raise ExchangeAccountFailure(exc.code) from exc

    async def fetch_uta_accounts(self) -> tuple[dict, datetime]:
        payload, received_at = await self._get(UTA_ACCOUNTS_PATH, {})
        try:
            return parse_bitget_uta_accounts(payload), received_at
        except AccountRecordError as exc:
            raise ExchangeAccountFailure(exc.code) from exc

    async def fetch_snapshot(self) -> tuple[list[dict], dict | None, datetime, str]:
        """顺序拉取持仓与账户摘要；经典账户失败于 40085 时自动切换 UTA v3 只读端点。"""
        try:
            positions, positions_at = await self.fetch_positions()
            account, accounts_at = await self.fetch_accounts()
            return positions, account, max(positions_at, accounts_at), "CLASSIC"
        except ExchangeAccountFailure as exc:
            if exc.code != "UNSUPPORTED_ACCOUNT_MODE":
                raise
        positions, positions_at = await self.fetch_uta_positions()
        account, accounts_at = await self.fetch_uta_accounts()
        return positions, account, max(positions_at, accounts_at), "UTA"
