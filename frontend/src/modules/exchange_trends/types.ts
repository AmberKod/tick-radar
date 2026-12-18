/** Bitget / 币安全量 USDT 永续合约趋势契约；与后端 ExchangeTrendsResponse 逐字段镜像。 */
export type ExchangeTrendVenue = 'BITGET' | 'BINANCE'
export type TrendMetric = 'change_1h_pct' | 'change_24h_pct' | 'change_7d_pct'
export type TrendQualityStatus = 'UNKNOWN' | 'STALE' | 'UNAVAILABLE' | 'INVALID'

export interface ExchangeTrendError {
  code: string
  message: string
}

export interface ExchangeTrendContract {
  symbol: string
  last_price: string
  mark_price?: string | null
  index_price?: string | null
  change_1h_pct?: string | null
  change_24h_pct?: string | null
  change_7d_pct?: string | null
  high_24h?: string | null
  low_24h?: string | null
  open_24h?: string | null
  usdt_volume_24h?: string | null
  base_volume_24h?: string | null
  funding_rate?: string | null
  open_interest?: string | null
  source_time_raw: string
  symbol_status?: string | null
  contract_type?: string | null
}

export interface ExchangeTrendsResponse {
  venue: ExchangeTrendVenue
  product_type: 'USDT-FUTURES' | 'USDM-PERPETUAL'
  source: 'bitget_usdt_futures_public' | 'binance_usdm_futures_public'
  contracts: ExchangeTrendContract[]
  anchors_1h_ready: number
  anchors_7d_ready: number
  received_at?: string | null
  attempted_at?: string | null
  cache_age_seconds?: number | null
  quality_status: TrendQualityStatus
  observation_only: true
  disclosure: string
  error?: ExchangeTrendError | null
  warnings?: string[]
  checked_at: string
}

export interface ExchangeTrendCandidate {
  symbol: string
  created_at: string
}

export interface ExchangeTrendCandidatesResponse {
  venue: ExchangeTrendVenue
  product_type: 'USDT-FUTURES' | 'USDM-PERPETUAL'
  candidates: ExchangeTrendCandidate[]
  count: number
  checked_at: string
}

export const trendVenueLabels: Record<ExchangeTrendVenue, string> = {
  BITGET: 'Bitget',
  BINANCE: '币安',
}

export const trendMetricLabels: Record<TrendMetric, string> = {
  change_1h_pct: '1 小时',
  change_24h_pct: '24 小时',
  change_7d_pct: '7 天',
}

export const trendQualityLabels: Record<TrendQualityStatus, string> = {
  UNKNOWN: '观察快照',
  STALE: '已降级（陈旧）',
  UNAVAILABLE: '不可用',
  INVALID: '数据无效',
}
