import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'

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
vi.mock('../src/modules/exchange_quotes/components/ExchangeCandleChart.vue', () => ({
  default: { template: '<div data-testid="cx-candle-chart" />' },
}))

import ExchangeQuoteTable from '../src/modules/exchange_quotes/components/ExchangeQuoteTable.vue'
import ExchangeCandlePanel from '../src/modules/exchange_quotes/components/ExchangeCandlePanel.vue'
import ExchangeQuotesPage from '../src/modules/exchange_quotes/views/ExchangeQuotesPage.vue'
import {
  barMetrics,
  formatAxisTick,
  formatCompactVolume,
  formatFullVolume,
  formatReadoutTime,
  inferPricePrecision,
} from '../src/modules/exchange_quotes/candleFormat'
import * as api from '../src/modules/exchange_quotes/api'
import type {
  ExchangeCandlesResponse,
  ExchangeQuoteDTO,
  ExchangeQuotesResponse,
} from '../src/modules/exchange_quotes/types'

const SYMBOL = 'CX:BINANCE:PERP:NVDAUSDT'
const quote: ExchangeQuoteDTO = {
  symbol: SYMBOL, venue: 'BINANCE', product: 'PERP', venue_symbol: 'NVDAUSDT',
  asset_class: 'EXCHANGE_DERIVATIVE', source: 'binance_usdm_public',
  price: '144.39000', timestamp_semantics: 'VENDOR_RAW_UNVERIFIED',
  field_availability: { price: 'AVAILABLE' }, market_status: 'ALWAYS_OPEN',
  location_restricted: false, delay_status: 'UNKNOWN', quality_status: 'UNKNOWN',
  observation_only: true, disclosure: '加密平台公开接口标的，非真实股票；仅供观察。',
  warnings: ['观察报价，实时时效、授权与源独立性尚未验收'],
}
const quotesResponse: ExchangeQuotesResponse = {
  quotes: [quote], checked_at: '2026-11-25T15:17:37Z', observation_only: true,
}
const candleResponse: ExchangeCandlesResponse = {
  symbol: SYMBOL, venue: 'BINANCE', product: 'PERP', venue_symbol: 'NVDAUSDT',
  source: 'binance_usdm_public', interval: '1m', interval_parameter: '1m', limit: 120,
  source_time_field: '[0] openTime / [6] closeTime',
  bars: [
    { open_time_raw: '1795623480000', open_time_utc: '2026-11-25T15:38:00Z', open: '141.86000', high: '141.98000', low: '141.73000', close: '141.79000', volume: '16585.33', close_time_raw: '1795623539999', confirmed: null },
    { open_time_raw: '1795623540000', open_time_utc: '2026-11-25T15:39:00Z', open: '141.79000', high: '141.91000', low: '141.70000', close: '141.88000', volume: '9231.02', close_time_raw: '1795623599999', confirmed: null },
  ],
  field_availability: {
    open_time: 'AVAILABLE', open: 'AVAILABLE', high: 'AVAILABLE', low: 'AVAILABLE',
    close: 'AVAILABLE', volume: 'AVAILABLE', close_time: 'AVAILABLE', confirmed: 'NOT_PROVIDED_BY_SOURCE',
  },
  timestamp_semantics: 'VENDOR_RAW_UNVERIFIED', last_bar_status: 'UNCONFIRMED_UNVERIFIED',
  market_status: 'ALWAYS_OPEN', delay_status: 'UNKNOWN', quality_status: 'UNKNOWN',
  observation_only: true, received_at: '2026-11-25T15:39:00Z',
  disclosure: '加密平台公开接口标的，非真实股票；K 线为公开接口 REST 快照，仅供观察。',
  warnings: ['K 线为观察快照，实时时效、授权与源独立性尚未验收', '最后一根 K 线可能仍在形成'],
  checked_at: '2026-11-25T15:39:00Z',
}

function panel(authenticated = false) {
  return mount(ExchangeCandlePanel, { props: { symbol: SYMBOL, authenticated } })
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.resetAllMocks()
  vi.mocked(api.getExchangeQuotes).mockResolvedValue(quotesResponse)
  vi.mocked(api.refreshExchangeQuotes).mockResolvedValue(quotesResponse)
  vi.mocked(api.getExchangeCandles).mockResolvedValue(candleResponse)
  vi.mocked(api.refreshExchangeCandles).mockResolvedValue(candleResponse)
})

describe('币股报价表格的 K 线入口', () => {
  it('每行提供 K 线按钮并把标的交给页面', async () => {
    const wrapper = mount(ExchangeQuoteTable, { props: { quotes: [quote], selectedSymbol: '' } })
    const button = wrapper.find(`[data-testid="cx-kline-${SYMBOL}"]`)
    expect(button.exists()).toBe(true)
    await button.trigger('click')
    expect(wrapper.emitted('select')?.[0]).toEqual([SYMBOL])
    const active = mount(ExchangeQuoteTable, { props: { quotes: [quote], selectedSymbol: SYMBOL } })
    expect(active.find(`[data-testid="cx-kline-${SYMBOL}"]`).text()).toContain('收起')
    wrapper.unmount(); active.unmount()
  })
})

