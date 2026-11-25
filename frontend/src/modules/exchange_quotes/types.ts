/** 币股独立观察域的只读报价契约。
 *
 * 与 market_data 的 QuoteDTO 完全分离：不共用交易所日历状态、源枚举或「日涨跌幅」口径。
 * HEAD 的 generated/api-schema.ts 尚未合入 CX DTO（工作区并行改动才有），因此这里按后端
 * ExchangeQuoteDTO 逐字段镜像；待生成类型合入 HEAD 后可整体切换为 components[...]。
 * 缺失字段一律为 null/undefined，由 field_availability 说明原因，不补零、不跨场所拼接。
 */
export type Venue = 'BINANCE' | 'BITGET'
export type Product = 'PERP' | 'SPOT'
export type ExchangeAssetClass = 'EXCHANGE_DERIVATIVE' | 'TOKENIZED_EQUITY'
export type FieldStatus = 'AVAILABLE' | 'LOCATION_RESTRICTED' | 'NOT_PROVIDED_BY_SOURCE'
export type ExchangeQualityStatus = 'UNKNOWN' | 'STALE' | 'UNAVAILABLE' | 'INVALID'
export type ExchangeSource = 'binance_usdm_public' | 'bitget_usdt_futures_public'

export interface ExchangeQuoteError {
  code: string
  message: string
}

export interface ExchangeQuoteDTO {
  symbol: string
  venue: Venue
  product: Product
  venue_symbol: string
  asset_class: ExchangeAssetClass
  source: ExchangeSource
  price?: string | null
  index_price?: string | null
  mark_price?: string | null
  funding_rate_raw?: string | null
  change_24h_raw?: string | null
  high_24h?: string | null
  low_24h?: string | null
  source_time_raw?: string | null
  source_time_field?: string | null
  timestamp_semantics: 'VENDOR_RAW_UNVERIFIED'
  field_availability: Record<string, FieldStatus>
  market_status: 'ALWAYS_OPEN'
  location_restricted: boolean
  received_at?: string | null
  attempted_at?: string | null
  cache_age_seconds?: number | null
  delay_status: 'UNKNOWN'
  quality_status: ExchangeQualityStatus
  observation_only: true
  disclosure: string
  error?: ExchangeQuoteError | null
  warnings?: string[]
}

export interface ExchangeQuotesResponse {
  quotes: ExchangeQuoteDTO[]
  checked_at: string
  observation_only: true
}

export interface ExchangeQuoteRequest {
  symbols: string[]
}

export const venueLabels: Record<Venue, string> = { BINANCE: '币安', BITGET: 'Bitget' }
export const productLabels: Record<Product, string> = { PERP: '股票永续', SPOT: '代币化现货' }
export const assetClassLabels: Record<ExchangeAssetClass, string> = {
  EXCHANGE_DERIVATIVE: '交易所衍生品',
  TOKENIZED_EQUITY: '代币化股票',
}
export const fieldStatusLabels: Record<FieldStatus, string> = {
  AVAILABLE: '可用',
  LOCATION_RESTRICTED: '地域限制',
  NOT_PROVIDED_BY_SOURCE: '源未提供',
}
export const qualityLabels: Record<ExchangeQualityStatus, string> = {
  UNKNOWN: '时效未知',
  STALE: '数据滞后',
  UNAVAILABLE: '暂不可用',
  INVALID: '记录无效',
}
export const sourceLabels: Record<ExchangeSource, string> = {
  binance_usdm_public: '币安 USDⓈ-M 公开',
  bitget_usdt_futures_public: 'Bitget USDT 永续公开',
}

/** 字段可用性矩阵的固定顺序；值只呈现原文，不做换算。 */
export const availabilityFields: { key: string; label: string }[] = [
  { key: 'price', label: '最新价' },
  { key: 'index_price', label: '指数价' },
  { key: 'mark_price', label: '标记价' },
  { key: 'funding_rate_raw', label: '资金费率' },
  { key: 'change_24h_raw', label: '24h 涨跌' },
  { key: 'high_24h', label: '24h 最高' },
  { key: 'low_24h', label: '24h 最低' },
  { key: 'source_time_raw', label: '源端时点' },
]
