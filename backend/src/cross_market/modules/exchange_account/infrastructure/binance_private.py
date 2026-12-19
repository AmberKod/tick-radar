"""币安私有只读接口适配器（USDⓈ-M 持仓、合约账户摘要与现货余额）。

只调用四个只读 GET 端点，不包含下单、撤单、划转、提币等任何写操作：
- `GET /fapi/v1/time`（合约服务器时间，用于校准签名时间戳）
- `GET /fapi/v2/positionRisk`（USDⓈ-M 全部持仓，含单向 BOTH 与双向 LONG/SHORT；v2 才返回
  `leverage` 与 `marginType`，v3 已不含这两项）
- `GET /fapi/v3/account`（USDⓈ-M 账户摘要）
- `GET /api/v3/time` + `GET /api/v3/account`（现货余额；私有现货端点只在 api.binance.com 提供）

签名：`HEX(HMAC-SHA256(queryString, secret))`，请求头携带 `X-MBX-APIKEY`，
查询串必须包含 `timestamp` 与 `recvWindow`，且参与签名的查询串与实际发送的完全一致。
每次快照先同步服务器时间以抵消时钟偏移；遇到 -1021（时间戳越界）时重新校准并重试一次。
凭据只存在于本次请求内存中，不写日志、不回显、不拼接到异常信息里。
"""

import asyncio
import hashlib
import hmac
import json
import time
from datetime import UTC, datetime
from urllib.parse import urlencode

import httpx

from cross_market.modules.exchange_account.domain.positions import (
    AccountRecordError,
    parse_binance_account,
    parse_binance_positions,
    parse_binance_spot_balances,
)
from cross_market.modules.exchange_account.infrastructure.bitget_private import (
    ExchangeAccountFailure,
)

USD_M_HOST = "https://fapi.binance.com"
SPOT_HOST = "https://api.binance.com"
USD_M_TIME_PATH = "/fapi/v1/time"
USD_M_POSITIONS_PATH = "/fapi/v2/positionRisk"
USD_M_ACCOUNT_PATH = "/fapi/v3/account"
SPOT_TIME_PATH = "/api/v3/time"
SPOT_ACCOUNT_PATH = "/api/v3/account"
MAX_BODY = 4 * 1024 * 1024
REQUEST_TIMEOUT = 15
RECV_WINDOW = "5000"
# 服务器时间与本地相差超过 5 分钟视为不可靠，不发起签名请求。
MAX_CLOCK_OFFSET_MS = 300_000
CLOCK_SKEW_CODE = "-1021"
AUTH_CODES = frozenset({"-1022", "-2014", "-2015", "-2016"})


