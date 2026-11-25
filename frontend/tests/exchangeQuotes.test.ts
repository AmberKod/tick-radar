import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { nextTick } from 'vue'

vi.mock('../src/modules/auth/api', () => ({ verifySession: vi.fn() }))
vi.mock('../src/modules/exchange_quotes/api', () => ({
  getExchangeQuote: vi.fn(),
  getExchangeQuotes: vi.fn(),
  refreshExchangeQuotes: vi.fn(),
  getExchangeCandles: vi.fn(),
  refreshExchangeCandles: vi.fn(),
}))
vi.mock('naive-ui', () => ({
  NButton: { props: ['disabled', 'attrType', 'loading'], template: '<button :disabled="disabled" :type="attrType || \'button\'"><slot /></button>' },
  NInput: { props: ['value'], emits: ['update:value'], template: '<input :value="value" @input="$emit(\'update:value\', $event.target.value)" />' },
  NAlert: { template: '<div><slot /></div>' },
}))

import ExchangeQuoteTable from '../src/modules/exchange_quotes/components/ExchangeQuoteTable.vue'
import ExchangeQuotesPage from '../src/modules/exchange_quotes/views/ExchangeQuotesPage.vue'
import { useAuthStore } from '../src/modules/auth'
import * as api from '../src/modules/exchange_quotes/api'
import type { ExchangeQuoteDTO, ExchangeQuotesResponse } from '../src/modules/exchange_quotes/types'

const quote: ExchangeQuoteDTO = {
  symbol: 'CX:BINANCE:PERP:NVDAUSDT',
  venue: 'BINANCE',
  product: 'PERP',
  venue_symbol: 'NVDAUSDT',
  asset_class: 'EXCHANGE_DERIVATIVE',
  source: 'binance_usdm_public',
  price: '144.39000',
  index_price: null,
  mark_price: null,
  funding_rate_raw: null,
  change_24h_raw: null,
  high_24h: null,
  low_24h: null,
  source_time_raw: '1795619853735',
  source_time_field: 'time',
  timestamp_semantics: 'VENDOR_RAW_UNVERIFIED',
  field_availability: {
    price: 'AVAILABLE',
    source_time_raw: 'AVAILABLE',
    index_price: 'LOCATION_RESTRICTED',
    mark_price: 'LOCATION_RESTRICTED',
    funding_rate_raw: 'LOCATION_RESTRICTED',
    change_24h_raw: 'LOCATION_RESTRICTED',
    high_24h: 'LOCATION_RESTRICTED',
    low_24h: 'LOCATION_RESTRICTED',
  },
  market_status: 'ALWAYS_OPEN',
  location_restricted: true,
  received_at: '2026-11-25T15:17:37.710657Z',
  attempted_at: null,
  cache_age_seconds: 11.6,
  delay_status: 'UNKNOWN',
  quality_status: 'UNKNOWN',
  observation_only: true,
  disclosure: '加密平台公开接口标的，非真实股票；仅供观察。',
  error: null,
  warnings: ['观察报价，实时时效、授权与源独立性尚未验收'],
}
const response: ExchangeQuotesResponse = {
  quotes: [quote],
  checked_at: '2026-11-25T15:17:37Z',
  observation_only: true,
}
const defaultSymbols = ['CX:BINANCE:PERP:NVDAUSDT', 'CX:BITGET:PERP:NVDAUSDT']

function page() {
  return mount(ExchangeQuotesPage, { global: { plugins: [createPinia()] } })
}
function button(wrapper: ReturnType<typeof page>, label: string) {
  return wrapper.findAll('button').find(item => item.text().includes(label))!
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.resetAllMocks()
  vi.mocked(api.getExchangeQuotes).mockResolvedValue(response)
  vi.mocked(api.refreshExchangeQuotes).mockResolvedValue(response)
})

