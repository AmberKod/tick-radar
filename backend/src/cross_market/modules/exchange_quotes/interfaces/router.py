"""加密平台股票类标的的独立只读端点。

与 `/api/v1/market/*` 完全分离：CX 标的请求现有行情端点会被现有 symbol 校验以
422 拒绝，必须走本端点。强制刷新沿用「GET 只读、鉴权 POST」的既有约定。
"""

from fastapi import APIRouter, Depends, Query, Request

from cross_market.modules.exchange_quotes.application.schemas import (
    ExchangeQuoteDTO,
    ExchangeQuoteRequest,
    ExchangeQuotesResponse,
)
from cross_market.shared.exceptions import AppError
from cross_market.shared.security import require_token

router = APIRouter(prefix="/api/v1/exchange-quotes", tags=["exchange-quotes"])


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