def binance_signature(secret: str, query: str) -> str:
    """币安 HMAC-SHA256 签名：对完整查询串（含 timestamp/recvWindow）取十六进制摘要。"""
    return hmac.new(secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()


def build_binance_request(
    api_key: str, api_secret: str, path: str, params: dict[str, str], timestamp_ms: int
) -> tuple[str, dict[str, str]]:
    """构造带签名的请求路径与请求头；参数顺序固定，签名后追加 signature。"""
    items = sorted(params.items())
    items.extend([("recvWindow", RECV_WINDOW), ("timestamp", str(timestamp_ms))])
    query = urlencode(items)
    return (
        f"{path}?{query}&signature={binance_signature(api_secret, query)}",
        {"X-MBX-APIKEY": api_key},
    )


class BinancePrivateSource:
    """币安私有只读查询；任何失败都映射为稳定错误码，不透出上游原文与凭据。"""

    def __init__(self, client: httpx.AsyncClient, *, api_key: str, api_secret: str):
        self.client = client
        self.api_key = api_key
        self.api_secret = api_secret
        self._offsets: dict[str, int] = {}

    @staticmethod
    def _bucket(host: str) -> str:
        return "spot" if host == SPOT_HOST else "usdm"

    async def _request(
        self, host: str, path: str, params: dict[str, str] | None = None
    ) -> tuple[object, int, datetime]:
        request_path = path
        headers: dict[str, str] = {}
        if params is not None:
            request_path, headers = build_binance_request(
                self.api_key,
                self.api_secret,
                path,
                params,
                int(time.time() * 1000 + self._offsets[self._bucket(host)]),
            )
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with self.client.stream(
                    "GET",
                    host + request_path,
                    headers=headers or None,
                    timeout=httpx.Timeout(REQUEST_TIMEOUT, connect=10),
                    follow_redirects=False,
                ) as response:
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
        if status_code in (418, 429):
            raise ExchangeAccountFailure("PROVIDER_RATE_LIMIT")
        if status_code == 451:
            raise ExchangeAccountFailure("LOCATION_RESTRICTED")
        if status_code in (401, 403):
            raise ExchangeAccountFailure("AUTH_FAILED")
        try:
            parsed = json.loads(text, parse_float=str)
        except ValueError as exc:
            if status_code != 200:
                raise ExchangeAccountFailure("PROVIDER_HTTP_ERROR") from exc
            raise ExchangeAccountFailure("INVALID_PROVIDER_RECORD") from exc
        if not isinstance(parsed, (dict, list)):
            raise ExchangeAccountFailure("INVALID_PROVIDER_RECORD")
        code = str(parsed.get("code", "")) if isinstance(parsed, dict) else ""
        if code == CLOCK_SKEW_CODE:
            raise ExchangeAccountFailure("CLOCK_SKEW")
        if status_code != 200:
            raise ExchangeAccountFailure(
                "AUTH_FAILED" if code in AUTH_CODES else "PROVIDER_HTTP_ERROR"
            )
        return parsed, status_code, received_at

    async def _sync_clock(self, host: str, time_path: str) -> None:
        """用服务器时间校准本地时钟偏移；请求往返过久或偏移过大视为不可靠。"""
        started = time.time() * 1000
        payload, _, _ = await self._request(host, time_path)
        finished = time.time() * 1000
        try:
            server_time = int(payload["serverTime"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ExchangeAccountFailure("INVALID_PROVIDER_RECORD") from exc
        # 使用往返中点估算本地对应时刻，避免代理建连耗时把 offset 虚高导致 -1021 未来时间戳。
        midpoint = (started + finished) / 2
        offset = int(round(server_time - midpoint))
        if abs(offset) > MAX_CLOCK_OFFSET_MS:
            raise ExchangeAccountFailure("CLOCK_UNRELIABLE")
        self._offsets[self._bucket(host)] = offset

    async def _signed(self, host: str, time_path: str, path: str) -> tuple[object, datetime]:
        """先校准时间再签名请求；时间戳被拒时重新校准并重试一次。"""
        for attempt in range(2):
            if self._bucket(host) not in self._offsets:
                await self._sync_clock(host, time_path)
            try:
                payload, _, received_at = await self._request(host, path, {})
                return payload, received_at
            except ExchangeAccountFailure as exc:
                if exc.code != "CLOCK_SKEW" or attempt:
                    raise
                self._offsets.pop(self._bucket(host), None)
        raise ExchangeAccountFailure("CLOCK_SKEW")

    async def fetch_positions(self) -> tuple[list[dict], datetime]:
        payload, received_at = await self._signed(
            USD_M_HOST, USD_M_TIME_PATH, USD_M_POSITIONS_PATH
        )
        try:
            return parse_binance_positions(payload), received_at
        except AccountRecordError as exc:
            raise ExchangeAccountFailure(exc.code) from exc

    async def fetch_account(self) -> tuple[dict, datetime]:
        payload, received_at = await self._signed(USD_M_HOST, USD_M_TIME_PATH, USD_M_ACCOUNT_PATH)
        try:
            return parse_binance_account(payload), received_at
        except AccountRecordError as exc:
            raise ExchangeAccountFailure(exc.code) from exc

    async def fetch_spot_balances(self) -> tuple[list[dict], datetime]:
        payload, received_at = await self._signed(SPOT_HOST, SPOT_TIME_PATH, SPOT_ACCOUNT_PATH)
        try:
            return parse_binance_spot_balances(payload), received_at
        except AccountRecordError as exc:
            raise ExchangeAccountFailure(exc.code) from exc

    async def fetch_snapshot(
        self,
    ) -> tuple[list[dict], dict, list[dict], datetime, str, ExchangeAccountFailure | None]:
        """顺序拉取持仓、合约账户与现货余额。

        返回 (持仓, 账户摘要, 现货余额, 接收时间, 持仓模式, 现货失败原因)。
        合约持仓或账户失败时整体失败；现货余额失败不影响合约快照，由调用方附加告警。
        """
        positions, positions_at = await self.fetch_positions()
        account, account_at = await self.fetch_account()
        spot: list[dict] = []
        spot_error: ExchangeAccountFailure | None = None
        spot_at = positions_at
        try:
            spot, spot_at = await self.fetch_spot_balances()
        except ExchangeAccountFailure as exc:
            spot_error = exc
        account_mode = (
            "HEDGE"
            if any(item["pos_mode"] == "hedge_mode" for item in positions)
            else "ONE_WAY"
        )
        return (
            positions,
            account,
            spot,
            max(positions_at, account_at, spot_at),
            account_mode,
            spot_error,
        )
