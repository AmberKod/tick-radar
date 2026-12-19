import { apiDelete, apiGet, apiPut, type RequestOptions } from '../../shared/api/client'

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

export type NotificationChannelName = 'FEISHU' | 'BARK' | 'TELEGRAM'

export interface ChannelSettings {
  channel: NotificationChannelName
  configured: boolean
  webhook_url_configured: boolean
  secret_configured: boolean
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
