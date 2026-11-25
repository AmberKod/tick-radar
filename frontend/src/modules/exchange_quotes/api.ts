/** 币股独立报价域的 HTTP 入口。
 *
 * GET 只读（无需 Token），强制刷新沿用「鉴权 POST」约定；不调用 /market/* 任何端点。
 */
import { apiGet, apiPost, type RequestOptions } from '../../shared/api/client'
import type {
  ExchangeCandleRequest,
  ExchangeCandlesResponse,
  ExchangeQuoteDTO,
  ExchangeQuotesResponse,
} from './types'

const REQUEST_TIMEOUT_MS = 20_000

export const getExchangeQuote = (symbol: string, options?: RequestOptions) =>
  apiGet<ExchangeQuoteDTO>(`/exchange-quotes/quote?${new URLSearchParams({ symbol })}`, { timeoutMs: REQUEST_TIMEOUT_MS, ...options })

export const getExchangeQuotes = (symbols: string[], options?: RequestOptions) =>
  apiGet<ExchangeQuotesResponse>(`/exchange-quotes/quotes?${new URLSearchParams({ symbols: symbols.join(',') })}`, { timeoutMs: REQUEST_TIMEOUT_MS, ...options })

export const refreshExchangeQuotes = (symbols: string[], options?: RequestOptions) =>
  apiPost<ExchangeQuotesResponse>('/exchange-quotes/refresh', { symbols }, { timeoutMs: REQUEST_TIMEOUT_MS, ...options })

/** K 线为按需只读快照；同参数 30 秒内由后端独立缓存复用。 */
export const getExchangeCandles = (
  symbol: string,
  interval: string,
  limit: number,
  options?: RequestOptions,
) =>
  apiGet<ExchangeCandlesResponse>(
    `/exchange-quotes/candles?${new URLSearchParams({ symbol, interval, limit: String(limit) })}`,
    { timeoutMs: REQUEST_TIMEOUT_MS, ...options },
  )

/** 强制重取 K 线与报价刷新一致：必须走鉴权 POST。 */
export const refreshExchangeCandles = (body: ExchangeCandleRequest, options?: RequestOptions) =>
  apiPost<ExchangeCandlesResponse>('/exchange-quotes/candles/refresh', body, {
    timeoutMs: REQUEST_TIMEOUT_MS,
    ...options,
  })
