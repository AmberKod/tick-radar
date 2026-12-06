"""Finnhub 交易所时段接口的 HTTP 适配。

只做一件事：把 `/stock/market-status?exchange=US` 的原始响应取回来，原样交给
application 层去解释。**不在这里判断「盘前还是盘中」**——那个映射属于业务规则，
放在 application 才测得到，也才不会在换供应商时被埋在基础设施里。

返回值约定：拿不到就返回 `None`，绝不返回一个默认时段。默认值会让「不知道」
伪装成「常规时段」，而常规时段是会驱动告警的那一档。
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

LOGGER = logging.getLogger(__name__)

BASE_URL = "https://finnhub.io/api/v1"
MARKET_STATUS_PATH = "/stock/market-status"
# 供应商没有承诺过这个接口的稳定性，超时给短一点：拿不到就降级，不要拖慢报价。
TIMEOUT = httpx.Timeout(6.0, connect=2.0)


async def fetch_us_market_status(
    client: httpx.AsyncClient, token: str, *, exchange: str = "US"
) -> dict[str, Any] | None:
    """返回原始 JSON（含 isOpen / session / timezone / t），失败返回 None。"""
    if not token.strip():
        return None
    try:
        response = await client.get(
            f"{BASE_URL}{MARKET_STATUS_PATH}",
            params={"exchange": exchange, "token": token},
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        # 探针失败只影响时段标签，不影响报价本身，所以只记日志不抛。
        LOGGER.info("finnhub market-status 不可用：%s", type(exc).__name__)
        return None
    return payload if isinstance(payload, dict) else None
