/** Bitget 合约趋势与候选池 HTTP 入口；沿用加密观察域「GET 只读、POST 鉴权写入」约定。 */
import { apiDelete, apiGet, apiPost, type RequestOptions } from '../../shared/api/client'
import type {
  ExchangeTrendCandidate,
  ExchangeTrendCandidatesResponse,
  ExchangeTrendsResponse,
} from './types'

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

export const getExchangeTrendCandidates = (options?: RequestOptions) =>
  apiGet<ExchangeTrendCandidatesResponse>('/exchange-trends/bitget/candidates', {
    timeoutMs: REQUEST_TIMEOUT_MS,
    ...options,
  })

export const addExchangeTrendCandidate = (symbol: string, options?: RequestOptions) =>
  apiPost<ExchangeTrendCandidate>(
    '/exchange-trends/bitget/candidates',
    { symbol },
    { timeoutMs: REQUEST_TIMEOUT_MS, ...options },
  )

export const removeExchangeTrendCandidate = (symbol: string, options?: RequestOptions) =>
  apiDelete<void>(`/exchange-trends/bitget/candidates/${encodeURIComponent(symbol)}`, {
    timeoutMs: REQUEST_TIMEOUT_MS,
    ...options,
  })
