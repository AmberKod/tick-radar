import type { components } from '../../../generated/api-schema'
export type MinuteBar = components['schemas']['MinuteBar']
export type MinuteHistoryResponse = components['schemas']['MinuteHistoryResponse']
export type MinuteIndicatorPoint = components['schemas']['MinuteIndicatorPoint']
export type MinuteIndicatorsResponse = components['schemas']['MinuteIndicatorsResponse']
export type IndicatorParameters = components['schemas']['IndicatorParameters']
export type IndicatorExtraParameters = components['schemas']['IndicatorExtraParameters']
export type IndicatorExtraPoint = components['schemas']['IndicatorExtraPoint']
export type MinuteIndicatorExtraPoint = components['schemas']['MinuteIndicatorExtraPoint']
export type IndicatorPoint = components['schemas']['IndicatorPoint']
export type DailyIndicatorsResponse = components['schemas']['DailyIndicatorsResponse']
export type HistoryResponse = components['schemas']['HistoryResponse']
export type HistoryBar = components['schemas']['HistoryBar']
export type HistoryAdjustment = HistoryResponse['adjustment']
export type QuoteDTO = components['schemas']['QuoteDTO']
export type Market = QuoteDTO['market']
export type MarketCalendarStatus = components['schemas']['MarketCalendarStatus']
export type MarketState = NonNullable<QuoteDTO['market_state']>
export type MarketCalendarStatuses = { statuses: MarketCalendarStatus[]; checked_at: string }
export const marketStateLabels: Record<MarketState, string> = {
  REGULAR_SESSION: '常规交易',
  LUNCH_BREAK: '午间休市',
  PRE_MARKET: '盘前',
  AFTER_HOURS: '盘后',
  OVERNIGHT_SESSION: '夜盘',
  OUTSIDE_REGULAR_SESSION: '常规时段外',
  CLOSED: '休市',
  UNKNOWN: '日历未知',
}
export type Currency = QuoteDTO['currency']
export type QuoteList = components['schemas']['QuotesResponse']
export type SourceHealthItem = components['schemas']['SourceHealthItem']
export type SourcesHealthResponse = components['schemas']['SourcesHealthResponse']
export type CapabilitiesResponse = components['schemas']['CapabilitiesResponse']
export type ProviderCapability = components['schemas']['ProviderCapability']
export type DatasetCapability = components['schemas']['DatasetCapability']
export type DatasetMarketCapability = components['schemas']['DatasetMarketCapability']
export type PriorityCapability = components['schemas']['PriorityCapability']
export type CapabilityStatus = DatasetCapability['status']
export type SparklinePoint = components['schemas']['SparklinePoint']
export type SparklineItem = components['schemas']['SparklineItem']
export type SparklineResponse = components['schemas']['SparklineResponse']
export type SecurityFromQuoteInput = components['schemas']['SecurityFromQuote']
export type SecurityFromQuote = components['schemas']['SecurityDTO']
export interface Group { id: string; name: string; position: number }
export interface Item { id: string; group_id: string; note: string | null; security: { id: string; symbol: string; name: string; exchange: string; security_type: string; currency: Currency } }
export const marketLabels: Record<Market, string> = { CN: '沪深京', HK: '港股', US: '美股' }
