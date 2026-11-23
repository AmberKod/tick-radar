import { apiPost, type RequestOptions } from '../../../shared/api/client'
import type { AsOfRequest, AsOfResponse } from '../types/asOf'

export const queryAsOf = (accountId: string, body: AsOfRequest, options?: RequestOptions) => apiPost<AsOfResponse>(`/portfolio/accounts/${encodeURIComponent(accountId)}/as-of`, body, options)
