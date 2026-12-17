"""Bitget 合约账户只读持仓端点。

私有账户数据，全部端点强制鉴权；仅提供读取与显式刷新，不存在任何交易/划转接口。
沿用「GET 只读、POST 强制刷新」约定。
"""

from fastapi import APIRouter, Depends, Request

from cross_market.modules.exchange_account.application.schemas import (
    ExchangePositionsResponse,
)
from cross_market.shared.exceptions import BUSINESS_ERROR_RESPONSES
from cross_market.shared.security import require_token

router = APIRouter(
    prefix="/api/v1/exchange-accounts",
    tags=["exchange-accounts"],
    dependencies=[Depends(require_token)],
    responses=BUSINESS_ERROR_RESPONSES,
)


@router.get("/bitget/positions", response_model=ExchangePositionsResponse)
async def bitget_positions(request: Request):
    """读取最近一次 Bitget USDT 永续持仓快照；缓存过期时按需刷新。"""
    return await request.app.state.exchange_account_service.get_positions(refresh=False)


@router.post("/bitget/positions/refresh", response_model=ExchangePositionsResponse)
async def refresh_bitget_positions(request: Request):
    """显式强制刷新持仓与账户摘要；失败时保留旧快照并降级 STALE。"""
    return await request.app.state.exchange_account_service.get_positions(refresh=True)
