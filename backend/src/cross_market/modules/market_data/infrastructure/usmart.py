"""uSMART SG OpenAPI 行情快照适配器（只读 REST）。

鉴权与富途不同，是「登录态 + 请求签名」两件套：
- `Authorization` 是手机号 + 密码登录换来的 JWT，存在本地令牌文件里（不进版本库）；
- `X-Sign` 用渠道下发的 RSA 私钥对 `Authorization+X-Channel+X-Lang+X-Request-Id+X-Time+body`
  做 MD5withRSA 签名，再 URL-safe Base64。

令牌带过期时间（约 30 天），过期后需重新运行 `scripts/probe_usmart.py --login`。
令牌缺失、过期或私钥不可读时**不构造该源**，避免每个标的先吃一次认证失败再降级。
业务失败通常仍返回 HTTP 200，必须读响应体的 `code`；错误只抛出稳定错误码，
不透传上游 `msg`，避免把账号或签名细节带进日志与接口。
"""

from __future__ import annotations

import asyncio
import base64
import json
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from cross_market.modules.market_data.application.ports import ProviderFailure
from cross_market.modules.market_data.domain.usmart import (
    parse_usmart_snapshot,
    usmart_symbol_key,
)

REALTIME_PATH = "/quotes-openservice/api/v1/realtime"
QUOTE_URLS = {
    "prod": "https://open-hz.usmartsg.com:8443",
    "uat": "https://open-hz-uat.usmartsg.com",
}
# 50 个标的的快照约几十 KB；留足余量并防止异常响应撑爆内存。
MAX_BODY = 512 * 1024
REQUEST_TIMEOUT = 8

# 业务错误码 → 稳定错误码。未列出的按 PROVIDER_BUSINESS_ERROR 处理。
_ERROR_CODES = {
    107003: "PROVIDER_AUTH_FAILED",
    107008: "PROVIDER_AUTH_FAILED",
    107012: "PROVIDER_PERMISSION_DENIED",
    806109: "PROVIDER_PERMISSION_DENIED",
}


