"""富途 OAuth Token 的加载与刷新。

Token 存文件而不是环境变量：富途文档明确要求「不要存储在环境变量中」，因为环境变量
会随子进程、日志和崩溃转储一起扩散出去。

有效期是两个不同的窗口：`access_token` 2 小时，`refresh_token` 默认 14 天。本模块在
收到 401 时用 `refresh_token` 换新并写回文件，让常驻服务在 14 天内自愈；超过 14 天
必须重新走一次浏览器授权（`scripts/futu_login.py`）。**这是 OAuth 路径的固有限制**，
不是实现缺陷——要彻底摆脱它，得换成 AppKey 签名。
"""

import asyncio
import json
import time
from pathlib import Path

import httpx

TOKEN_URL = "https://webapi.futunn.com/oauth2/token"
REFRESH_TIMEOUT = 10


class FutuTokenStore:
    """持有 AccessToken，并在需要时用 refresh_token 续期。

    刷新失败**不抛异常**，返回旧 Token：上层会拿到 401 并降级到腾讯源，这比在刷新
    失败时中断整条历史查询链路更符合「尽力而为」的定位。
    """

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        access_token: str = "",
        path: Path | None = None,
    ):
        self.client = client
        self._token = access_token.strip()
        self._path = path
        self._refresh_token = ""
        self._client_id = ""
        self._mtime: float | None = None
        self._lock = asyncio.Lock()
        if path is not None:
            self._load()

    @property
    def available(self) -> bool:
        self._reload_if_changed()
        return bool(self._token)

    @property
    def current(self) -> str:
        """同步取当前 Token；检测到跨进程写盘更新时自动重载。"""
        self._reload_if_changed()
        return self._token

    @property
    def refreshable(self) -> bool:
        self._reload_if_changed()
        return bool(self._refresh_token and self._client_id)

    def _reload_if_changed(self) -> None:
        if self._path is None:
            return
        try:
            mtime = self._path.stat().st_mtime
        except OSError:
            return
        if self._mtime is not None and mtime == self._mtime:
            return
        self._load(force=True, mtime=mtime)

    def _load(self, *, force: bool = False, mtime: float | None = None) -> None:
        if self._path is None:
            return
        try:
            if mtime is None:
                mtime = self._path.stat().st_mtime
            record = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(record, dict):
            return
        file_token = str(record.get("access_token") or "").strip()
        if file_token and (force or not self._token):
            self._token = file_token
        self._refresh_token = str(record.get("refresh_token") or "").strip()
        self._client_id = str(record.get("client_id") or "").strip()
        self._mtime = mtime

    async def token(self) -> str:
        self._reload_if_changed()
        return self._token

    async def refresh(self) -> str:
        before = self._token
        async with self._lock:
            self._reload_if_changed()
            if self._token and self._token != before:
                # 其他协程或跨进程（如 Worker）已刷新令牌，直接复用，不重复换新。
                return self._token
            if not self.refreshable:
                return self._token
            try:
                async with asyncio.timeout(REFRESH_TIMEOUT):
                    response = await self.client.post(
                        TOKEN_URL,
                        data={
                            "grant_type": "refresh_token",
                            "refresh_token": self._refresh_token,
                            "client_id": self._client_id,
                        },
                        timeout=httpx.Timeout(REFRESH_TIMEOUT, connect=4),
                    )
            except (TimeoutError, httpx.HTTPError):
                return self._token
            if response.status_code >= 400:
                return self._token
            try:
                payload = response.json()
            except ValueError:
                return self._token
            if not isinstance(payload, dict):
                return self._token
            token = str(payload.get("access_token") or "").strip()
            if not token:
                return self._token
            self._token = token
            self._persist(payload)
            return token

    def _persist(self, payload: dict) -> None:
        """写回文件；失败只影响下次启动，不影响本次调用。"""
        if self._path is None:
            return
        record = {
            "client_id": self._client_id,
            "access_token": self._token,
            # 刷新不会轮换 refresh_token，沿用原值。
            "refresh_token": self._refresh_token,
            "scope": payload.get("scope"),
            "expires_at": int(time.time()) + int(payload.get("expires_in") or 0),
            "obtained_at": int(time.time()),
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(
                json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            self._path.chmod(0o600)
            self._mtime = self._path.stat().st_mtime
        except OSError:
            return
