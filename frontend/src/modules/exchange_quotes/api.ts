/** 币股独立报价域的 HTTP 入口。
 *
 * GET 只读（无需 Token），强制刷新沿用「鉴权 POST」约定；不调用 /market/* 任何端点。
 */
import { apiGet, apiPost, type RequestOptions } from '../../shared/api/client'
import type { ExchangeQuoteDTO, ExchangeQuotesResponse } from './types'

const REQUEST_TIMEOUT_MS = 20_000

export const getExchangeQuote = (symbol: string, options?: RequestOptions) =>
  apiGet<ExchangeQuoteDTO>(`/exchange-quotes/quote?${new URLSearchParams({ symbol })}`, { timeoutMs: REQUEST_TIMEOUT_MS, ...options })

export const getExchangeQuotes = (symbols: string[], options?: RequestOptions) =>
  apiGet<ExchangeQuotesResponse>(`/exchange-quotes/quotes?${new URLSearchParams({ symbols: symbols.join(',') })}`, { timeoutMs: REQUEST_TIMEOUT_MS, ...options })

export const refreshExchangeQuotes = (symbols: string[], options?: RequestOptions) =>
  apiPost<ExchangeQuotesResponse>('/exchange-quotes/refresh', { symbols }, { timeoutMs: REQUEST_TIMEOUT_MS, ...options })