@dataclass(frozen=True)
class UsmartSession:
    token: str
    channel: str
    env: str
    private_key: rsa.RSAPrivateKey
    expires_at: float | None = None

    def expiry_note(self, now: float | None = None) -> str:
        """令牌有效期提示；只含日期与剩余天数，不含令牌内容。"""
        if self.expires_at is None:
            return "令牌未声明过期时间"
        moment = datetime.fromtimestamp(self.expires_at, tz=UTC)
        remaining = self.expires_at - (time.time() if now is None else now)
        days = int(remaining // 86400)
        if days < 0:
            return f"令牌已于 {moment:%Y-%m-%d} 过期"
        note = f"令牌有效期至 {moment:%Y-%m-%d}（剩余 {days} 天）"
        if days < 7:
            note += "，请尽快重新运行 scripts/probe_usmart.py --login"
        return note


def _load_private_key(path: Path) -> rsa.RSAPrivateKey:
    """先按 PEM 读，失败再按 base64(DER) 读——券商下发的私钥常见是裸 base64 串。"""
    data = path.read_bytes()
    try:
        key = serialization.load_pem_private_key(data, password=None)
    except ValueError:
        key = serialization.load_der_private_key(
            base64.b64decode(b"".join(data.split())), password=None
        )
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ValueError("不是 RSA 私钥")
    return key


def load_usmart_session(
    token_file: Path | None, private_key_file: Path | None
) -> tuple[UsmartSession | None, str]:
    """加载令牌与私钥；失败返回 (None, 原因说明)，说明不含密钥内容。"""
    if token_file is None or private_key_file is None:
        return None, "未配置 TR_USMART_TOKEN_FILE / TR_USMART_PRIVATE_KEY_FILE"
    try:
        record = json.loads(token_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, "uSMART 令牌文件不可读，请先运行 scripts/probe_usmart.py --login"
    if not isinstance(record, dict):
        return None, "uSMART 令牌文件格式无效"
    token = str(record.get("token") or "").strip()
    channel = str(record.get("channel") or "").strip()
    env = str(record.get("env") or "prod").strip()
    if not token or not channel:
        return None, "uSMART 令牌文件缺少 token 或 channel"
    if env not in QUOTE_URLS:
        return None, "uSMART 令牌文件环境无效"
    expiration = record.get("expiration")
    expires_at: float | None = None
    if isinstance(expiration, (int, float)) and not isinstance(expiration, bool) and expiration > 0:
        expires_at = expiration / 1000 if expiration > 10**11 else float(expiration)
        if expires_at <= time.time():
            return None, "uSMART 登录令牌已过期，请重新运行 scripts/probe_usmart.py --login"
    try:
        private_key = _load_private_key(private_key_file)
    except (OSError, ValueError, TypeError):
        return None, "uSMART 私钥文件不可读或格式无效"
    return (
        UsmartSession(
            token=token,
            channel=channel,
            env=env,
            private_key=private_key,
            expires_at=expires_at,
        ),
        "",
    )


def _sign(private_key: rsa.RSAPrivateKey, content: bytes) -> str:
    signature = private_key.sign(content, padding.PKCS1v15(), hashes.MD5())
    return base64.urlsafe_b64encode(signature).decode("ascii")


def _request_id() -> str:
    """19 位数字请求号（时间戳前 13 位 + 6 位随机），满足文档长度要求。"""
    return f"{int(time.time() * 1000)}{random.randint(100000, 999999)}"


class UsmartRestSource:
    """uSMART 快照适配器；实现与富途/腾讯等相同的源契约。"""

    name = "usmart_openapi"

    def __init__(
        self,
        client: httpx.AsyncClient,
        session: UsmartSession,
        *,
        token_file: Path | None = None,
        private_key_file: Path | None = None,
        url: str | None = None,
        clock: Callable[[], float] | None = None,
    ):
        self.client = client
        self._session = session
        self._token_file = token_file
        self._private_key_file = private_key_file
        self._token_mtime: float | None = None
        if token_file is not None:
            try:
                self._token_mtime = token_file.stat().st_mtime
            except OSError:
                pass
        self._url = url or f"{QUOTE_URLS[session.env]}{REALTIME_PATH}"
        self._clock = clock or time.time

    def _reload_if_changed(self) -> None:
        if self._token_file is None or self._private_key_file is None:
            return
        try:
            mtime = self._token_file.stat().st_mtime
        except OSError:
            return
        if self._token_mtime is not None and mtime == self._token_mtime:
            return
        reloaded, _ = load_usmart_session(self._token_file, self._private_key_file)
        self._token_mtime = mtime
        if reloaded is not None:
            self._session = reloaded

    def session_note(self) -> str:
        """动态计算当前 uSMART 令牌剩余天数提示，避免进程启动后文案冻结。"""
        self._reload_if_changed()
        return self._session.expiry_note(self._clock())

    def symbol_key(self, symbol: str) -> str | None:
        return usmart_symbol_key(symbol)

    def parse(self, symbol: str, raw: str) -> dict:
        return parse_usmart_snapshot(symbol, raw)

    async def fetch(self, symbols: list[str]) -> tuple[dict[str, str], datetime]:
        if not 1 <= len(symbols) <= 50:
            raise ValueError("单次请求必须包含1至50个代码")
        codes = list(dict.fromkeys(k for s in symbols if (k := usmart_symbol_key(s)) is not None))
        if not codes:
            return {}, datetime.now(UTC)
        items = await self._post(codes)
        received_at = datetime.now(UTC)
        records: dict[str, str] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            code = f"{item.get('market')}{item.get('symbol')}"
            # 只接受本轮请求过的代码：上游若多返回记录，不把它带进缓存。
            if code not in codes:
                continue
            records[code] = json.dumps(item, ensure_ascii=False)
        if not records:
            raise ProviderFailure("PROVIDER_NO_RECORD")
        return records, received_at

    async def _post(self, codes: list[str]) -> list:
        self._reload_if_changed()
        now = self._clock()
        if self._session.expires_at is not None and self._session.expires_at <= now:
            raise ProviderFailure("PROVIDER_AUTH_FAILED")
        body = json.dumps({"secuIds": codes}, separators=(",", ":"), ensure_ascii=False)
        req_id = _request_id()
        timestamp = str(int(now))
        lang = "1"
        session = self._session
        content = f"{session.token}{session.channel}{lang}{req_id}{timestamp}{body}".encode()
        headers = {
            "Content-Type": "application/json",
            "X-Channel": session.channel,
            "X-Lang": lang,
            "X-Request-Id": req_id,
            "X-Time": timestamp,
            "X-Sign": _sign(session.private_key, content),
            "Authorization": session.token,
        }
        try:
            raw = await self._request(body, headers)
        except ProviderFailure:
            raise
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise ProviderFailure("PROVIDER_TIMEOUT") from exc
        except (httpx.HTTPError, UnicodeError) as exc:
            raise ProviderFailure("PROVIDER_UNAVAILABLE") from exc
        try:
            envelope = json.loads(raw)
        except ValueError as exc:
            raise ProviderFailure("PROVIDER_BODY_INVALID") from exc
        if not isinstance(envelope, dict):
            raise ProviderFailure("PROVIDER_BODY_INVALID")
        code = envelope.get("code")
        if str(code) != "0":
            mapped = _ERROR_CODES.get(code if isinstance(code, int) else -1)
            raise ProviderFailure(mapped or "PROVIDER_BUSINESS_ERROR")
        data = envelope.get("data")
        items = data.get("list") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ProviderFailure("PROVIDER_BODY_INVALID")
        return items

    async def _request(self, body: str, headers: dict[str, str]) -> str:
        async with asyncio.timeout(REQUEST_TIMEOUT):
            async with self.client.stream(
                "POST",
                self._url,
                content=body.encode(),
                headers=headers,
                timeout=httpx.Timeout(REQUEST_TIMEOUT, connect=4),
                follow_redirects=False,
            ) as response:
                if response.status_code in {401, 403}:
                    raise ProviderFailure("PROVIDER_AUTH_FAILED")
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