describe('币股 K 线面板', () => {
  it('只读 GET 渲染披露、警告、元信息与字段可用性', async () => {
    const wrapper = panel()
    await flushPromises()
    expect(api.getExchangeCandles).toHaveBeenCalledWith(SYMBOL, '1m', 120, expect.anything())
    expect(wrapper.find('[data-testid="cx-candle-disclosure"]').text()).toContain('REST 快照')
    expect(wrapper.find('[data-testid="cx-candle-warnings"]').text()).toContain('最后一根')
    expect(wrapper.find('[data-testid="cx-candle-meta"]').text()).toContain('1m')
    expect(wrapper.find('[data-testid="cx-candle-meta"]').text()).toContain('未核验是否已收盘')
    expect(wrapper.find('[data-testid="cx-candle-availability"]').text()).toContain('已收盘确认：源未提供')
    expect(wrapper.find('[data-testid="cx-candle-chart"]').exists()).toBe(true)
    expect(wrapper.text()).not.toContain('日涨跌幅')
    wrapper.unmount()
  })

  it('切换周期自动重查且带上新参数，不沿用旧图', async () => {
    const wrapper = panel()
    await flushPromises()
    await wrapper.find('[data-testid="cx-candle-interval"]').setValue('5m')
    await flushPromises()
    expect(vi.mocked(api.getExchangeCandles).mock.calls.at(-1)?.[1]).toBe('5m')
    wrapper.unmount()
  })

  it('强制刷新未验证 Token 时禁用，验证后走鉴权 POST', async () => {
    const wrapper = panel(false)
    await flushPromises()
    const buttons = wrapper.findAll('button')
    const refresh = buttons.find(item => item.text().includes('强制刷新 K 线'))!
    expect(refresh.attributes('disabled')).toBeDefined()
    await wrapper.setProps({ authenticated: true })
    await flushPromises()
    expect(refresh.attributes('disabled')).toBeUndefined()
    await refresh.trigger('click')
    await flushPromises()
    expect(api.refreshExchangeCandles).toHaveBeenCalledWith(
      { symbol: SYMBOL, interval: '1m', limit: 120 }, expect.anything(),
    )
    wrapper.unmount()
  })

  it('响应标的或周期不一致时拒绝渲染，不静默展示别处数据', async () => {
    vi.mocked(api.getExchangeCandles).mockResolvedValueOnce({ ...candleResponse, symbol: 'CX:BITGET:PERP:NVDAUSDT' })
    const wrapper = panel()
    await flushPromises()
    expect(wrapper.find('[data-testid="cx-candle-error"]').text()).toContain('不一致')
    expect(wrapper.find('[data-testid="cx-candle-chart"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('空 bars 明确提示不补零、不拼接', async () => {
    vi.mocked(api.getExchangeCandles).mockResolvedValueOnce({ ...candleResponse, bars: [] })
    const wrapper = panel()
    await flushPromises()
    expect(wrapper.text()).toContain('不补零、不拼接、不伪造')
    expect(wrapper.find('[data-testid="cx-candle-chart"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('页面点击行内 K 线后同页展开面板，不新增路由跳转', async () => {
    const wrapper = mount(ExchangeQuotesPage, { global: { plugins: [createPinia()] } })
    await wrapper.findAll('form')[0]!.trigger('submit')
    await flushPromises()
    expect(wrapper.find('[data-testid="cx-candle-panel"]').exists()).toBe(false)
    await wrapper.find(`[data-testid="cx-kline-${SYMBOL}"]`).trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="cx-candle-panel"]').exists()).toBe(true)
    expect(api.getExchangeCandles).toHaveBeenCalled()
    expect(api.getExchangeQuotes).toHaveBeenCalled()
    wrapper.unmount()
  })

  it('快捷周期按钮切换后自动重查并更新选中态', async () => {
    const wrapper = panel()
    await flushPromises()
    const dayBtn = wrapper.find('[data-testid="cx-interval-pill-1d"]')
    expect(dayBtn.exists()).toBe(true)
    await dayBtn.trigger('click')
    await flushPromises()
    expect(vi.mocked(api.getExchangeCandles).mock.calls.at(-1)?.[1]).toBe('1d')
    expect(dayBtn.attributes('aria-pressed')).toBe('true')
    wrapper.unmount()
  })
})

describe('K 线展示格式化（时间轴、成交量简写、价格精度与区间涨跌）', () => {
  it('日线轴刻度仅显示 YYYY-MM-DD，分钟线显示 MM-DD HH:mm 避免重叠', () => {
    // 2026-11-25T15:38:00Z = 北京 2026-11-25 23:38
    const epoch = 1795621080
    expect(formatAxisTick(epoch, '1d')).toBe('2026-11-25')
    expect(formatAxisTick(epoch, '1m')).toBe('11-25 23:38')
    expect(formatReadoutTime(epoch, '1d')).toBe('2026-11-25 GMT+8')
    expect(formatReadoutTime(epoch, '15m')).toBe('2026-11-25 23:38 GMT+8')
  })

  it('成交量支持万/亿去尾零简写与完整数值，空值不补零', () => {
    expect(formatCompactVolume('16585.33')).toBe('1.66 万')
    expect(formatCompactVolume('200000000')).toBe('2 亿')
    expect(formatCompactVolume('950.50')).toBe('950.5')
    expect(formatCompactVolume(null)).toBe('—')
    expect(formatFullVolume('16585.3300')).toBe('16,585.33')
    expect(formatFullVolume(null)).toBe('—')
  })

  it('价格小数位自适应与单根涨跌幅/振幅计算准确', () => {
    expect(inferPricePrecision(candleResponse.bars)).toEqual({ precision: 2, minMove: 0.01 })
    const metrics = barMetrics(candleResponse.bars[1]!)
    expect(metrics.direction).toBe('up')
    expect(metrics.pctText).toBe('+0.06%')
    expect(metrics.amplitudeText).toBe('0.15%')
  })
})
