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

export const getEmailSettings = () => apiGet<EmailSettings>('/system/settings/email')
export const saveEmailSettings = (data: EmailSettingsInput) => apiPut<EmailSettings>('/system/settings/email', data)
export const disableEmailSettings = () => apiDelete<void>('/system/settings/email')
