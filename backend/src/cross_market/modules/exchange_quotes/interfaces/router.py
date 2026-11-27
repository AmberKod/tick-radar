"""加密平台股票类标的的独立只读端点。

与 `/api/v1/market/*` 完全分离：CX 标的请求现有行情端点会被现有 symbol 校验以
422 拒绝，必须走本端点。强制刷新沿用「GET 只读、鉴权 POST」的既有约定。
"""

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from cross_market.modules.exchange_quotes.application.candle_schemas import (
    ExchangeCandlesResponse,
)
from cross_market.modules.exchange_quotes.application.schemas import (
    ExchangeQuoteDTO,
    ExchangeQuoteRequest,
    ExchangeQuotesResponse,
)
from cross_market.shared.exceptions import BUSINESS_ERROR_RESPONSES, AppError
from cross_market.shared.security import require_token

router = APIRouter(
    prefix="/api/v1/exchange-quotes",
    tags=["exchange-quotes"],
    dependencies=[Depends(require_token)],
    responses=BUSINESS_ERROR_RESPONSES,
)


async def lookup(request: Request, symbols: list[str], refresh: bool):
    if refresh and request.method == "GET":
        raise AppError(422, "REFRESH_REQUIRES_POST", "强制刷新请使用鉴权POST接口")
    try:
        return await request.app.state.exchange_quote_service.get_quotes(symbols, refresh=refresh)
    except ValueError as exc:
        raise AppError(
            422,
            "INVALID_EXCHANGE_SYMBOLS",
            "加密平台标的代码或数量无效；CX 标的请使用本端点",
        ) from exc


@router.get("/quote", response_model=ExchangeQuoteDTO)
async def quote(
    request: Request,
    symbol: str = Query(max_length=64),
    refresh: bool = False,
):
    response = await lookup(request, [symbol], refresh)
    return response.quotes[0]


@router.get("/quotes", response_model=ExchangeQuotesResponse)
async def quotes(
    request: Request,
    symbols: str = Query(max_length=1400),
    refresh: bool = False,
):
    return await lookup(request, symbols.split(","), refresh)


@router.post(
    "/refresh",
    response_model=ExchangeQuotesResponse,
    dependencies=[Depends(require_token)],
)
async def refresh_quotes(request: Request, body: ExchangeQuoteRequest):
    return await lookup(request, body.symbols, True)


class ExchangeCandleRequest(BaseModel):
    """强制重取 K 线；与报价刷新一样必须走鉴权 POST。"""

    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(max_length=64)
    interval: str = "1m"
    limit: int = 120


async def lookup_candles(request: Request, symbol: str, interval: str, limit: int, refresh: bool):
    try:
        return await request.app.state.exchange_candle_service.get_candles(
            symbol, interval, limit, refresh=refresh
        )
    except ValueError as exc:
        raise AppError(
            422,
            "INVALID_EXCHANGE_CANDLES",
            "加密平台 K 线标的代码、周期或根数无效；CX 标的请使用本端点",
        ) from exc


@router.get("/candles", response_model=ExchangeCandlesResponse)
async def candles(
    request: Request,
    symbol: str = Query(max_length=64),
    interval: str = Query(default="1m"),
    limit: int = Query(default=120, ge=1, le=200),
):
    """按需只读 K 线快照，匿名可访问；30 秒内同参数复用独立缓存。"""
    return await lookup_candles(request, symbol, interval, limit, False)


@router.post(
    "/candles/refresh",
    response_model=ExchangeCandlesResponse,
    dependencies=[Depends(require_token)],
)
async def refresh_candles(request: Request, body: ExchangeCandleRequest):
    return await lookup_candles(request, body.symbol, body.interval, body.limit, True)
