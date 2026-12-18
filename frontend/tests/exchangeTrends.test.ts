import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'

vi.mock('../src/modules/exchange_trends/api', () => ({
  getExchangeTrends: vi.fn(),
  refreshExchangeTrends: vi.fn(),
}))
vi.mock('../src/modules/exchange_account/api', () => ({
  getBitgetPositions: vi.fn(),
  refreshBitgetPositions: vi.fn(),
}))
vi.mock('../src/modules/exchange_quotes/api', () => ({
  getExchangeCandles: vi.fn(),
  refreshExchangeCandles: vi.fn(),
}))
vi.mock('naive-ui', () => ({
  NButton: { props: ['disabled', 'loading'], template: '<button :disabled="disabled"><slot /></button>' },
  NAlert: { template: '<div class="alert"><slot /></div>' },
}))

import ExchangeTrendsPage from '../src/modules/exchange_trends/views/ExchangeTrendsPage.vue'
import * as trendsApi from '../src/modules/exchange_trends/api'
import * as accountApi from '../src/modules/exchange_account/api'
import * as quotesApi from '../src/modules/exchange_quotes/api'
import type { ExchangeTrendsResponse } from '../src/modules/exchange_trends/types'
import { workspaceModules } from '../src/app/router/modules'

const response: ExchangeTrendsResponse = {
  venue: 'BITGET',
  product_type: 'USDT-FUTURES',
  source: 'bitget_usdt_futures_public',
  contracts: [
    {
      symbol: 'BTCUSDT',
      last_price: '100',
      mark_price: '100.05',
      index_price: '99.9',
      change_1h_pct: '5.26',
      change_24h_pct: '2.00',
      change_7d_pct: '25.00',
      high_24h: '110',
      low_24h: '80',
      open_24h: '98',
      usdt_volume_24h: '123450',
      base_volume_24h: '1234.5',
      funding_rate: '0.0001',
      open_interest: '5678.9',
      source_time_raw: '1797550000000',
      symbol_status: 'normal',
    },
    {
      symbol: 'ETHUSDT',
      last_price: '200',
      mark_price: '200.1',
      index_price: '199.9',
      change_1h_pct: '-2.00',
      change_24h_pct: '9.99',
      change_7d_pct: '-1.50',
      high_24h: '210',
      low_24h: '190',
      open_24h: '203',
      usdt_volume_24h: '100000',
      base_volume_24h: '500',
      funding_rate: '-0.0002',
      open_interest: '2000',
      source_time_raw: '1797550000000',
      symbol_status: 'normal',
    },
    {
      symbol: 'SOLUSDT',
      last_price: '50',
      mark_price: null,
      index_price: null,
      change_1h_pct: null,
      change_24h_pct: null,
      change_7d_pct: null,
      high_24h: '55',
      low_24h: '45',
      open_24h: '50',
      usdt_volume_24h: '0',
      base_volume_24h: '0',
      funding_rate: '0',
      open_interest: '0',
      source_time_raw: '1797550000000',
      symbol_status: 'normal',
    },
  ],
  anchors_1h_ready: 2,
  anchors_7d_ready: 2,
  received_at: '2026-12-18T02:00:00Z',
  attempted_at: '2026-12-18T02:00:01Z',
  cache_age_seconds: 1.5,
  quality_status: 'UNKNOWN',
  observation_only: true,
  disclosure: 'Bitget USDT 永续合约公开行情趋势观察，非真实股票；仅供观察。',
  error: null,
  warnings: ['公开接口观察快照'],
  checked_at: '2026-12-18T02:00:01Z',
}

const candles = {
  symbol: 'CX:BITGET:PERP:BTCUSDT',
  venue: 'BITGET',
  product: 'PERP',
  venue_symbol: 'BTCUSDT',
  source: 'bitget_usdt_futures_public',
  interval: '1h',
  interval_parameter: '1H',
  limit: 120,
  source_time_field: '[0] ts',
  bars: [
    {
      open_time_raw: '1797548400000',
      open_time_utc: '2026-12-18T01:00:00Z',
      open: '99',
      high: '101',
      low: '98',
      close: '100',
      volume: '10',
    },
  ],
  field_availability: {},
  timestamp_semantics: 'VENDOR_RAW_UNVERIFIED',
  last_bar_status: 'UNCONFIRMED_UNVERIFIED',
  market_status: 'ALWAYS_OPEN',
  delay_status: 'UNKNOWN',
  quality_status: 'UNKNOWN',
  observation_only: true,
  received_at: '2026-12-18T02:00:00Z',
  attempted_at: '2026-12-18T02:00:00Z',
  cache_age_seconds: 0,
  disclosure: 'K 线观察',
  error: null,
  warnings: [],
  checked_at: '2026-12-18T02:00:00Z',
}

function page() {
  return mount(ExchangeTrendsPage, {
    global: {
      stubs: {
        ExchangeCandleChart: {
          props: ['bars', 'interval'],
          template: '<div data-testid="candle-chart-stub">{{ interval }}:{{ bars.length }}</div>',
        },
      },
    },
  })
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.resetAllMocks()
  vi.mocked(trendsApi.getExchangeTrends).mockResolvedValue(response)
  vi.mocked(trendsApi.refreshExchangeTrends).mockResolvedValue(response)
  vi.mocked(accountApi.getBitgetPositions).mockResolvedValue({
    positions: [{ symbol: 'BTCUSDT' }],
  } as never)
  vi.mocked(quotesApi.getExchangeCandles).mockResolvedValue(candles as never)
})

