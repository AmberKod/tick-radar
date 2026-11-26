"""单用户认证与服务端会话管理。

支持两种凭据进入受保护接口：
1. Authorization: Bearer <TR_API_TOKEN>（脚本/API 兼容）
2. HttpOnly Cookie `tr_session`（账号密码登录后签发，会话索引哈希存于 Redis）

未同时配置任何认证凭据时返回 503 AUTH_NOT_CONFIGURED。
"""

import hashlib
import json
import secrets
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from cross_market.shared.exceptions import AppError

SESSION_COOKIE_NAME = "tr_session"
SESSION_KEY_PREFIX = "auth:session:"
LOGIN_FAIL_KEY_PREFIX = "auth:login_fail:"
LOGIN_FAIL_LIMIT = 10
LOGIN_FAIL_WINDOW_SECONDS = 300

bearer = HTTPBearer(auto_error=False)


def _session_key(session_id: str) -> str:
    digest = hashlib.sha256(session_id.encode()).hexdigest()
    return f"{SESSION_KEY_PREFIX}{digest}"


def password_login_configured(settings) -> bool:
    username = getattr(settings, "auth_username", "") or ""
    password_obj = getattr(settings, "auth_password", None)
    password = (
        password_obj.get_secret_value()
        if hasattr(password_obj, "get_secret_value")
        else str(password_obj or "")
    )
    return bool(username.strip() and password)


def any_auth_configured(settings) -> bool:
    token_obj = getattr(settings, "api_token", None)
    token = (
        token_obj.get_secret_value()
        if hasattr(token_obj, "get_secret_value")
        else str(token_obj or "")
    )
    return bool(token) or password_login_configured(settings)


def verify_credentials(settings, username: str, password: str) -> bool:
    if not password_login_configured(settings):
        return False
    expected_user = settings.auth_username.strip().encode()
    expected_pass = settings.auth_password.get_secret_value().encode()
    # 恒定时间比对，避免用户名或密码长度/内容侧信道。
    user_ok = secrets.compare_digest(username.strip().encode(), expected_user)
    pass_ok = secrets.compare_digest(password.encode(), expected_pass)
    return user_ok and pass_ok


def client_bucket(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    host = forwarded or (request.client.host if request.client else "unknown")
    return hashlib.sha256(host.encode()).hexdigest()[:24]


async def check_login_rate_limit(redis, request: Request) -> None:
    if redis is None:
        return
    try:
        raw = await redis.get(f"{LOGIN_FAIL_KEY_PREFIX}{client_bucket(request)}")
    except Exception:  # noqa: BLE001 - Redis 不可用时交由创建会话阶段统一报错
        return
    if raw is not None and int(raw) >= LOGIN_FAIL_LIMIT:
        raise AppError(429, "LOGIN_RATE_LIMITED", "登录失败次数过多，请 5 分钟后再试")


async def record_login_failure(redis, request: Request) -> None:
    if redis is None:
        return
    key = f"{LOGIN_FAIL_KEY_PREFIX}{client_bucket(request)}"
    try:
        count = await redis.incr(key)
        if count == 1:
            await redis.expire(key, LOGIN_FAIL_WINDOW_SECONDS)
    except Exception:  # noqa: BLE001
        pass


async def clear_login_failures(redis, request: Request) -> None:
    if redis is None:
        return
    try:
        await redis.delete(f"{LOGIN_FAIL_KEY_PREFIX}{client_bucket(request)}")
    except Exception:  # noqa: BLE001
        pass


async def create_session(redis, username: str, ttl_seconds: int) -> str:
    if redis is None:
        raise AppError(503, "DEPENDENCY_UNAVAILABLE", "会话存储服务暂不可用")
    session_id = secrets.token_urlsafe(32)
    payload = json.dumps({"username": username}, ensure_ascii=False)
    try:
        await redis.set(_session_key(session_id), payload, ex=ttl_seconds)
    except Exception as exc:  # noqa: BLE001
        raise AppError(503, "DEPENDENCY_UNAVAILABLE", "会话存储服务暂不可用") from exc
    return session_id


async def read_session(redis, session_id: str) -> dict | None:
    if redis is None or not session_id:
        return None
    try:
        raw = await redis.get(_session_key(session_id))
    except Exception:  # noqa: BLE001
        return None
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except ValueError:
        return None


async def delete_session(redis, session_id: str | None) -> None:
    if redis is None or not session_id:
        return
    try:
        await redis.delete(_session_key(session_id))
    except Exception:  # noqa: BLE001
        pass


async def require_token(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
):
    settings = request.app.state.settings
    if not any_auth_configured(settings):
        raise AppError(503, "AUTH_NOT_CONFIGURED", "尚未配置 API 令牌")

    expected = settings.api_token.get_secret_value()
    if credentials is not None:
        if expected and secrets.compare_digest(credentials.credentials.encode(), expected.encode()):
            request.state.auth_method = "token"
            request.state.auth_username = None
            return
        raise AppError(401, "UNAUTHORIZED", "需要有效的 API 令牌")

    cookie = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie:
        redis = getattr(request.app.state, "redis", None)
        session = await read_session(redis, cookie)
        if session is not None:
            request.state.auth_method = "session"
            request.state.auth_username = session.get("username")
            return

    raise AppError(401, "UNAUTHORIZED", "请先登录或提供有效的 API 令牌")
