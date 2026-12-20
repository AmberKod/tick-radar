import { apiDelete, apiGet, apiPost, apiPut, type RequestOptions } from '../../shared/api/client'

export interface EmailSettings {
  configured: boolean
  host: string
  port: number
  security: 'starttls' | 'ssl'
  username: string
  password_configured: boolean
  from_address: string
  to_addresses: string
}

export interface EmailSettingsInput {
  host: string
  port: number
  security: 'starttls' | 'ssl'
  username: string
  password: string
  clear_password: boolean
  from_address: string
  to_addresses: string
}

export type NotificationChannelName = 'FEISHU' | 'FEISHU_APP' | 'BARK' | 'TELEGRAM'

export interface ChannelSettings {
  channel: NotificationChannelName
  configured: boolean
  webhook_url_configured: boolean
  secret_configured: boolean
  feishu_domain?: string
  app_id?: string
  app_secret_configured?: boolean
  receive_id_type?: string
  receive_id?: string
  server_url: string
  device_key_configured: boolean
  chat_id: string
  bot_token_configured: boolean
  proxy_configured: boolean
}

export interface ChannelSettingsList {
  items: ChannelSettings[]
}

export interface ChannelSettingsInput {
  webhook_url?: string
  secret?: string
  clear_secret?: boolean
  feishu_domain?: string
  app_id?: string
  app_secret?: string
  receive_id_type?: string
  receive_id?: string
  server_url?: string
  device_key?: string
  clear_device_key?: boolean
  bot_token?: string
  chat_id?: string
  proxy_url?: string
  clear_proxy?: boolean
}

export const getEmailSettings = (options?: RequestOptions) =>
  apiGet<EmailSettings>('/system/settings/email', options)
export const saveEmailSettings = (data: EmailSettingsInput) => apiPut<EmailSettings>('/system/settings/email', data)
export const disableEmailSettings = () => apiDelete<void>('/system/settings/email')

export const getChannelSettings = (options?: RequestOptions) =>
  apiGet<ChannelSettingsList>('/system/settings/channels', options)
export const saveChannelSettings = (channel: NotificationChannelName, data: ChannelSettingsInput) =>
  apiPut<ChannelSettings>(`/system/settings/channels/${channel}`, data)
export const disableChannelSettings = (channel: NotificationChannelName) =>
  apiDelete<void>(`/system/settings/channels/${channel}`)

export interface BitgetAccountSettings {
  venue: 'BITGET'
  configured: boolean
  api_key_configured: boolean
  api_secret_configured: boolean
  passphrase_configured: boolean
  read_only_note: string
}

export interface BitgetAccountSettingsInput {
  api_key: string
  api_secret: string
  passphrase: string
}

export const getBitgetAccountSettings = (options?: RequestOptions) =>
  apiGet<BitgetAccountSettings>('/system/settings/exchange/bitget', options)
export const saveBitgetAccountSettings = (data: BitgetAccountSettingsInput) =>
  apiPut<BitgetAccountSettings>('/system/settings/exchange/bitget', data)
export const disableBitgetAccountSettings = () =>
  apiDelete<void>('/system/settings/exchange/bitget')

export interface BinanceAccountSettings {
  venue: 'BINANCE'
  configured: boolean
  api_key_configured: boolean
  api_secret_configured: boolean
  read_only_note: string
}

export interface BinanceAccountSettingsInput {
  api_key: string
  api_secret: string
}

export const getBinanceAccountSettings = (options?: RequestOptions) =>
  apiGet<BinanceAccountSettings>('/system/settings/exchange/binance', options)
export const saveBinanceAccountSettings = (data: BinanceAccountSettingsInput) =>
  apiPut<BinanceAccountSettings>('/system/settings/exchange/binance', data)
export const disableBinanceAccountSettings = () =>
  apiDelete<void>('/system/settings/exchange/binance')

export type DigestInterval = 5 | 15 | 30 | 60
export type DigestChannel = 'FEISHU' | 'FEISHU_APP' | 'EMAIL' | 'TELEGRAM' | 'BARK' | 'IN_APP'
export type DigestScope =
  | 'BITGET_POSITIONS'
  | 'BITGET_CANDIDATES'
  | 'BINANCE_POSITIONS'
  | 'BINANCE_CANDIDATES'
  | 'STOCK_POSITIONS'
  | 'STOCK_WATCHLIST'

export interface TrendDigestRuleInput {
  name: string
  enabled: boolean
  interval_minutes: DigestInterval
  channels: DigestChannel[]
  channel_ids?: string[]
  include_in_app?: boolean
  scopes: DigestScope[]
  min_change_pct: string
  top_n: number
  quiet_start?: string | null
  quiet_end?: string | null
}

export interface TrendDigestRule extends TrendDigestRuleInput {
  id: string
  last_slot?: string | null
  last_sent_at?: string | null
  last_status?: string | null
}

export interface TrendDigestListResponse {
  items: TrendDigestRule[]
}

export interface TrendDigestPreviewResponse {
  rule_id: string
  rule_name: string
  slot: string
  title: string
  short_body: string
  full_text: string
  feishu_card: Record<string, unknown>
  item_count: number
  max_abs_change_pct?: string | null
  triggered_threshold: boolean
}

export interface TrendDigestSendNowResponse {
  rule_id: string
  event_id: string
  channels: string[]
  channel_ids?: string[]
  outbox_ids: string[]
  title: string
  item_count: number
}

export const getTrendDigests = (options?: RequestOptions) =>
  apiGet<TrendDigestListResponse>('/notifications/trend-digests', options)
export const createTrendDigest = (data: TrendDigestRuleInput) =>
  apiPost<TrendDigestRule>('/notifications/trend-digests', data)
export const updateTrendDigest = (ruleId: string, data: TrendDigestRuleInput) =>
  apiPut<TrendDigestRule>(`/notifications/trend-digests/${encodeURIComponent(ruleId)}`, data)
export const deleteTrendDigest = (ruleId: string) =>
  apiDelete<void>(`/notifications/trend-digests/${encodeURIComponent(ruleId)}`)
export const previewTrendDigest = (ruleId: string) =>
  apiPost<TrendDigestPreviewResponse>(
    `/notifications/trend-digests/${encodeURIComponent(ruleId)}/preview`,
  )
export const sendTrendDigestNow = (ruleId: string) =>
  apiPost<TrendDigestSendNowResponse>(
    `/notifications/trend-digests/${encodeURIComponent(ruleId)}/send-now`,
  )
