/** 标的池监控 HTTP 入口：池与成员、实时阈值规则、即时检查与触发历史。 */
import { apiDelete, apiGet, apiPost, apiPut, type RequestOptions } from '../../shared/api/client'
import type {
  PoolCreateInput,
  PoolDTO,
  PoolEventsResponse,
  PoolListResponse,
  PoolMemberCreateInput,
  PoolMemberDTO,
  PoolMembersResponse,
  PoolPreviewResponse,
  PoolRuleDTO,
  PoolRuleInput,
  PoolRuleListResponse,
} from './types'

const TIMEOUT_MS = 35_000
const base = '/symbol-pools'

export const listPools = (options?: RequestOptions) =>
  apiGet<PoolListResponse>(base, { timeoutMs: TIMEOUT_MS, ...options })

export const createPool = (data: PoolCreateInput, options?: RequestOptions) =>
  apiPost<PoolDTO>(base, data, { timeoutMs: TIMEOUT_MS, ...options })

export const updatePool = (poolId: string, data: PoolCreateInput, options?: RequestOptions) =>
  apiPut<PoolDTO>(`${base}/${encodeURIComponent(poolId)}`, data, {
    timeoutMs: TIMEOUT_MS,
    ...options,
  })

export const deletePool = (poolId: string, options?: RequestOptions) =>
  apiDelete<void>(`${base}/${encodeURIComponent(poolId)}`, { timeoutMs: TIMEOUT_MS, ...options })

export const listPoolMembers = (poolId: string, options?: RequestOptions) =>
  apiGet<PoolMembersResponse>(`${base}/${encodeURIComponent(poolId)}/members`, {
    timeoutMs: TIMEOUT_MS,
    ...options,
  })

export const addPoolMember = (
  poolId: string,
  data: PoolMemberCreateInput,
  options?: RequestOptions,
) =>
  apiPost<PoolMemberDTO>(`${base}/${encodeURIComponent(poolId)}/members`, data, {
    timeoutMs: TIMEOUT_MS,
    ...options,
  })

export const removePoolMember = (poolId: string, memberId: string, options?: RequestOptions) =>
  apiDelete<void>(
    `${base}/${encodeURIComponent(poolId)}/members/${encodeURIComponent(memberId)}`,
    { timeoutMs: TIMEOUT_MS, ...options },
  )

export const listPoolRules = (poolId?: string | null, options?: RequestOptions) =>
  apiGet<PoolRuleListResponse>(
    `${base}/rules${poolId ? `?pool_id=${encodeURIComponent(poolId)}` : ''}`,
    { timeoutMs: TIMEOUT_MS, ...options },
  )

export const createPoolRule = (data: PoolRuleInput, options?: RequestOptions) =>
  apiPost<PoolRuleDTO>(`${base}/rules`, data, { timeoutMs: TIMEOUT_MS, ...options })

export const updatePoolRule = (ruleId: string, data: PoolRuleInput, options?: RequestOptions) =>
  apiPut<PoolRuleDTO>(`${base}/rules/${encodeURIComponent(ruleId)}`, data, {
    timeoutMs: TIMEOUT_MS,
    ...options,
  })

export const deletePoolRule = (ruleId: string, options?: RequestOptions) =>
  apiDelete<void>(`${base}/rules/${encodeURIComponent(ruleId)}`, {
    timeoutMs: TIMEOUT_MS,
    ...options,
  })

export const previewPoolRule = (ruleId: string, options?: RequestOptions) =>
  apiPost<PoolPreviewResponse>(
    `${base}/rules/${encodeURIComponent(ruleId)}/preview`,
    undefined,
    { timeoutMs: TIMEOUT_MS, ...options },
  )

export const listPoolEvents = (
  params: { pool_id?: string; rule_id?: string; page?: number; page_size?: number } = {},
  options?: RequestOptions,
) => {
  const search = new URLSearchParams()
  if (params.pool_id) search.set('pool_id', params.pool_id)
  if (params.rule_id) search.set('rule_id', params.rule_id)
  if (params.page) search.set('page', String(params.page))
  if (params.page_size) search.set('page_size', String(params.page_size))
  const query = search.toString()
  return apiGet<PoolEventsResponse>(`${base}/events${query ? `?${query}` : ''}`, {
    timeoutMs: TIMEOUT_MS,
    ...options,
  })
}
