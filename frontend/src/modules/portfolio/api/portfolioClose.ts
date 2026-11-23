import { apiPost, type RequestOptions } from '../../../shared/api/client'
import type { PortfolioCloseRequest, PortfolioCloseResponse } from '../types/portfolioClose'

export const queryPortfolioClose = (body: PortfolioCloseRequest, options?: RequestOptions) =>
  apiPost<PortfolioCloseResponse>('/portfolio/close-readiness', body, { ...options, timeoutMs: 25_000 })
