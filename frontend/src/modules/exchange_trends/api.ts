/** Bitget / 币安合约趋势与候选池 HTTP 入口；沿用加密观察域「GET 只读、POST 鉴权写入」约定。 */
import { apiDelete, apiGet, apiPost, type RequestOptions } from '../../shared/api/client'
import type {
  ExchangeTrendCandidate,
  ExchangeTrendCandidatesResponse,
  ExchangeTrendVenue,
  ExchangeTrendsResponse,
} from './types'

const REQUEST_TIMEOUT_MS = 35_000
const venueBase = (venue: ExchangeTrendVenue) => `/exchange-trends/${venue.toLowerCase()}`

export const getExchangeTrends = (venue: ExchangeTrendVenue, options?: RequestOptions) =>
  apiGet<ExchangeTrendsResponse>(`${venueBase(venue)}/contracts`, {
    timeoutMs: REQUEST_TIMEOUT_MS,
    ...options,
  })

export const refreshExchangeTrends = (venue: ExchangeTrendVenue, options?: RequestOptions) =>
  apiPost<ExchangeTrendsResponse>(`${venueBase(venue)}/contracts/refresh`, undefined, {
    timeoutMs: REQUEST_TIMEOUT_MS,
    ...options,
  })

export const getExchangeTrendCandidates = (venue: ExchangeTrendVenue, options?: RequestOptions) =>
  apiGet<ExchangeTrendCandidatesResponse>(`${venueBase(venue)}/candidates`, {
    timeoutMs: REQUEST_TIMEOUT_MS,
    ...options,
  })

export const addExchangeTrendCandidate = (
  venue: ExchangeTrendVenue,
  symbol: string,
  options?: RequestOptions,
) =>
  apiPost<ExchangeTrendCandidate>(
    `${venueBase(venue)}/candidates`,
    { symbol },
    { timeoutMs: REQUEST_TIMEOUT_MS, ...options },
  )

export const removeExchangeTrendCandidate = (
  venue: ExchangeTrendVenue,
  symbol: string,
  options?: RequestOptions,
) =>
  apiDelete<void>(`${venueBase(venue)}/candidates/${encodeURIComponent(symbol)}`, {
    timeoutMs: REQUEST_TIMEOUT_MS,
    ...options,
  })
