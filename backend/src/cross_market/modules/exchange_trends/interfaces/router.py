"""Bitget 全量 USDT 永续合约趋势只读端点。

公开行情数据，但沿用加密观察域端点鉴权约定：GET 只读、POST 强制刷新。
"""

from fastapi import APIRouter, Depends, Request

from cross_market.modules.exchange_trends.application.schemas import (
    ExchangeTrendsResponse,
)
from cross_market.shared.exceptions import BUSINESS_ERROR_RESPONSES
from cross_market.shared.security import require_token

router = APIRouter(
    prefix="/api/v1/exchange-trends",
    tags=["exchange-trends"],
    dependencies=[Depends(require_token)],
    responses=BUSINESS_ERROR_RESPONSES,
)


@router.get("/bitget/contracts", response_model=ExchangeTrendsResponse)
async def bitget_contract_trends(request: Request):
    """读取最近一次全量合约趋势快照；缓存过期时按需刷新一次全量 ticker。"""
    return await request.app.state.exchange_trends_service.get_trends(refresh=False)


@router.post("/bitget/contracts/refresh", response_model=ExchangeTrendsResponse)
async def refresh_bitget_contract_trends(request: Request):
    """显式强制刷新全量合约趋势；失败时保留旧快照并降级 STALE。"""
    return await request.app.state.exchange_trends_service.get_trends(refresh=True)
