/** Bitget 合约账户只读持仓快照类型；数值为平台原文字符串。 */
export interface ExchangePositionDTO {
  symbol: string
  hold_side: 'long' | 'short'
  margin_coin: string
  total: string
  available: string | null
  locked: string | null
  open_price_avg: string
  mark_price: string
  unrealized_pl: string
  leverage: string
  margin_size: string | null
  position_balance: string | null
  achieved_profits: string | null
  liquidation_price: string | null
  margin_mode: string | null
  pos_mode: string | null
  margin_ratio: string | null
  profit_rate: string | null
  mmr: string | null
  break_even_price: string | null
  position_status: string | null
  c_time_raw: string | null
  open_time_utc: string | null
  u_time_raw: string | null
}

export interface ExchangeAccountSummaryDTO {
  margin_coin: string
  account_equity: string
  available: string | null
  unrealized_pl: string | null
  crossed_risk_rate: string | null
  usdt_equity: string | null
  max_transfer_out: string | null
  margin_ratio: string | null
  position_value: string | null
  mmr: string | null
  effective_equity: string | null
}

export interface ExchangeAccountError {
  code: string
  message: string
}

export interface ExchangePositionsResponse {
  venue: 'BITGET'
  product_type: 'USDT-FUTURES'
  account_mode: 'CLASSIC' | 'UTA'
  source: 'bitget_usdt_futures_private'
  configured: boolean
  account: ExchangeAccountSummaryDTO | null
  positions: ExchangePositionDTO[]
  received_at: string | null
  attempted_at: string | null
  cache_age_seconds: number | null
  quality_status: 'UNKNOWN' | 'STALE' | 'UNAVAILABLE' | 'INVALID'
  observation_only: true
  disclosure: string
  error: ExchangeAccountError | null
  warnings: string[]
  checked_at: string
}

export const qualityLabels: Record<ExchangePositionsResponse['quality_status'], string> = {
  UNKNOWN: '时效未知（只读快照）',
  STALE: '已过期（保留旧快照）',
  UNAVAILABLE: '不可用',
  INVALID: '原始记录无效',
}
