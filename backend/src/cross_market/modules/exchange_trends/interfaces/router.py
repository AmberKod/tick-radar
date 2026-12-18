"""Bitget / 币安全量 USDT 永续合约趋势与候选池端点。

公开行情数据，但沿用加密观察域端点鉴权约定：GET 只读、POST 强制刷新/写入、DELETE 移除。
候选池为登录用户手工维护的观察名单，按交易所分开持久化到数据库。
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response

from cross_market.modules.exchange_trends.application import candidates as candidate_service
from cross_market.modules.exchange_trends.application.schemas import (
    ExchangeTrendCandidateCreate,
    ExchangeTrendCandidateDTO,
    ExchangeTrendCandidatesResponse,
    ExchangeTrendsResponse,
)
from cross_market.shared.database import get_session
from cross_market.shared.exceptions import BUSINESS_ERROR_RESPONSES
from cross_market.shared.security import require_token

router = APIRouter(
    prefix="/api/v1/exchange-trends",
    tags=["exchange-trends"],
    dependencies=[Depends(require_token)],
    responses=BUSINESS_ERROR_RESPONSES,
)
Session = Annotated[Any, Depends(get_session, scope="function")]


def _trends_service(request: Request, venue: str):
    if venue == "BINANCE":
        return request.app.state.exchange_trends_binance_service
    return request.app.state.exchange_trends_service


@router.get("/bitget/contracts", response_model=ExchangeTrendsResponse)
async def bitget_contract_trends(request: Request):
    """读取最近一次 Bitget 全量合约趋势快照；缓存过期时按需刷新一次全量 ticker。"""
    return await request.app.state.exchange_trends_service.get_trends(refresh=False)


@router.post("/bitget/contracts/refresh", response_model=ExchangeTrendsResponse)
async def refresh_bitget_contract_trends(request: Request):
    """显式强制刷新 Bitget 全量合约趋势；失败时保留旧快照并降级 STALE。"""
    return await request.app.state.exchange_trends_service.get_trends(refresh=True)


@router.get("/bitget/candidates", response_model=ExchangeTrendCandidatesResponse)
async def list_bitget_candidates(session: Session):
    """读取已保存的 Bitget 候选合约名单。"""
    return await candidate_service.list_candidates(session, "BITGET")


@router.post("/bitget/candidates", response_model=ExchangeTrendCandidateDTO, status_code=201)
async def add_bitget_candidate(
    body: ExchangeTrendCandidateCreate, request: Request, session: Session, response: Response
):
    """把 Bitget 全量快照中的合约加入候选池；已存在时幂等返回 200。"""
    known = await request.app.state.exchange_trends_service.known_symbols()
    dto, created = await candidate_service.add_candidate(session, body.symbol, known, "BITGET")
    if not created:
        response.status_code = 200
    return dto


@router.delete("/bitget/candidates/{symbol}", status_code=204)
async def remove_bitget_candidate(symbol: str, session: Session):
    """从 Bitget 候选池移除合约。"""
    await candidate_service.remove_candidate(session, symbol, "BITGET")
    return Response(status_code=204)


@router.get("/binance/contracts", response_model=ExchangeTrendsResponse)
async def binance_contract_trends(request: Request):
    """读取最近一次币安全量合约趋势快照；缓存过期时按需刷新一次全量 ticker。"""
    return await _trends_service(request, "BINANCE").get_trends(refresh=False)


@router.post("/binance/contracts/refresh", response_model=ExchangeTrendsResponse)
async def refresh_binance_contract_trends(request: Request):
    """显式强制刷新币安全量合约趋势；失败时保留旧快照并降级 STALE。"""
    return await _trends_service(request, "BINANCE").get_trends(refresh=True)


@router.get("/binance/candidates", response_model=ExchangeTrendCandidatesResponse)
async def list_binance_candidates(session: Session):
    """读取已保存的币安候选合约名单。"""
    return await candidate_service.list_candidates(session, "BINANCE")


@router.post("/binance/candidates", response_model=ExchangeTrendCandidateDTO, status_code=201)
async def add_binance_candidate(
    body: ExchangeTrendCandidateCreate, request: Request, session: Session, response: Response
):
    """把币安全量快照中的合约加入候选池；已存在时幂等返回 200。"""
    known = await _trends_service(request, "BINANCE").known_symbols()
    dto, created = await candidate_service.add_candidate(session, body.symbol, known, "BINANCE")
    if not created:
        response.status_code = 200
    return dto


@router.delete("/binance/candidates/{symbol}", status_code=204)
async def remove_binance_candidate(symbol: str, session: Session):
    """从币安候选池移除合约。"""
    await candidate_service.remove_candidate(session, symbol, "BINANCE")
    return Response(status_code=204)
