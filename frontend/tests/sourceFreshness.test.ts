import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import QuoteTable from '../src/modules/market/components/QuoteTable.vue'
import type { QuoteDTO } from '../src/modules/market/types'
import { collectionAgeLabel, sourceAgeLabel, sourceStatusLabel, sourceTimeText, type QuoteFreshnessFields } from '../src/modules/market/quoteFreshness'

const baseQuote: QuoteDTO = {
  symbol: 'HK:00700', name: 'Tencent', market: 'HK', currency: 'HKD', currency_basis: 'MARKET_METADATA',
  source: 'tencent_public', fallback_used: false, provider_symbol: 'hk00700', timestamp_semantics: 'VENDOR_UPDATE_UNVERIFIED',
  timestamp_timezone_basis: 'UNVERIFIED', market_status: 'UNKNOWN', market_state: 'UNKNOWN',
  market_state_reason: '日历未知', market_state_basis: 'UNAVAILABLE', delay_status: 'UNKNOWN',
  quality_status: 'UNKNOWN', source_time_status: 'UNKNOWN', observation_only: true,
}

function quote(overrides: Partial<QuoteDTO> & Partial<QuoteFreshnessFields> = {}) {
  return { ...baseQuote, ...overrides } as QuoteDTO & QuoteFreshnessFields
}

describe('报价源龄与采集年龄', () => {
  it('以市场时区显示港股源龄和独立的缓存采集年龄', () => {
    const item = quote({ source_age_seconds: 1020, source_time_status: 'STALE', cache_age_seconds: 4, market_timestamp: '2026-11-23T01:20:00Z', received_at: '2026-11-23T01:37:00Z' })
    const wrapper = mount(QuoteTable, { props: { quotes: [item] }, global: { stubs: { RouterLink: true } } })
    expect(wrapper.text()).toContain('源端时间落后')
    expect(wrapper.text()).toContain('源端标记距检查约 17 分钟')
    expect(wrapper.text()).toContain('采集年龄约 4 秒')
    expect(wrapper.text()).toContain('按港股市场时区推定')
    expect(wrapper.text()).toContain('延迟状态未知')
    expect(wrapper.text()).not.toContain('行情延迟')
    expect(wrapper.text()).not.toContain('实时')
  })

  it('单独表达未来源时间并格式化正负源龄', () => {
    const item = quote({ source_age_seconds: -8, source_time_status: 'FUTURE' })
    expect(sourceAgeLabel(item.source_age_seconds)).toBe('源端标记较检查时间超前约 8 秒')
    expect(sourceStatusLabel(item.source_time_status, item.source_age_seconds)).toBe('源端时间超前')
    const wrapper = mount(QuoteTable, { props: { quotes: [item] }, global: { stubs: { RouterLink: true } } })
    expect(wrapper.text()).toContain('源端时间超前')
  })

  it('未知的源龄和缓存年龄保持未知且不推断美股源端时区', () => {
    const item = quote({ symbol: 'US:AAPL', market: 'US', currency: 'USD', source_time_raw: '20261123092000', source_age_seconds: null, source_time_status: 'UNKNOWN', cache_age_seconds: null })
    const wrapper = mount(QuoteTable, { props: { quotes: [item] }, global: { stubs: { RouterLink: true } } })
    expect(wrapper.text()).toContain('源端时效未知')
    expect(wrapper.text()).toContain('延迟状态未知')
    expect(wrapper.text()).toContain('时区未经确认')
    expect(wrapper.text()).not.toContain('源端标记距检查')
    expect(wrapper.text()).not.toContain('采集年龄约')
  })

  it('休市且缺价时仍标明休市与未知时效，不补造价格', () => {
    const item = quote({ market: 'CN', symbol: 'CN:600519', currency: 'CNY', price: null, market_state: 'CLOSED', market_status: 'MARKET_CLOSED', quality_status: 'MARKET_CLOSED', source_age_seconds: null, source_time_status: 'UNKNOWN' })
    const wrapper = mount(QuoteTable, { props: { quotes: [item] }, global: { stubs: { RouterLink: true } } })
    expect(wrapper.text()).toContain('休市报价')
    expect(wrapper.text()).toContain('源端时效未知')
    expect(wrapper.findAll('tbody td')[1]?.text()).toBe('—')
  })

  it('持续时间格式处理长值、零值及无效值', () => {
    expect(sourceAgeLabel(3605)).toBe('源端标记距检查约 60 分钟 5 秒')
    expect(sourceAgeLabel(0)).toBe('源端标记距检查约 0 秒')
    expect(sourceAgeLabel(Number.NaN)).toBeNull()
    expect(collectionAgeLabel(-1)).toBeNull()
    expect(collectionAgeLabel(61)).toBe('采集年龄约 1 分钟 1 秒')
    expect(sourceTimeText('CN', 'invalid', null)).toBe('invalid（按沪深京市场时区推定）')
  })

  it('Finnhub 美股提供 UTC_EXPLICIT 时间戳时展示来源、WS 标签与源端 UTC 时间', () => {
    const item = quote({
      symbol: 'US:NVDA',
      market: 'US',
      currency: 'USD',
      source: 'finnhub_ws',
      provider_symbol: 'NVDA',
      price: '141.25',
      timestamp_timezone_basis: 'UTC_EXPLICIT',
      market_timestamp: '2026-11-27T15:00:00Z',
      source_age_seconds: 2,
      source_time_status: 'RECENT',
      cache_age_seconds: 1,
    })
    const wrapper = mount(QuoteTable, { props: { quotes: [item] }, global: { stubs: { RouterLink: true } } })
    expect(wrapper.find('[data-testid="quote-source"]').text()).toBe('Finnhub 实时流')
    expect(wrapper.find('[data-testid="quote-ws-live"]').text()).toBe('WS')
    expect(wrapper.text()).toContain('源端 UTC 时间戳')
    expect(wrapper.text()).toContain('源端标记距检查约 2 秒')
  })
})
