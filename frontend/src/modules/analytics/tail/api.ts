import { apiGet, apiPost, apiPut, type RequestOptions } from '../../../shared/api/client'

export type TailStage = 'CANDIDATES' | 'REVIEW' | 'EXECUTION' | 'POSTMORTEM' | 'DONE'

export interface TailCandidate {
  symbol: string
  name?: string | null
  price?: string | null
  change_percent?: string | null
  flags: string[]
  selected: boolean
  reason: string
}

export interface TailPayload {
  candidates: TailCandidate[]
  review: {
    position_plan: string
    stop_loss_plan: string
    above_ma60: boolean | null
    no_chase: boolean
    market_ok: boolean
    note: string
  }
  execution: {
    planned_price: string
    quantity: number | null
    position_percent: string
    executed: boolean
    note: string
  }
  postmortem: {
    followed_plan: boolean
    emotion: string
    reason: string
    improvements: string
    score: number | null
    note: string
  }
}

export interface TailSession {
  trade_date: string
  stage: TailStage
  payload: TailPayload
  version: number
  created_at: string
  updated_at: string
}

export interface TailCandidates {
  items: {
    symbol: string
    name: string | null
    price: string | null
    change_percent: string | null
    flags: string[]
    quality_status: string
    market_state: string
  }[]
  checked_at: string
  warnings: string[]
}

export const getTailSession = (tradeDate: string, options?: RequestOptions) =>
  apiGet<TailSession | null>(`/analytics/tail-sessions/${tradeDate}`, options)

export const listTailSessions = (limit = 10, options?: RequestOptions) =>
  apiGet<{ items: TailSession[] }>(`/analytics/tail-sessions?limit=${limit}`, options)

export const saveTailSession = (
  tradeDate: string,
  body: { stage: TailStage; payload: TailPayload; version?: number },
  options?: RequestOptions,
) => apiPut<TailSession>(`/analytics/tail-sessions/${tradeDate}`, body, options)

export const getTailCandidates = (symbols: string[], options?: RequestOptions) =>
  apiPost<TailCandidates>('/analytics/tail-candidates', { symbols }, { timeoutMs: 15_000, ...options })
