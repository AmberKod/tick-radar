import { apiDelete, apiGet, apiPost, type RequestOptions } from '../../../shared/api/client'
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
export type BacktestRequest = components['schemas']['BacktestRequest']
export type BacktestResponse = components['schemas']['BacktestResponse']
export type BacktestMetrics = components['schemas']['BacktestMetrics']
export type BacktestTrade = components['schemas']['BacktestTradeDTO']
export type BacktestEquityPoint = components['schemas']['BacktestEquityPoint']
export type BacktestGridRequest = components['schemas']['BacktestGridRequest']
export type BacktestGridResponse = components['schemas']['BacktestGridResponse']
export type GridCandidate = components['schemas']['GridCandidate']
export type GridSplit = components['schemas']['GridSplit']
export type GridSummary = components['schemas']['GridSummary']
export type GridBenchmark = components['schemas']['GridBenchmark']
export type AttributionResponse = components['schemas']['AttributionResponse']
export type AttributionContribution = components['schemas']['AttributionContribution']
export type AttributionBreakdown = components['schemas']['AttributionBreakdown']
export type RiskContributionResponse = components['schemas']['RiskContributionResponse']
export type RiskContributionHolding = components['schemas']['RiskContributionHolding']
export type RiskContributionPortfolio = components['schemas']['RiskContributionPortfolio']
export type RiskContributionWindow = components['schemas']['RiskContributionWindow']
export type StressTestResponse = components['schemas']['StressTestResponse']
export type VarEstimate = components['schemas']['VarEstimate']
export type StressScenarioImpact = components['schemas']['StressScenarioImpact']
export type ObservationSaveRequest = components['schemas']['ObservationSaveRequest']
export type StrategyObservation = components['schemas']['StrategyObservationDTO']
export type ObservationListResponse = components['schemas']['ObservationListResponse']
export type PortfolioBacktestRequest = components['schemas']['PortfolioBacktestRequest']
export type PortfolioBacktestResponse = components['schemas']['PortfolioBacktestResponse']
export type PortfolioMetrics = components['schemas']['PortfolioMetrics']
export type PortfolioAsset = components['schemas']['PortfolioAssetDTO']
export type PortfolioBenchmark = components['schemas']['PortfolioBenchmark']
export type PortfolioEquityPoint = components['schemas']['PortfolioEquityPoint']
export type PortfolioObservationSaveRequest =
  components['schemas']['PortfolioObservationSaveRequest']
export type PortfolioObservation = components['schemas']['PortfolioObservationDTO']
export type PortfolioObservationListResponse =
  components['schemas']['PortfolioObservationListResponse']
export type PortfolioObservationLeg = components['schemas']['PortfolioObservationLeg']
export type PortfolioGridRequest = components['schemas']['PortfolioGridRequest']
export type PortfolioGridResponse = components['schemas']['PortfolioGridResponse']
export type PortfolioGridCandidate = components['schemas']['PortfolioGridCandidate']
export type PortfolioGridSplit = components['schemas']['GridSplit']
export type PortfolioGridParams = components['schemas']['GridParams']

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

// 回测会触发一次历史日线取数，超时上限比普通读接口放宽。
export const runBacktest = (body: BacktestRequest, options?: RequestOptions) =>
  apiPost<BacktestResponse>('/analytics/backtest', body, { timeoutMs: 30_000, ...options })

// 网格寻优只取一次历史日线，但要跑上百组参数（样本内 + 样本外两段），超时上限再放宽。
export const runBacktestGrid = (body: BacktestGridRequest, options?: RequestOptions) =>
  apiPost<BacktestGridResponse>('/analytics/backtest/grid', body, {
    timeoutMs: 60_000,
    ...options,
  })

// 组合回测要逐标的顺序取历史日线（上游单锁），标的越多越慢，超时按标的上限放宽。
export const runPortfolioBacktest = (body: PortfolioBacktestRequest, options?: RequestOptions) =>
  apiPost<PortfolioBacktestResponse>('/analytics/backtest/portfolio', body, {
    timeoutMs: 60_000,
    ...options,
  })

