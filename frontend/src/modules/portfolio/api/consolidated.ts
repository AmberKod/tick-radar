import { apiGet, apiPost, type RequestOptions } from '../../../shared/api/client'
import type { ConsolidatedCurrency, ConsolidatedValuationResponse, FxHistoryResponse, FxLatestResponse } from '../types/consolidated'

export const getConsolidatedValuation = (currency: ConsolidatedCurrency, options?: RequestOptions) => apiGet<ConsolidatedValuationResponse>(`/portfolio/valuation?base_currency=${currency}`, options)
export const getLatestFx = (options?: RequestOptions) => apiGet<FxLatestResponse>('/portfolio/fx/latest', options)
export const getFxHistory = (page: number, options?: RequestOptions) => apiGet<FxHistoryResponse>(`/portfolio/fx/history?page=${page}&page_size=20`, options)
export const refreshFx = (options?: RequestOptions) => apiPost<FxLatestResponse>('/portfolio/fx/refresh', undefined, { ...options, timeoutMs: 12000 })
