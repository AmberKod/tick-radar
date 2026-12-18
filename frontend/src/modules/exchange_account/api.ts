/** Bitget / 币安合约账户只读持仓的 HTTP 入口。
 *
 * 私有账户数据，全部端点要求已登录会话；只读 GET 与显式刷新 POST，不含交易接口。
 */
import { apiGet, apiPost, type RequestOptions } from '../../shared/api/client'
import type { ExchangePositionsResponse, ExchangeVenue } from './types'

const REQUEST_TIMEOUT_MS = 35_000

const venuePath = (venue: ExchangeVenue) => `/exchange-accounts/${venue.toLowerCase()}/positions`

export const getBitgetPositions = (options?: RequestOptions) =>
  apiGet<ExchangePositionsResponse>(venuePath('BITGET'), {
    timeoutMs: REQUEST_TIMEOUT_MS,
    ...options,
  })

export const refreshBitgetPositions = (options?: RequestOptions) =>
  apiPost<ExchangePositionsResponse>(`${venuePath('BITGET')}/refresh`, undefined, {
    timeoutMs: REQUEST_TIMEOUT_MS,
    ...options,
  })

export const getBinancePositions = (options?: RequestOptions) =>
  apiGet<ExchangePositionsResponse>(venuePath('BINANCE'), {
    timeoutMs: REQUEST_TIMEOUT_MS,
    ...options,
  })

export const refreshBinancePositions = (options?: RequestOptions) =>
  apiPost<ExchangePositionsResponse>(`${venuePath('BINANCE')}/refresh`, undefined, {
    timeoutMs: REQUEST_TIMEOUT_MS,
    ...options,
  })

export const getPositions = (venue: ExchangeVenue, options?: RequestOptions) =>
  venue === 'BINANCE' ? getBinancePositions(options) : getBitgetPositions(options)

export const refreshPositions = (venue: ExchangeVenue, options?: RequestOptions) =>
  venue === 'BINANCE' ? refreshBinancePositions(options) : refreshBitgetPositions(options)