// 组合网格寻优：逐标的取数 + 上百组参数跑两段，超时上限再放宽。
export const runPortfolioGrid = (body: PortfolioGridRequest, options?: RequestOptions) =>
  apiPost<PortfolioGridResponse>('/analytics/backtest/portfolio/grid', body, {
    timeoutMs: 90_000,
    ...options,
  })

// 归因只读冻结快照，不发外部请求。
export const getAttribution = (
  baseCurrency: ConsolidatedCurrency,
  snapshotLimit = 60,
  options?: RequestOptions,
) =>
  apiGet<AttributionResponse>(
    `/analytics/attribution?base_currency=${baseCurrency}&snapshot_limit=${snapshotLimit}`,
    options,
  )

// 风险贡献要按标的批量取历史日线，外部请求较多，超时上限放宽。
export const getRiskContribution = (
  baseCurrency: ConsolidatedCurrency,
  window = 120,
  adjustment: 'raw' | 'qfq' | 'hfq' = 'qfq',
  options?: RequestOptions,
) =>
  apiGet<RiskContributionResponse>(
    `/analytics/risk-contribution?base_currency=${baseCurrency}&window=${window}&adjustment=${adjustment}`,
    { timeoutMs: 30_000, ...options },
  )

// 压力测试同样要批量取日线，样本默认 250 根。
export const getStressTest = (
  baseCurrency: ConsolidatedCurrency,
  confidence: '95' | '99' = '95',
  window = 250,
  options?: RequestOptions,
) =>
  apiGet<StressTestResponse>(
    `/analytics/stress-test?base_currency=${baseCurrency}&confidence=${confidence}&window=${window}`,
    { timeoutMs: 30_000, ...options },
  )

// 观察台账：保存时会真跑一次回测，因此超时上限与回测一致。
export const saveObservation = (body: ObservationSaveRequest, options?: RequestOptions) =>
  apiPost<StrategyObservation>('/analytics/backtest/observations', body, {
    timeoutMs: 30_000,
    ...options,
  })

export const listObservations = (
  params: { symbol?: string; limit?: number } = {},
  options?: RequestOptions,
) => {
  const query = new URLSearchParams()
  if (params.symbol?.trim()) query.set('symbol', params.symbol.trim())
  if (params.limit) query.set('limit', String(params.limit))
  const suffix = query.toString()
  return apiGet<ObservationListResponse>(
    `/analytics/backtest/observations${suffix ? `?${suffix}` : ''}`,
    options,
  )
}

export const deleteObservation = (id: string, options?: RequestOptions) =>
  apiDelete(`/analytics/backtest/observations/${encodeURIComponent(id)}`, options)

// 组合观察台账：保存同样会真跑一次组合回测（多标的顺序取数），超时与组合回测对齐。
export const savePortfolioObservation = (
  body: PortfolioObservationSaveRequest,
  options?: RequestOptions,
) =>
  apiPost<PortfolioObservation>('/analytics/backtest/portfolio/observations', body, {
    timeoutMs: 60_000,
    ...options,
  })

export const listPortfolioObservations = (
  params: { rebalance?: string; limit?: number } = {},
  options?: RequestOptions,
) => {
  const query = new URLSearchParams()
  if (params.rebalance) query.set('rebalance', params.rebalance)
  if (params.limit) query.set('limit', String(params.limit))
  const suffix = query.toString()
  return apiGet<PortfolioObservationListResponse>(
    `/analytics/backtest/portfolio/observations${suffix ? `?${suffix}` : ''}`,
    options,
  )
}

export const deletePortfolioObservation = (id: string, options?: RequestOptions) =>
  apiDelete(`/analytics/backtest/portfolio/observations/${encodeURIComponent(id)}`, options)