describe('Bitget 合约趋势页', () => {
  it('导航已登记合约趋势入口', () => {
    const item = workspaceModules.find(module => module.path === '/exchange-trends')
    expect(item?.label).toBe('合约趋势')
    expect(item?.group).toBe('market')
  })

  it('渲染热力图、排行表、披露与持仓高亮置顶', async () => {
    const wrapper = page()
    await flushPromises()
    expect(trendsApi.getExchangeTrends).toHaveBeenCalledTimes(1)
    expect(wrapper.find('[data-testid="trends-disclosure"]').text()).toContain('永续合约')
    expect(wrapper.find('[data-testid="trends-heatmap"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="heatmap-tile-BTCUSDT"]').text()).toContain('+2.00%')
    expect(wrapper.find('[data-testid="heatmap-tile-BTCUSDT"]').text()).toContain('持仓')
    expect(wrapper.find('[data-testid="heatmap-tile-SOLUSDT"]').text()).toContain('—')
    const rows = wrapper.findAll('[data-testid="trend-row"]')
    expect(rows).toHaveLength(3)
    // 持仓置顶：尽管 ETH 24h 涨幅更高，BTC 仍排在首位。
    expect(rows[0]!.text()).toContain('BTCUSDT')
    expect(rows[0]!.find('[data-testid="trend-held-badge"]').exists()).toBe(true)
    expect(rows[0]!.find('[data-testid="trend-change-1h"]').text()).toBe('+5.26%')
    expect(rows[0]!.find('[data-testid="trend-change-24h"]').text()).toBe('+2.00%')
    expect(rows[0]!.find('[data-testid="trend-change-7d"]').text()).toBe('+25.00%')
    expect(rows[2]!.find('[data-testid="trend-change-1h"]').text()).toBe('—')
    expect(wrapper.find('[data-testid="trends-held-count"]').text()).toContain('1')
    wrapper.unmount()
  })

  it('切换热力图口径与仅看持仓筛选', async () => {
    const wrapper = page()
    await flushPromises()
    await wrapper.find('[data-testid="trends-metric-change_1h_pct"]').trigger('click')
    expect(wrapper.find('[data-testid="summary-up"]').text()).toBe('1')
    expect(wrapper.find('[data-testid="summary-down"]').text()).toBe('1')
    expect(wrapper.find('[data-testid="heatmap-tile-BTCUSDT"]').text()).toContain('+5.26%')
    await wrapper.find('[data-testid="trends-only-held"]').setValue(true)
    expect(wrapper.findAll('[data-testid="trend-row"]')).toHaveLength(1)
    expect(wrapper.find('[data-testid="trend-row"]').text()).toContain('BTCUSDT')
    wrapper.unmount()
  })

  it('搜索与表头排序生效', async () => {
    const wrapper = page()
    await flushPromises()
    await wrapper.find('[data-testid="trends-search"]').setValue('eth')
    expect(wrapper.findAll('[data-testid="trend-row"]')).toHaveLength(1)
    expect(wrapper.find('[data-testid="trend-row"]').text()).toContain('ETHUSDT')
    await wrapper.find('[data-testid="trends-search"]').setValue('')
    await wrapper.find('[data-testid="sort-24h"]').trigger('click')
    // 首次点击已排序键切换为升序：持仓 BTC 置顶，其后 ETH(2.00) 再 SOL(缺失排最后)。
    const rows = wrapper.findAll('[data-testid="trend-row"]')
    expect(rows[0]!.text()).toContain('BTCUSDT')
    expect(rows[1]!.text()).toContain('ETHUSDT')
    expect(rows[2]!.text()).toContain('SOLUSDT')
    wrapper.unmount()
  })

  it('点击合约方块加载详情 K 线并切换周期', async () => {
    const wrapper = page()
    await flushPromises()
    await wrapper.find('[data-testid="heatmap-tile-BTCUSDT"]').trigger('click')
    await flushPromises()
    expect(quotesApi.getExchangeCandles).toHaveBeenCalledWith(
      'CX:BITGET:PERP:BTCUSDT',
      '1h',
      120,
      expect.anything(),
    )
    expect(wrapper.find('[data-testid="trends-detail"]').text()).toContain('BTCUSDT 走势')
    expect(wrapper.find('[data-testid="candle-chart-stub"]').text()).toBe('1h:1')
    await wrapper.find('[data-testid="detail-interval-1d"]').trigger('click')
    await flushPromises()
    expect(quotesApi.getExchangeCandles).toHaveBeenLastCalledWith(
      'CX:BITGET:PERP:BTCUSDT',
      '1d',
      120,
      expect.anything(),
    )
    wrapper.unmount()
  })

  it('强制刷新走 POST 接口并展示错误信息', async () => {
    const wrapper = page()
    await flushPromises()
    await wrapper.find('[data-testid="trends-refresh"]').trigger('click')
    await flushPromises()
    expect(trendsApi.refreshExchangeTrends).toHaveBeenCalledTimes(1)
    vi.mocked(trendsApi.getExchangeTrends).mockRejectedValue(new Error('网络异常'))
    const failed = page()
    await flushPromises()
    expect(failed.find('[data-testid="trends-error"]').text()).toContain('网络异常')
    wrapper.unmount()
    failed.unmount()
  })
})
