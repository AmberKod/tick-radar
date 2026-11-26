import { apiGet, apiPost } from '../../../shared/api/client'

export interface SessionStatus {
  authenticated: true
  username?: string | null
  auth_method?: 'session' | 'token' | null
}

export interface AuthConfigStatus {
  password_enabled: boolean
  token_enabled: boolean
}

export const getAuthConfig = (signal?: AbortSignal) =>
  apiGet<AuthConfigStatus>('/auth/config', { signal })

export const verifySession = (signal?: AbortSignal, silentUnauthorized = false) =>
  apiGet<SessionStatus>('/auth/session', { signal, silentUnauthorized })

export const loginWithPassword = (username: string, password: string, signal?: AbortSignal) =>
  apiPost<SessionStatus>('/auth/login', { username, password }, { signal, silentUnauthorized: true })

export const logoutSession = () =>
  apiPost<void>('/auth/logout', undefined, { silentUnauthorized: true })
