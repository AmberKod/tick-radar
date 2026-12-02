import { apiGet, apiPost, type RequestOptions } from '../../../shared/api/client'
import type { CapabilitiesResponse, MinuteHistoryResponse, MinuteIndicatorsResponse, DailyIndicatorsResponse, IndicatorExtraParameters, IndicatorParameters, Group, HistoryAdjustment, HistoryResponse, Item, MarketCalendarStatuses, QuoteDTO, QuoteList, SecurityFromQuote, SecurityFromQuoteInput, SourcesHealthResponse, SparklineResponse } from '../types'
export const getHistory = (symbol: string, limit: number, adjustment: HistoryAdjustment, options?: RequestOptions) => apiGet<HistoryResponse>(`/market/history?${new URLSearchParams({ symbol, limit: String(limit), adjustment })}`, { timeoutMs: 15_000, ...options })
// extras 省略时请求体与原先完全一致，后端不计算 RSI/BOLL。
export const getIndicators = (symbol: string, limit: number, adjustment: HistoryAdjustment, parameters: IndicatorParameters, options?: RequestOptions, extras?: IndicatorExtraParameters | null) => apiPost<DailyIndicatorsResponse>('/indicators/daily', { symbol, limit, adjustment, parameters, ...(extras ? { extras } : {}) }, { timeoutMs: 15_000, ...options })
export const getMinuteHistory = (symbol: string, limit: number, options?: RequestOptions) => apiGet<MinuteHistoryResponse>(`/market/history/minute?${new URLSearchParams({ symbol, limit: String(limit) })}`, { timeoutMs: 15_000, ...options })
export const getMinuteIndicators = (symbol: string, limit: number, parameters: IndicatorParameters, options?: RequestOptions, extras?: IndicatorExtraParameters | null) => apiPost<MinuteIndicatorsResponse>('/indicators/minute', { symbol, limit, parameters, ...(extras ? { extras } : {}) }, { timeoutMs: 15_000, ...options })
export const getCalendarStatuses = (options?: RequestOptions) => apiGet<MarketCalendarStatuses>('/market-calendar/statuses', options)
export const getQuote = (symbol: string, options?: RequestOptions) => apiGet<QuoteDTO>(`/market/quote?${new URLSearchParams({ symbol })}`, options)
export const getQuotes = (symbols: string[], options?: RequestOptions) => apiGet<QuoteList>(`/market/quotes?${new URLSearchParams({ symbols: symbols.join(',') })}`, options)
export const refreshQuotes = (symbols: string[]) => apiPost<QuoteList>('/market/refresh', { symbols })
export const getSourcesHealth = (options?: RequestOptions) => apiGet<SourcesHealthResponse>('/market/sources/health', options)
// 只读能力矩阵：只从配置与进程内熔断快照推导，不触发任何上游请求。
export const getCapabilities = (options?: RequestOptions) => apiGet<CapabilitiesResponse>('/market/capabilities', options)
// 批量近 N 日收盘：≤20 标的，用于看板行内迷你走势，命中后端 5 分钟缓存。
export const getSparklines = (symbols: string[], points = 20, options?: RequestOptions) => apiPost<SparklineResponse>('/market/sparklines', { symbols, points }, { timeoutMs: 20_000, ...options })
export const getGroups = (options?: RequestOptions) => apiGet<{ groups: Group[] }>('/watchlist-groups', options)
export const getItems = (groupId: string, options?: RequestOptions) => apiGet<{ items: Item[] }>(`/watchlists?${new URLSearchParams({ group_id: groupId })}`, options)
export const createGroup = (name: string) => apiPost<Group>('/watchlist-groups', { name })
export const createSecurityFromQuote = (body: SecurityFromQuoteInput) => apiPost<SecurityFromQuote>('/securities/from-quote', body)
export const addItem = (group_id: string, security_id: string) => apiPost<Item>('/watchlists', { group_id, security_id })
