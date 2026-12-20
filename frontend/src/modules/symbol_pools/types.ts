/** 标的池实时监控契约；与后端 modules/symbol_pools/application/schemas.py 逐字段镜像。 */
export type PoolKind = 'EXCHANGE_CONTRACT' | 'CRYPTO_SPOT' | 'SECURITY'
export type PoolVenue = 'BITGET' | 'BINANCE'
export type ConditionType =
  | 'PRICE_ABOVE'
  | 'PRICE_BELOW'
  | 'CHANGE_ABOVE'
  | 'CHANGE_BELOW'
  | 'FUNDING_RATE_ABOVE'
  | 'FUNDING_RATE_BELOW'
  | 'VOLUME24H_ABOVE'
export type ConditionWindow = '5m' | '1h' | '24h' | '7d'
export type MatchMode = 'ANY' | 'ALL'

export const KIND_LABELS: Record<PoolKind, string> = {
  EXCHANGE_CONTRACT: '交易所合约',
  CRYPTO_SPOT: '加密现货',
  SECURITY: '股票/ETF',
}

export const VENUE_LABELS: Record<PoolVenue, string> = {
  BITGET: 'Bitget',
  BINANCE: '币安',
}

export const CONDITION_LABELS: Record<ConditionType, string> = {
  PRICE_ABOVE: '价格高于',
  PRICE_BELOW: '价格低于',
  CHANGE_ABOVE: '涨跌幅高于',
  CHANGE_BELOW: '涨跌幅低于',
  FUNDING_RATE_ABOVE: '资金费率高于',
  FUNDING_RATE_BELOW: '资金费率低于',
  VOLUME24H_ABOVE: '24h 成交额高于',
}

export const WINDOW_LABELS: Record<ConditionWindow, string> = {
  '5m': '5 分钟',
  '1h': '1 小时',
  '24h': '24 小时',
  '7d': '7 天',
}

export const MATCH_MODE_LABELS: Record<MatchMode, string> = {
  ANY: '任一条件满足',
  ALL: '全部条件同时满足',
}

export const RULE_STATUS_LABELS: Record<string, string> = {
  TRIGGERED: '已触发',
  SKIPPED_QUIET: '静默时段跳过',
  CHANNEL_UNAVAILABLE: '渠道不可用',
  CARD_BUILD_FAILED: '卡片生成失败',
}

export interface PoolQuoteDTO {
  price: string | null
  change_5m: string | null
  change_1h: string | null
  change_24h: string | null
  change_7d: string | null
  funding_rate: string | null
  volume_24h: string | null
  quality_status: string
}

export interface PoolDTO {
  id: string
  name: string
  description: string | null
  member_count: number
  rule_count: number
  created_at: string
  updated_at: string
}

export interface PoolListResponse {
  items: PoolDTO[]
}

export interface PoolCreateInput {
  name: string
  description?: string | null
}

export interface PoolMemberCreateInput {
  kind: PoolKind
  venue?: PoolVenue | null
  symbol: string
}

export interface PoolMemberDTO {
  id: string
  pool_id: string
  kind: PoolKind
  venue: PoolVenue | null
  symbol: string
  item_key: string
  display_name: string
  quote: PoolQuoteDTO | null
  created_at: string
}

export interface PoolMembersResponse {
  pool_id: string
  items: PoolMemberDTO[]
}

export interface RuleCondition {
  type: ConditionType
  window: ConditionWindow | null
  threshold: string
}

export interface PoolRuleInput {
  pool_id: string
  name: string
  enabled: boolean
  match_mode: MatchMode
  conditions: RuleCondition[]
  cooldown_seconds: number
  quiet_start: string | null
  quiet_end: string | null
  channel_ids: string[]
  include_in_app: boolean
}

export interface PoolRuleDTO extends PoolRuleInput {
  id: string
  pool_name: string
  last_triggered_at: string | null
  last_status: string | null
  created_at: string
  updated_at: string
}

export interface PoolRuleListResponse {
  items: PoolRuleDTO[]
}

export interface PoolEventItem {
  item_key: string
  kind: string
  venue: string | null
  symbol: string
  display_name: string
  price: string
  change_5m: string
  change_1h: string
  change_24h: string
  change_7d: string
  funding_rate: string
  volume_24h: string
  matched: { type: string; window?: string | null; threshold?: string; value?: string; text?: string }[]
}

export interface PoolEventDTO {
  id: string
  pool_id: string
  pool_name: string
  rule_id: string
  rule_name: string
  item_count: number
  symbols_summary: string
  title: string
  body: string
  items: PoolEventItem[]
  created_at: string
}

export interface PoolEventsResponse {
  items: PoolEventDTO[]
  total: number
}

export interface PoolPreviewResponse {
  rule_id: string
  checked_at: string
  member_count: number
  matched_count: number
  items: PoolEventItem[]
}
