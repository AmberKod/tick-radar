from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from cross_market.modules.market_data.application.capabilities_schemas import (
    CapabilitiesResponse,
)
from cross_market.modules.market_data.application.history_schemas import HistoryResponse
from cross_market.modules.market_data.application.minute_schemas import MinuteHistoryResponse
from cross_market.modules.market_data.application.schemas import (
    QuoteDTO,
    QuotesResponse,
    RefreshRequest,
    SourcesHealthResponse,
)
from cross_market.modules.market_data.application.sparkline_schemas import (
    SparklineRequest,
    SparklineResponse,
)
from cross_market.shared.exceptions import BUSINESS_ERROR_RESPONSES, AppError
from cross_market.shared.security import require_token

router = APIRouter(
    prefix="/api/v1/market",
    tags=["market"],
    dependencies=[Depends(require_token)],
    responses=BUSINESS_ERROR_RESPONSES,
)


async def lookup(request: Request, symbols: list[str], refresh: bool):
    if refresh and request.method == "GET":
        raise AppError(422, "REFRESH_REQUIRES_POST", "强制刷新请使用鉴权POST接口")
    try:
        return await request.app.state.quote_service.get_quotes(symbols, refresh=refresh)
    except ValueError as exc:
        raise AppError(422, "INVALID_SYMBOLS", "证券代码或数量无效") from exc


@router.get("/history", response_model=HistoryResponse)
async def history(
    request: Request,
    symbol: str,
    limit: int = 120,
    adjustment: str = "raw",
    end: Annotated[date | None, Query()] = None,
):
    try:
        if len(symbol) > 40:
            raise ValueError("历史请求参数过长")
        service = request.app.state.history_service
        if end is None:
            return await service.get_history(symbol, limit, adjustment)
        if request.query_params.getlist("end") != [end.isoformat()]:
            raise ValueError("历史截止日期必须是单个 YYYY-MM-DD 日期")
        return await service.get_history(symbol, limit, adjustment, end=end)
    except ValueError as exc:
        raise AppError(422, "INVALID_HISTORY_REQUEST", "历史日线请求参数无效") from exc


@router.get("/history/minute", response_model=MinuteHistoryResponse)
async def minute_history(
    request: Request,
    symbol: str = Query(min_length=1, max_length=40),
    limit: int = Query(default=120, ge=1, le=320),
):
    try:
        if set(request.query_params) - {"symbol", "limit"}:
            raise ValueError("分钟历史不接受额外参数")
        return await request.app.state.minute_history_service.get_history(symbol, limit)
    except ValueError as exc:
        raise AppError(422, "INVALID_MINUTE_HISTORY_REQUEST", "分钟历史请求参数无效") from exc


@router.get("/quote", response_model=QuoteDTO)
async def quote(request: Request, symbol: str = Query(max_length=40), refresh: bool = False):
    response = await lookup(request, [symbol], refresh)
    return response.quotes[0]


@router.get("/quotes", response_model=QuotesResponse)
async def quotes(request: Request, symbols: str = Query(max_length=2049), refresh: bool = False):
    return await lookup(request, symbols.split(","), refresh)


@router.post("/refresh", response_model=QuotesResponse, dependencies=[Depends(require_token)])
async def refresh_quotes(request: Request, body: RefreshRequest):
    return await lookup(request, body.symbols, True)


@router.get("/sources/health", response_model=SourcesHealthResponse)
async def sources_health(request: Request):
    return request.app.state.quote_service.sources_health()


@router.get("/capabilities", response_model=CapabilitiesResponse)
async def capabilities(request: Request):
    return request.app.state.quote_service.capabilities()


@router.post("/sparklines", response_model=SparklineResponse)
async def sparklines(request: Request, body: SparklineRequest):
    try:
        return await request.app.state.sparkline_service.get(body.symbols, body.points)
    except ValueError as exc:
        raise AppError(422, "INVALID_SPARKLINE_REQUEST", "近 N 日走势请求参数无效") from exc
