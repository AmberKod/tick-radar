import { apiGet, apiPost, type RequestOptions } from '../../../shared/api/client'
import type { ConsolidatedCurrency, ConsolidatedValuationResponse } from '../../portfolio/types/consolidated'
import type { Group, Item } from '../../watchlist/types'
import type { AlertEventPage, AlertRuleList } from '../../alerts/types'
import type { ScheduleList } from '../../alerts/types/schedules'
import type { NotificationInboxPage } from '../../notifications/types'

export interface DashboardCalendarItem {
  exchange: string
  state: string
  next_open?: string | null
  next_close?: string | null
  is_early_close?: boolean
}

export interface DashboardCalendarResponse {
  checked_at: string
  statuses: DashboardCalendarItem[]
}

export interface DashboardQuoteItem {
  symbol: string
  name?: string | null
  market: 'CN' | 'HK' | 'US'
  currency: string
  price?: string | null
  prev_close?: string | null
  change?: string | null
  change_percent?: string | null
  source: string
  quality_status: string
  delay_status?: string
  error?: { code?: string; message?: string } | null
}

export interface DashboardQuotesResponse {
  quotes: DashboardQuoteItem[]
  checked_at: string
}

export interface StarterSecurity {
  symbol: string
  name: string
  market: 'CN' | 'HK' | 'US'
  exchange: 'SSE' | 'SZSE' | 'BSE' | 'HKEX' | 'NYSE' | 'NASDAQ' | 'AMEX'
  security_type: 'STOCK' | 'ETF' | 'ADR'
  note: string
}

export const STARTER_STOCKS: StarterSecurity[] = [
  { symbol: 'CN:600519', name: '贵州茅台', market: 'CN', exchange: 'SSE', security_type: 'STOCK', note: 'A股核心消费龙头' },
  { symbol: 'CN:588000', name: '科创50ETF', market: 'CN', exchange: 'SSE', security_type: 'ETF', note: 'A股科创板宽基' },
  { symbol: 'HK:00700', name: '腾讯控股', market: 'HK', exchange: 'HKEX', security_type: 'STOCK', note: '港股核心互联网' },
  { symbol: 'US:AAPL', name: 'Apple Inc.', market: 'US', exchange: 'NASDAQ', security_type: 'STOCK', note: '美股科技龙头' },
  { symbol: 'US:NVDA', name: 'NVIDIA Corp.', market: 'US', exchange: 'NASDAQ', security_type: 'STOCK', note: '美股 AI 算力核心' },
  { symbol: 'US:AMD', name: 'AMD', market: 'US', exchange: 'NASDAQ', security_type: 'STOCK', note: '美股半导体观察' },
]

export const getDashboardCalendar = (options?: RequestOptions) =>
  apiGet<DashboardCalendarResponse>('/market-calendar/statuses', options)

export const getDashboardValuation = (currency: ConsolidatedCurrency, options?: RequestOptions) =>
  apiGet<ConsolidatedValuationResponse>(`/portfolio/valuation?base_currency=${currency}`, options)

export const getDashboardGroups = (options?: RequestOptions) =>
  apiGet<{ groups: Group[] }>('/watchlist-groups', options)

export const getDashboardGroupItems = (groupId: string, options?: RequestOptions) =>
  apiGet<{ items: Item[] }>(`/watchlists?group_id=${encodeURIComponent(groupId)}`, options)

export const getDashboardQuotes = (symbols: string[], options?: RequestOptions) =>
  apiGet<DashboardQuotesResponse>(`/market/quotes?symbols=${encodeURIComponent(symbols.join(','))}`, { timeoutMs: 12000, ...options })

export const getDashboardRules = (options?: RequestOptions) =>
  apiGet<AlertRuleList>('/alerts/rules', options)

export const getDashboardEvents = (options?: RequestOptions) =>
  apiGet<AlertEventPage>('/alerts/events?page=1&page_size=6', options)

export const getDashboardSchedules = (options?: RequestOptions) =>
  apiGet<ScheduleList>('/alerts/schedules', options)

export const getDashboardInbox = (options?: RequestOptions) =>
  apiGet<NotificationInboxPage>('/notifications/inbox?page=1&page_size=5&unread_only=false', options)

export const createStarterGroup = (name: string, options?: RequestOptions) =>
  apiPost<Group>('/watchlist-groups', { name }, options)

export const registerStarterSecurity = (item: StarterSecurity, options?: RequestOptions) =>
  apiPost<{ id: string; symbol: string }>('/securities/from-quote', {
    symbol: item.symbol,
    exchange: item.exchange,
    security_type: item.security_type,
  }, { timeoutMs: 12000, ...options })

export const addStarterWatchlistItem = (groupId: string, securityId: string, options?: RequestOptions) =>
  apiPost<Item>('/watchlists', { group_id: groupId, security_id: securityId }, options)
