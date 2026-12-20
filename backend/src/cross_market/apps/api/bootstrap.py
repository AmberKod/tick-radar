from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from cross_market.modules.alerts.interfaces.router import router as alerts_router
from cross_market.modules.alerts.interfaces.schedules import router as schedules_router
from cross_market.modules.analytics.interfaces.router import router as analytics_router
from cross_market.modules.exchange_account.interfaces.router import (
    router as exchange_account_router,
)
from cross_market.modules.exchange_quotes.interfaces.router import (
    router as exchange_quotes_router,
)
from cross_market.modules.exchange_trends.interfaces.router import (
    router as exchange_trends_router,
)
from cross_market.modules.indicators.interfaces.profile_archive import (
    router as profile_archive_router,
)
from cross_market.modules.indicators.interfaces.profiles import router as profiles_router
from cross_market.modules.indicators.interfaces.router import router as indicators_router
from cross_market.modules.market_calendar.interfaces.router import router as calendar_router
from cross_market.modules.market_data.interfaces.events import router as market_events_router
from cross_market.modules.market_data.interfaces.router import router as market_router
from cross_market.modules.notifications.interfaces.channels_router import (
    router as notification_channels_router,
)
from cross_market.modules.notifications.interfaces.router import router as notifications_router
from cross_market.modules.portfolio.interfaces.as_of import router as as_of_router
from cross_market.modules.portfolio.interfaces.close_preview import router as close_preview_router
from cross_market.modules.portfolio.interfaces.consolidated import router as consolidated_router
from cross_market.modules.portfolio.interfaces.fx import router as fx_router
from cross_market.modules.portfolio.interfaces.router import router as portfolio_router
from cross_market.modules.portfolio.interfaces.snapshots import router as snapshots_router
from cross_market.modules.portfolio.interfaces.transfers import router as transfers_router
from cross_market.modules.portfolio.interfaces.valuation import router as valuation_router
from cross_market.modules.securities.interfaces.router import router as securities_router
from cross_market.modules.symbol_pools.interfaces.router import router as symbol_pools_router
from cross_market.modules.system.interfaces.router import router
from cross_market.modules.system.interfaces.settings import router as system_settings_router
from cross_market.modules.watchlist.interfaces.router import router as watchlist_router
from cross_market.shared.exceptions import BUSINESS_ERROR_RESPONSES, AppError
from cross_market.shared.security import (
    SESSION_COOKIE_NAME,
    check_login_rate_limit,
    clear_login_failures,
    create_session,
    delete_session,
    password_login_configured,
    record_login_failure,
    require_token,
    verify_credentials,
)

auth_router = APIRouter(prefix="/api/v1/auth", tags=["auth"], responses=BUSINESS_ERROR_RESPONSES)


class SessionStatus(BaseModel):
    authenticated: Literal[True] = True
    username: str | None = None
    auth_method: Literal["session", "token"] | None = None


class AuthConfigStatus(BaseModel):
    password_enabled: bool
    token_enabled: bool


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


@auth_router.get("/config", response_model=AuthConfigStatus)
async def auth_config(request: Request):
    """返回启用的登录方式，不含任何凭据或用户名，供前端决定默认表单。"""
    settings = request.app.state.settings
    return AuthConfigStatus(
        password_enabled=password_login_configured(settings),
        token_enabled=bool(settings.api_token.get_secret_value()),
    )


@auth_router.get(
    "/session",
    response_model=SessionStatus,
    response_model_exclude_none=True,
    dependencies=[Depends(require_token)],
)
async def auth_session(request: Request):
    method = getattr(request.state, "auth_method", None)
    username = getattr(request.state, "auth_username", None)
    # 兼容既有 Bearer Token 契约：token 认证时只返回 {"authenticated": True}。
    if method == "token":
        return SessionStatus(authenticated=True)
    return SessionStatus(authenticated=True, username=username, auth_method=method)


@auth_router.post("/login", response_model=SessionStatus)
async def auth_login(body: LoginRequest, request: Request, response: Response):
    settings = request.app.state.settings
    if not password_login_configured(settings):
        raise AppError(503, "PASSWORD_AUTH_NOT_CONFIGURED", "服务端尚未配置账号密码登录")
    redis = getattr(request.app.state, "redis", None)
    await check_login_rate_limit(redis, request)
    if not verify_credentials(settings, body.username, body.password):
        await record_login_failure(redis, request)
        raise AppError(401, "INVALID_CREDENTIALS", "账号或密码错误")

    await clear_login_failures(redis, request)
    old_cookie = request.cookies.get(SESSION_COOKIE_NAME)
    if old_cookie:
        await delete_session(redis, old_cookie)
    username = settings.auth_username.strip()
    ttl = settings.auth_session_ttl_seconds
    session_id = await create_session(redis, username, ttl)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_id,
        max_age=ttl,
        httponly=True,
        samesite="lax",
        secure=settings.auth_cookie_secure,
        path="/",
    )
    return SessionStatus(authenticated=True, username=username, auth_method="session")


@auth_router.post("/logout", status_code=204)
async def auth_logout(request: Request, response: Response):
    redis = getattr(request.app.state, "redis", None)
    cookie = request.cookies.get(SESSION_COOKIE_NAME)
    await delete_session(redis, cookie)
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=request.app.state.settings.auth_cookie_secure,
    )
    return Response(status_code=204, headers=response.headers)


def register_modules(app):
    app.include_router(router)
    app.include_router(system_settings_router)
    app.include_router(auth_router)
    app.include_router(securities_router)
    app.include_router(watchlist_router)
    app.include_router(market_router)
    app.include_router(exchange_quotes_router)
    app.include_router(exchange_account_router)
    app.include_router(exchange_trends_router)
    app.include_router(market_events_router)
    app.include_router(calendar_router)
    app.include_router(indicators_router)
    app.include_router(profiles_router)
    app.include_router(profile_archive_router)
    app.include_router(portfolio_router)
    app.include_router(as_of_router)
    app.include_router(close_preview_router)
    app.include_router(consolidated_router)
    app.include_router(snapshots_router)
    app.include_router(fx_router)
    app.include_router(transfers_router)
    app.include_router(valuation_router)
    app.include_router(alerts_router)
    app.include_router(schedules_router)
    app.include_router(notifications_router)
    app.include_router(symbol_pools_router)
    app.include_router(notification_channels_router)
    app.include_router(analytics_router)
