/** Bitget 全量合约趋势 HTTP 入口；沿用加密观察域「GET 只读、POST 鉴权刷新」约定。 */
import { apiGet, apiPost, type RequestOptions } from '../../shared/api/client'
import type { ExchangeTrendsResponse } from './types'

const REQUEST_TIMEOUT_MS = 35_000

export const getExchangeTrends = (options?: RequestOptions) =>
  apiGet<ExchangeTrendsResponse>('/exchange-trends/bitget/contracts', {
    timeoutMs: REQUEST_TIMEOUT_MS,
    ...options,
  })

export const refreshExchangeTrends = (options?: RequestOptions) =>
  apiPost<ExchangeTrendsResponse>('/exchange-trends/bitget/contracts/refresh', undefined, {
    timeoutMs: REQUEST_TIMEOUT_MS,
    ...options,
  })
