import { apiDelete, apiGet, apiPut } from '../../shared/api/client'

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

export const getEmailSettings = () => apiGet<EmailSettings>('/system/settings/email')
export const saveEmailSettings = (data: EmailSettingsInput) => apiPut<EmailSettings>('/system/settings/email', data)
export const disableEmailSettings = () => apiDelete<void>('/system/settings/email')

export const getChannelSettings = () => apiGet<ChannelSettingsList>('/system/settings/channels')
export const saveChannelSettings = (channel: NotificationChannelName, data: ChannelSettingsInput) =>
  apiPut<ChannelSettings>(`/system/settings/channels/${channel}`, data)
export const disableChannelSettings = (channel: NotificationChannelName) =>
  apiDelete<void>(`/system/settings/channels/${channel}`)
