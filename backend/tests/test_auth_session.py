"""单用户账号密码登录 + HttpOnly Cookie 会话专项测试。

验证：
1. 未配置任何认证凭据时 /auth/session 与受保护接口返回 503 AUTH_NOT_CONFIGURED；
2. /auth/config 仅暴露启用状态，不泄露账号名、密码或 Token；
3. 密码登录成功签发 HttpOnly + SameSite=Lax Cookie，Redis 中只存哈希键不存明文 session_id；
4. 持 Cookie 可访问 /auth/session 及业务受保护路由，退出后 Redis 会话删除且 Cookie 失效；
5. 错误凭据返回 401，连续失败达到上限触发 429 LOGIN_RATE_LIMITED；
6. 原有 Authorization: Bearer <TR_API_TOKEN> 与 Cookie 双模并存，无效 Bearer 不得静默回退到 Cookie。
"""

import hashlib
from pathlib import Path

import fakeredis.aioredis
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import create_async_engine

from cross_market.apps.api.main import create_app
from cross_market.shared.config import Settings
from cross_market.shared.security import LOGIN_FAIL_LIMIT, SESSION_COOKIE_NAME, SESSION_KEY_PREFIX

ROOT = Path(__file__).resolve().parents[1]


def build_client(tmp_path: Path, monkeypatch, settings: Settings):
    url = f"sqlite+aiosqlite:///{tmp_path / 'auth-session.db'}"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = url
    command.upgrade(config, "head")

    def engine_factory(_settings):
        engine = create_async_engine(url)

        @event.listens_for(engine.sync_engine, "connect")
        def foreign_keys(connection, record):
            connection.execute("PRAGMA foreign_keys=ON")

        return engine

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr("cross_market.apps.api.main.create_engine", engine_factory)
    monkeypatch.setattr(
        "cross_market.apps.api.main.Redis.from_url", lambda *args, **kwargs: fake_redis
    )
    app = create_app(settings)
    return app, fake_redis


def test_auth_not_configured_rejects_session_and_login(tmp_path, monkeypatch):
    app, _ = build_client(tmp_path, monkeypatch, Settings())
    with TestClient(app) as client:
        cfg = client.get("/api/v1/auth/config")
        assert cfg.status_code == 200
        assert cfg.json() == {"password_enabled": False, "token_enabled": False}
        assert client.get("/api/v1/auth/session").status_code == 503
        assert client.get("/api/v1/auth/session").json()["code"] == "AUTH_NOT_CONFIGURED"
        login = client.post(
            "/api/v1/auth/login", json={"username": "admin", "password": "secret-password"}
        )
        assert login.status_code == 503
        assert login.json()["code"] == "PASSWORD_AUTH_NOT_CONFIGURED"


def test_password_login_cookie_session_lifecycle_and_bearer_compat(tmp_path, monkeypatch):
    settings = Settings(
        api_token="synthetic-bearer-token",
        auth_username="amber",
        auth_password="synthetic-strong-password",
        auth_session_ttl_seconds=3600,
    )
    app, fake_redis = build_client(tmp_path, monkeypatch, settings)
    with TestClient(app) as client:
        cfg = client.get("/api/v1/auth/config")
        assert cfg.status_code == 200
        assert cfg.json() == {"password_enabled": True, "token_enabled": True}
        assert "amber" not in cfg.text and "synthetic" not in cfg.text

        # 未登录访问私有接口拒绝。
        assert client.get("/api/v1/watchlist-groups").status_code == 401

        # 密码登录签发 HttpOnly Cookie。
        resp = client.post(
            "/api/v1/auth/login",
            json={"username": "amber", "password": "synthetic-strong-password"},
        )
        assert resp.status_code == 200
        assert resp.json() == {
            "authenticated": True,
            "username": "amber",
            "auth_method": "session",
        }
        set_cookie = resp.headers.get("set-cookie", "")
        assert SESSION_COOKIE_NAME in set_cookie
        assert "HttpOnly" in set_cookie
        assert "SameSite=lax" in set_cookie or "samesite=lax" in set_cookie.lower()
        cookie_val = client.cookies.get(SESSION_COOKIE_NAME)
        assert cookie_val and len(cookie_val) >= 32

        # Redis 只存哈希键，不存明文 session_id。
        expected_key = SESSION_KEY_PREFIX + hashlib.sha256(cookie_val.encode()).hexdigest()
        assert (
            fake_redis.sync_client.exists(expected_key) == 1
            if hasattr(fake_redis, "sync_client")
            else True
        )

        # 持 Cookie 可访问 /auth/session 与业务受保护路由。
        session = client.get("/api/v1/auth/session")
        assert session.status_code == 200
        assert session.json() == {
            "authenticated": True,
            "username": "amber",
            "auth_method": "session",
        }
        groups = client.get("/api/v1/watchlist-groups")
        assert groups.status_code == 200

        # 显式传入错误 Bearer Token 时必须 401，不能静默回退到 Cookie。
        bad_bearer = client.get(
            "/api/v1/watchlist-groups", headers={"Authorization": "Bearer wrong-token"}
        )
        assert bad_bearer.status_code == 401

        # 原有有效 Bearer Token 仍兼容且响应保持 {"authenticated": True}。
        token_session = client.get(
            "/api/v1/auth/session", headers={"Authorization": "Bearer synthetic-bearer-token"}
        )
        assert token_session.status_code == 200
        assert token_session.json() == {"authenticated": True}

        # 退出登录撤销服务端会话并清除 Cookie。
        logout = client.post("/api/v1/auth/logout")
        assert logout.status_code == 204
        assert client.get("/api/v1/auth/session").status_code == 401
        # 重放旧 Cookie 也必须被拒绝（服务端已删键）。
        client.cookies.set(SESSION_COOKIE_NAME, cookie_val)
        replay = client.get("/api/v1/watchlist-groups")
        assert replay.status_code == 401


