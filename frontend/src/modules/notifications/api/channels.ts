import { apiDelete, apiGet, apiPost, apiPut, type RequestOptions } from '../../../shared/api/client'

export type ChannelInstanceType = 'FEISHU' | 'FEISHU_APP' | 'FEISHU_BOT' | 'EMAIL' | 'TELEGRAM' | 'BARK'

export const channelTypeLabels: Record<ChannelInstanceType, string> = {
  FEISHU: '飞书群机器人',
  FEISHU_APP: '飞书应用机器人',
  FEISHU_BOT: '飞书交互机器人',
  EMAIL: '邮件（SMTP）',
  TELEGRAM: 'Telegram Bot',
  BARK: 'Bark 推送',
}

/** 可作为通知推送目标的渠道类型；FEISHU_BOT 仅用于长连接对话，不能绑定到规则/播报。 */
export function isPushChannel(item: { channel_type: ChannelInstanceType }): boolean {
  return item.channel_type !== 'FEISHU_BOT'
}

export interface NotificationChannelItem {
  id: string
  name: string
  channel_type: ChannelInstanceType
  enabled: boolean
  is_default: boolean
  summary: string
  webhook_url_configured: boolean
  secret_configured: boolean
  feishu_domain: string
  app_id: string
  app_secret_configured: boolean
  receive_id_type: string
  receive_id: string
  host: string
  port: number
  security: 'starttls' | 'ssl'
  username: string
  password_configured: boolean
  from_address: string
  to_addresses: string
  server_url: string
  device_key_configured: boolean
  chat_id: string
  bot_token_configured: boolean
  proxy_configured: boolean
  created_at: string
  updated_at: string
}

export interface NotificationChannelInput {
  name: string
  channel_type: ChannelInstanceType
  enabled: boolean
  is_default: boolean
  webhook_url?: string
  secret?: string
  clear_secret?: boolean
  feishu_domain?: string
  app_id?: string
  app_secret?: string
  receive_id_type?: string
  receive_id?: string
  host?: string
  port?: number
  security?: 'starttls' | 'ssl'
  username?: string
  password?: string
  clear_password?: boolean
  from_address?: string
  to_addresses?: string
  server_url?: string
  device_key?: string
  clear_device_key?: boolean
  bot_token?: string
  chat_id?: string
  proxy_url?: string
  clear_proxy?: boolean
}

export interface NotificationChannelListResponse {
  items: NotificationChannelItem[]
}

export interface NotificationChannelTestResponse {
  channel_id: string
  channel_name: string
  channel_type: ChannelInstanceType
  event_id: string
  outbox_id: string
}

export const listNotificationChannels = (options?: RequestOptions) =>
  apiGet<NotificationChannelListResponse>('/notification-channels', options)

export const createNotificationChannel = (data: NotificationChannelInput) =>
  apiPost<NotificationChannelItem>('/notification-channels', data)

export const updateNotificationChannel = (id: string, data: NotificationChannelInput) =>
  apiPut<NotificationChannelItem>(`/notification-channels/${encodeURIComponent(id)}`, data)

export const deleteNotificationChannel = (id: string) =>
  apiDelete<void>(`/notification-channels/${encodeURIComponent(id)}`)

export const testNotificationChannel = (id: string) =>
  apiPost<NotificationChannelTestResponse>(`/notification-channels/${encodeURIComponent(id)}/test`)
