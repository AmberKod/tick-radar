import { apiGet, type RequestOptions } from '../../../shared/api/client'
import type { components } from '../../../generated/api-schema'
import type { ConsolidatedCurrency } from '../../portfolio/types/consolidated'

export type AnalyticsOverviewResponse = components['schemas']['AnalyticsOverviewResponse']
export type AllocationBucket = components['schemas']['AllocationBucket']
export type PositionConcentrationItem = components['schemas']['PositionConcentrationItem']
export type ReturnBreakdown = components['schemas']['ReturnBreakdown']
export type NavTrendPoint = components['schemas']['NavTrendPoint']
export type DrawdownSummary = components['schemas']['DrawdownSummary']
export type PortfolioRiskResponse = components['schemas']['PortfolioRiskResponse']
export type RiskFlag = components['schemas']['RiskFlag']
export type RiskFlagStatus = RiskFlag['status']
export type RiskCoverage = components['schemas']['RiskCoverage']

export const getAnalyticsOverview = (
  baseCurrency: ConsolidatedCurrency,
  snapshotLimit = 60,
  options?: RequestOptions,
) =>
  apiGet<AnalyticsOverviewResponse>(
    `/analytics/overview?base_currency=${baseCurrency}&snapshot_limit=${snapshotLimit}`,
    options,
  )

export const getPortfolioRisk = (
  baseCurrency: ConsolidatedCurrency,
  snapshotLimit = 60,
  options?: RequestOptions,
) =>
  apiGet<PortfolioRiskResponse>(
    `/analytics/risk?base_currency=${baseCurrency}&snapshot_limit=${snapshotLimit}`,
    options,
  )