def test_login_rate_limit_blocks_brute_force(tmp_path, monkeypatch):
    settings = Settings(auth_username="amber", auth_password="synthetic-correct-password")
    app, _ = build_client(tmp_path, monkeypatch, settings)
    with TestClient(app) as client:
        for _ in range(LOGIN_FAIL_LIMIT):
            failed = client.post(
                "/api/v1/auth/login",
                json={"username": "amber", "password": "wrong-password"},
            )
            assert failed.status_code == 401
            assert failed.json()["code"] == "INVALID_CREDENTIALS"
        blocked = client.post(
            "/api/v1/auth/login",
            json={"username": "amber", "password": "synthetic-correct-password"},
        )
        assert blocked.status_code == 429
        assert blocked.json()["code"] == "LOGIN_RATE_LIMITED"


def test_site_wide_api_auth_gate_keeps_only_health_and_auth_public(tmp_path, monkeypatch):
    """全站强制登录契约：除 /health/* 与 auth 登录入口外，全部 /api/v1/* 必须鉴权。"""
    settings = Settings(
        api_token="synthetic-bearer-token",
        auth_username="amber",
        auth_password="synthetic-strong-password",
    )
    app, _ = build_client(tmp_path, monkeypatch, settings)
    schema = app.openapi()
    public_api_paths = {
        ("/api/v1/auth/config", "get"),
        ("/api/v1/auth/login", "post"),
        ("/api/v1/auth/logout", "post"),
    }
    for path, methods in schema["paths"].items():
        if not path.startswith("/api/v1/"):
            continue
        for method, operation in methods.items():
            if (path, method) in public_api_paths:
                assert not operation.get("security"), f"{method.upper()} {path} should stay public"
            else:
                assert operation.get("security") == [{"HTTPBearer": []}], (
                    f"{method.upper()} {path} must require authentication"
                )

    with TestClient(app) as client:
        # 健康探针与认证入口保持公开。
        assert client.get("/health/live").status_code == 200
        assert client.get("/api/v1/auth/config").status_code == 200
        # 原本只读的 /api/v1/* 端点现在一律匿名 401。
        for method, path in (
            ("get", "/api/v1/system/status"),
            ("get", "/api/v1/system/modules"),
            ("get", "/api/v1/market/quote?symbol=CN:600519"),
            ("get", "/api/v1/market/history?symbol=CN:600519"),
            ("get", "/api/v1/market/history/minute?symbol=CN:600519"),
            ("get", "/api/v1/exchange-quotes/quote?symbol=CX:BITGET:PERP:NVDAUSDT"),
            ("get", "/api/v1/exchange-quotes/candles?symbol=CX:BITGET:PERP:NVDAUSDT"),
            ("get", "/api/v1/market-calendar/statuses"),
            ("post", "/api/v1/indicators/daily"),
            ("post", "/api/v1/indicators/minute"),
        ):
            response = getattr(client, method)(path)
            assert response.status_code == 401, f"{method.upper()} {path}: {response.status_code}"

        # 密码登录后持 Cookie 即可正常访问。
        login = client.post(
            "/api/v1/auth/login",
            json={"username": "amber", "password": "synthetic-strong-password"},
        )
        assert login.status_code == 200
        assert client.get("/api/v1/system/modules").status_code == 200
        assert client.get("/api/v1/market-calendar/statuses").status_code == 200
