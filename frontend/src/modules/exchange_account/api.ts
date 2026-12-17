/** Bitget 合约账户只读持仓的 HTTP 入口。
 *
 * 私有账户数据，全部端点要求已登录会话；只读 GET 与显式刷新 POST，不含交易接口。
 */
import { apiGet, apiPost, type RequestOptions } from '../../shared/api/client'
import type { ExchangePositionsResponse } from './types'

const REQUEST_TIMEOUT_MS = 35_000

export const getBitgetPositions = (options?: RequestOptions) =>
  apiGet<ExchangePositionsResponse>('/exchange-accounts/bitget/positions', {
    timeoutMs: REQUEST_TIMEOUT_MS,
    ...options,
  })

export const refreshBitgetPositions = (options?: RequestOptions) =>
  apiPost<ExchangePositionsResponse>('/exchange-accounts/bitget/positions/refresh', undefined, {
    timeoutMs: REQUEST_TIMEOUT_MS,
    ...options,
  })