describe('币股报价表格', () => {
  it('数值显示原文，缺失字段显示破折号而不是补零', () => {
    const wrapper = mount(ExchangeQuoteTable, { props: { quotes: [quote] } })
    expect(wrapper.find('[data-testid="exchange-price"]').text()).toContain('144.39000')
    expect(wrapper.text()).toContain('— / —')
    const missing = mount(ExchangeQuoteTable, { props: { quotes: [{ ...quote, price: null }] } })
    expect(missing.find('[data-testid="exchange-price"]').text()).toBe('—')
    wrapper.unmount(); missing.unmount()
  })

  it('字段可用性矩阵标明地域限制，不伪装成可用', () => {
    const wrapper = mount(ExchangeQuoteTable, { props: { quotes: [quote] } })
    expect(wrapper.find('[data-testid="field-availability"]').text()).toContain('地域限制')
    expect(wrapper.find('[data-field="index_price"]').text()).toBe('指数价：地域限制')
    expect(wrapper.find('[data-field="price"]').text()).toBe('最新价：可用')
    const unmarked = mount(ExchangeQuoteTable, { props: { quotes: [{ ...quote, field_availability: {} }] } })
    expect(unmarked.find('[data-field="price"]').text()).toBe('最新价：未标注')
    wrapper.unmount(); unmarked.unmount()
  })

  it('明确展示 7×24、延迟未知与供应商错误，不套用日涨跌幅', () => {
    const wrapper = mount(ExchangeQuoteTable, { props: { quotes: [{ ...quote, error: { code: 'PROVIDER_TIMEOUT', message: '上游超时' } }] } })
    expect(wrapper.text()).toContain('7×24 · 无收盘概念')
    expect(wrapper.text()).toContain('延迟状态未知')
    expect(wrapper.text()).toContain('时效未知')
    expect(wrapper.text()).toContain('PROVIDER_TIMEOUT')
    expect(wrapper.text()).not.toContain('日涨跌幅')
    wrapper.unmount()
  })
})

describe('币股独立观察页', () => {
  it('非法标的不发请求并给出格式提示', async () => {
    const wrapper = page()
    await wrapper.findAll('input')[0]!.setValue('AAPL')
    await wrapper.findAll('form')[0]!.trigger('submit')
    await flushPromises()
    expect(api.getExchangeQuotes).not.toHaveBeenCalled()
    expect(wrapper.find('[data-testid="cx-error"]').text()).toContain('标的代码无效')
    wrapper.unmount()
  })

  it('默认组合查询独立端点，并展示强制披露与报价', async () => {
    const wrapper = page()
    await wrapper.findAll('form')[0]!.trigger('submit')
    await flushPromises()
    expect(vi.mocked(api.getExchangeQuotes).mock.calls[0]?.[0]).toEqual(defaultSymbols)
    expect(wrapper.find('[data-testid="cx-disclosure"]').text()).toContain('非真实股票')
    expect(wrapper.find('[data-testid="exchange-price"]').text()).toContain('144.39000')
    expect(wrapper.text()).toContain('观察报价，实时时效、授权与源独立性尚未验收')
    wrapper.unmount()
  })

  it('强制刷新未验证 Token 时禁用，验证后走鉴权 POST', async () => {
    const wrapper = page()
    expect(button(wrapper, '强制刷新').attributes('disabled')).toBeDefined()
    const auth = useAuthStore()
    auth.authenticated = true
    await nextTick()
    await wrapper.findAll('form')[0]!.trigger('submit')
    await flushPromises()
    expect(button(wrapper, '强制刷新').attributes('disabled')).toBeUndefined()
    await button(wrapper, '强制刷新').trigger('click')
    await flushPromises()
    expect(vi.mocked(api.refreshExchangeQuotes).mock.calls[0]?.[0]).toEqual(defaultSymbols)
    wrapper.unmount()
  })

  it('退出登录后迟到响应不回填，强制刷新保持禁用', async () => {
    let finish!: (value: ExchangeQuotesResponse) => void
    vi.mocked(api.getExchangeQuotes).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const wrapper = page()
    const pending = wrapper.findAll('form')[0]!.trigger('submit')
    await flushPromises()
    const auth = useAuthStore()
    auth.authenticated = true
    await nextTick()
    auth.logout()
    finish(response)
    await pending
    await flushPromises()
    expect(wrapper.find('[data-testid="exchange-price"]').exists()).toBe(false)
    expect(button(wrapper, '强制刷新').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })
})
