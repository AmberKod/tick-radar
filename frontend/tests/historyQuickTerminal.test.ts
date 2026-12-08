import { describe, expect, it, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import HistoryPage from '../src/modules/market/views/HistoryPage.vue'
import QuickPriceAlertModal from '../src/modules/market/components/QuickPriceAlertModal.vue'
import { useAuthStore } from '../src/modules/auth/stores/auth'

const getHistoryMock = vi.fn()
const getIndicatorsMock = vi.fn()
const getGroupsMock = vi.fn()
const getItemsMock = vi.fn()
const searchSecuritiesMock = vi.fn()
const createRuleMock = vi.fn()

vi.mock('lightweight-charts', () => ({
  createSeriesMarkers: () => ({ setMarkers: vi.fn() }),
  ColorType: { Solid: 'solid' },
  CandlestickSeries: 'Candlestick',
  HistogramSeries: 'Histogram',
  LineSeries: 'Line',
  createChart: () => ({
    addSeries: () => ({
      setData: vi.fn(),
      applyOptions: vi.fn(),
      createPriceLine: vi.fn(),
      coordinateToPrice: () => 250.5,
      priceToCoordinate: () => 40,
    }),
    removeSeries: vi.fn(),
    panes: () => [{ setStretchFactor: vi.fn(), setHeight: vi.fn() }, { setStretchFactor: vi.fn(), setHeight: vi.fn() }],
    priceScale: () => ({ width: () => 60 }), subscribeCrosshairMove: vi.fn(), subscribeClick: vi.fn(),
    timeScale: () => ({ fitContent: vi.fn(), subscribeVisibleLogicalRangeChange: () => undefined, getVisibleLogicalRange: () => null, timeToCoordinate: () => 80 }),
    resize: vi.fn(),
    remove: vi.fn(),
  }),
}))

vi.mock('../src/modules/market/api', () => ({
  getHistory: (...args: unknown[]) => getHistoryMock(...args),
  getIndicators: (...args: unknown[]) => getIndicatorsMock(...args),
  getMinuteHistory: vi.fn(),
  getMinuteIndicators: vi.fn(),
}))

vi.mock('../src/modules/watchlist/api', () => ({
  getGroups: (...args: unknown[]) => getGroupsMock(...args),
  getItems: (...args: unknown[]) => getItemsMock(...args),
}))

vi.mock('../src/modules/securities/api', () => ({
  searchSecurities: (...args: unknown[]) => searchSecuritiesMock(...args),
}))

vi.mock('../src/modules/alerts/api', () => ({
  createRule: (...args: unknown[]) => createRuleMock(...args),
}))

function sampleHistory(symbol: string, close = '230.00') {
  return {
    symbol,
    market: 'US',
    currency: 'USD',
    period: 'day',
    adjustment: 'raw',
    source: 'tencent_public',
    requested_limit: 120,
    actual_count: 2,
    history_complete: true,
    latest_date: '2026-11-27',
    data_as_of: '2026-11-27',
    checked_at: '2026-11-28T10:00:00Z',
    warnings: [],
    bars: [
      { date: '2026-11-26', open: '225', high: '231', low: '224', close: '228', volume: '10000' },
      { date: '2026-11-27', open: '228', high: '232', low: '227', close, volume: '12000' },
    ],
  }
}

describe('K 线页自选键盘切股与快速设价格预警', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    setActivePinia(createPinia())
    const auth = useAuthStore()
    auth.authenticated = true
    ;(globalThis as unknown as { ResizeObserver: unknown }).ResizeObserver = class {
      observe() {}
      disconnect() {}
    }
    getGroupsMock.mockResolvedValue({ groups: [{ id: 'g1', name: '美股', position: 0 }] })
    getItemsMock.mockResolvedValue({
      items: [
        { id: 'i1', group_id: 'g1', note: null, security: { id: 's1', symbol: 'US:AAPL', name: 'Apple', exchange: 'NASDAQ', security_type: 'STOCK', currency: 'USD' } },
        { id: 'i2', group_id: 'g1', note: null, security: { id: 's2', symbol: 'US:NVDA', name: 'NVIDIA', exchange: 'NASDAQ', security_type: 'STOCK', currency: 'USD' } },
      ],
    })
    getHistoryMock.mockImplementation((sym: string) => Promise.resolve(sampleHistory(sym)))
  })

  it('加载自选切换条并支持键盘 ArrowRight 切换下一只股票且静默预取邻股', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/market/history', component: HistoryPage }],
    })
    await router.push('/market/history?symbol=US:AAPL&indicators=off')
    await router.isReady()

    const wrapper = mount(HistoryPage, { global: { plugins: [router] } })
    await flushPromises()

    expect(wrapper.find('[data-testid="watchlist-nav-bar"]').text()).toContain('US:AAPL')
    expect(wrapper.find('[data-testid="watchlist-nav-bar"]').text()).toContain('US:NVDA')
    // 邻股 US:NVDA 已被静默预取
    expect(getHistoryMock).toHaveBeenCalledWith('US:NVDA', 120, 'raw')

    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight' }))
    await flushPromises()
    expect(router.currentRoute.value.query.symbol).toBe('US:NVDA')
    wrapper.unmount()
  })

  it('QuickPriceAlertModal 根据目标价相对收盘价自动推导方向并提交观察预警', async () => {
    searchSecuritiesMock.mockResolvedValue({
      items: [{ id: 'sec-nvda', symbol: 'US:NVDA', name: 'NVIDIA' }],
      total: 1,
      page: 1,
      page_size: 20,
    })
    createRuleMock.mockResolvedValue({ id: 'rule-1' })

    const wrapper = mount(QuickPriceAlertModal, {
      props: { show: true, symbol: 'US:NVDA', suggestedPrice: '150', referenceClose: '140' },
    })
    await flushPromises()

    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(createRuleMock).toHaveBeenCalledTimes(1)
    const body = createRuleMock.mock.calls[0]![0]
    expect(body.security_id).toBe('sec-nvda')
    expect(body.rule_type).toBe('PRICE_CROSS_UP')
    expect(body.mode).toBe('OBSERVATION')
    expect(body.threshold).toBe('150')
    expect(Number(body.reset_threshold)).toBeLessThan(150)
    expect(wrapper.emitted('created')?.[0]?.[0]).toContain('US:NVDA')
  })
})
