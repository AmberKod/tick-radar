import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'

vi.mock('../src/modules/exchange_trends/api', () => ({
  getExchangeTrends: vi.fn(),
  refreshExchangeTrends: vi.fn(),
  getExchangeTrendCandidates: vi.fn(),
  addExchangeTrendCandidate: vi.fn(),
  removeExchangeTrendCandidate: vi.fn(),
}))
vi.mock('../src/modules/exchange_account/api', () => ({
  getBitgetPositions: vi.fn(),
  refreshBitgetPositions: vi.fn(),
  getBinancePositions: vi.fn(),
  refreshBinancePositions: vi.fn(),
  getPositions: vi.fn(),
  refreshPositions: vi.fn(),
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

const positionsResponse = {
  venue: 'BITGET',
  product_type: 'USDT-FUTURES',
  account_mode: 'UTA',
  source: 'bitget_usdt_futures_private',
  configured: true,
  account: {
    margin_coin: 'USDT',
    account_equity: '1000.00',
    available: '820.00',
    unrealized_pl: '15.00',
    crossed_risk_rate: '0.05',
    usdt_equity: '1000.00',
    max_transfer_out: '800.00',
    margin_ratio: '0.05',
    position_value: '180.00',
    mmr: '5.00',
    effective_equity: '1000.00',
  },
  positions: [
    {
      symbol: 'BTCUSDT',
      hold_side: 'long',
      margin_coin: 'USDT',
      total: '1.5',
      available: '1.5',
      locked: '0',
      open_price_avg: '90',
      mark_price: '100.05',
      unrealized_pl: '15.00',
      leverage: '5',
      margin_size: '30',
      position_balance: '150',
      achieved_profits: '0',
      liquidation_price: '60',
      margin_mode: 'crossed',
      pos_mode: 'one_way',
      margin_ratio: '0.05',
      profit_rate: '0.5',
      mmr: '5',
      break_even_price: '90.1',
      position_status: 'normal',
      c_time_raw: null,
      open_time_utc: null,
      u_time_raw: null,
    },
  ],
  received_at: '2026-12-18T02:00:00Z',
  attempted_at: '2026-12-18T02:00:00Z',
  cache_age_seconds: 2,
  quality_status: 'UNKNOWN',
  observation_only: true,
  disclosure: '只读持仓',
  error: null,
  warnings: [],
  checked_at: '2026-12-18T02:00:00Z',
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
        RouterLink: { props: ['to'], template: '<a :href="String(to)"><slot /></a>' },
      },
    },
  })
}

beforeEach(() => {
  localStorage.clear()
  setActivePinia(createPinia())
  vi.resetAllMocks()
  vi.mocked(trendsApi.getExchangeTrends).mockResolvedValue(response)
  vi.mocked(trendsApi.refreshExchangeTrends).mockResolvedValue(response)
  vi.mocked(trendsApi.getExchangeTrendCandidates).mockResolvedValue({
    venue: 'BITGET',
    product_type: 'USDT-FUTURES',
    candidates: [{ symbol: 'ETHUSDT', created_at: '2026-12-18T01:00:00Z' }],
    count: 1,
    checked_at: '2026-12-18T02:00:00Z',
  })
  vi.mocked(trendsApi.addExchangeTrendCandidate).mockImplementation(async (_venue: string, symbol: string) => ({
    symbol,
    created_at: '2026-12-18T02:00:00Z',
  }))
  vi.mocked(trendsApi.removeExchangeTrendCandidate).mockResolvedValue(undefined)
  vi.mocked(accountApi.getPositions).mockResolvedValue(positionsResponse as never)
  vi.mocked(quotesApi.getExchangeCandles).mockResolvedValue(candles as never)
})

describe('Bitget 合约趋势页', () => {
  it('导航已登记合约趋势入口', () => {
    const item = workspaceModules.find(module => module.path === '/exchange-trends')
    expect(item?.label).toBe('合约趋势')
    expect(item?.group).toBe('market')
  })

  it('默认展示我的持仓页签，合并持仓明细与趋势指标', async () => {
    const wrapper = page()
    await flushPromises()
    expect(trendsApi.getExchangeTrends).toHaveBeenCalledTimes(1)
    expect(trendsApi.getExchangeTrendCandidates).toHaveBeenCalledTimes(1)
    expect(wrapper.find('[data-testid="trends-tab-positions"]').classes()).toContain('active')
    expect(wrapper.find('[data-testid="tab-count-positions"]').text()).toBe('1')
    expect(wrapper.find('[data-testid="tab-count-candidates"]').text()).toBe('1')
    expect(wrapper.find('[data-testid="tab-count-all"]').text()).toBe('3')
    expect(wrapper.find('[data-testid="trends-disclosure"]').text()).toContain('永续合约')
    expect(wrapper.find('[data-testid="trends-account-strip"]').text()).toContain('统一交易账户')
    expect(wrapper.find('[data-testid="trends-account-strip"]').text()).toContain('1000.00')
    const rows = wrapper.findAll('[data-testid="trend-position-row"]')
    expect(rows).toHaveLength(1)
    const row = rows[0]!
    expect(row.text()).toContain('BTCUSDT')
    expect(row.text()).toContain('多')
    expect(row.text()).toContain('1.5')
    expect(row.text()).toContain('90')
    expect(row.text()).toContain('60')
    expect(row.find('[data-testid="trend-change-1h"]').text()).toBe('+5.26%')
    expect(row.find('[data-testid="trend-change-24h"]').text()).toBe('+2.00%')
    expect(row.find('[data-testid="trend-change-7d"]').text()).toBe('+25.00%')
    expect(row.find('[data-testid="trend-position-pl"]').text()).toBe('15.00')
    expect(wrapper.find('[data-testid="heatmap-tile-BTCUSDT"]').text()).toContain('+2.00%')
    expect(wrapper.find('[data-testid="summary-count"]').text()).toBe('1')
    wrapper.unmount()
  })

  it('我的候选页签支持搜索添加与移除候选合约', async () => {
    const wrapper = page()
    await flushPromises()
    await wrapper.find('[data-testid="trends-tab-candidates"]').trigger('click')
    expect(wrapper.find('[data-testid="trends-tab-candidates"]').classes()).toContain('active')
    const rows = wrapper.findAll('[data-testid="trend-candidate-row"]')
    expect(rows).toHaveLength(1)
    expect(rows[0]!.text()).toContain('ETHUSDT')
    expect(rows[0]!.find('[data-testid="trend-change-24h"]').text()).toBe('+9.99%')

    await wrapper.find('[data-testid="candidate-search"]').setValue('sol')
    expect(wrapper.find('[data-testid="candidate-suggestion-SOLUSDT"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="candidate-suggestion-ETHUSDT"]').exists()).toBe(false)
    await wrapper.find('[data-testid="candidate-suggestion-SOLUSDT"]').trigger('click')
    await flushPromises()
    expect(trendsApi.addExchangeTrendCandidate).toHaveBeenCalledWith('BITGET', 'SOLUSDT')
    expect(wrapper.find('[data-testid="tab-count-candidates"]').text()).toBe('2')
    expect(wrapper.findAll('[data-testid="trend-candidate-row"]')).toHaveLength(2)

    await wrapper.find('[data-testid="candidate-remove-ETHUSDT"]').trigger('click')
    await flushPromises()
    expect(trendsApi.removeExchangeTrendCandidate).toHaveBeenCalledWith('BITGET', 'ETHUSDT')
    expect(wrapper.find('[data-testid="tab-count-candidates"]').text()).toBe('1')
    expect(wrapper.find('[data-testid="trend-candidate-row"]').text()).toContain('SOLUSDT')
    wrapper.unmount()
  })

  it('全部合约页签渲染热力图与排行，支持持仓置顶、口径切换与筛选', async () => {
    const wrapper = page()
    await flushPromises()
    await wrapper.find('[data-testid="trends-tab-all"]').trigger('click')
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
    expect(wrapper.find('[data-testid="trends-all-held-count"]').text()).toContain('1')

    await wrapper.find('[data-testid="trends-metric-change_1h_pct"]').trigger('click')
    expect(wrapper.find('[data-testid="summary-up"]').text()).toBe('1')
    expect(wrapper.find('[data-testid="summary-down"]').text()).toBe('1')
    expect(wrapper.find('[data-testid="heatmap-tile-BTCUSDT"]').text()).toContain('+5.26%')
    await wrapper.find('[data-testid="trends-only-held"]').setValue(true)
    expect(wrapper.findAll('[data-testid="trend-row"]')).toHaveLength(1)
    expect(wrapper.find('[data-testid="trend-row"]').text()).toContain('BTCUSDT')
    await wrapper.find('[data-testid="trends-only-held"]').setValue(false)

    await wrapper.find('[data-testid="trends-search"]').setValue('eth')
    expect(wrapper.findAll('[data-testid="trend-row"]')).toHaveLength(1)
    expect(wrapper.find('[data-testid="trend-row"]').text()).toContain('ETHUSDT')
    expect(wrapper.find('[data-testid="trend-row"]').find('[data-testid="trend-candidate-badge"]').exists()).toBe(true)
    await wrapper.find('[data-testid="trends-search"]').setValue('')
    await wrapper.find('[data-testid="sort-24h"]').trigger('click')
    // 首次点击已排序键切换为升序：持仓 BTC 置顶，其后 ETH(2.00) 再 SOL(缺失排最后)。
    const sorted = wrapper.findAll('[data-testid="trend-row"]')
    expect(sorted[0]!.text()).toContain('BTCUSDT')
    expect(sorted[1]!.text()).toContain('ETHUSDT')
    expect(sorted[2]!.text()).toContain('SOLUSDT')
    wrapper.unmount()
  })

  it('全部合约页签可一键加入候选', async () => {
    const wrapper = page()
    await flushPromises()
    await wrapper.find('[data-testid="trends-tab-all"]').trigger('click')
    await wrapper.find('[data-testid="candidate-toggle-BTCUSDT"]').trigger('click')
    await flushPromises()
    expect(trendsApi.addExchangeTrendCandidate).toHaveBeenCalledWith('BITGET', 'BTCUSDT')
    expect(wrapper.find('[data-testid="candidate-toggle-BTCUSDT"]').text()).toBe('已候选')
    expect(wrapper.find('[data-testid="tab-count-candidates"]').text()).toBe('2')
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

  it('持仓读取失败时在持仓页签提示且不影响趋势展示', async () => {
    vi.mocked(accountApi.getPositions).mockRejectedValue(new Error('持仓接口异常'))
    const wrapper = page()
    await flushPromises()
    expect(wrapper.find('[data-testid="trends-positions-error"]').text()).toContain('持仓接口异常')
    expect(wrapper.find('[data-testid="trends-positions-empty"]').exists()).toBe(true)
    await wrapper.find('[data-testid="trends-tab-all"]').trigger('click')
    expect(wrapper.findAll('[data-testid="trend-row"]')).toHaveLength(3)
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

  it('详情抽屉展示合约摘要并支持关闭按钮、遮罩与 Esc 关闭', async () => {
    const wrapper = page()
    await flushPromises()
    await wrapper.find('[data-testid="heatmap-tile-BTCUSDT"]').trigger('click')
    await flushPromises()
    const summary = wrapper.find('[data-testid="trends-detail-summary"]')
    expect(summary.text()).toContain('最新价')
    expect(summary.text()).toContain('+2.00%')
    expect(summary.text()).toContain('持仓')
    expect(summary.text()).toContain('多')
    await wrapper.find('[data-testid="trends-detail-close"]').trigger('click')
    expect(wrapper.find('[data-testid="trends-detail"]').exists()).toBe(false)

    await wrapper.find('[data-testid="heatmap-tile-BTCUSDT"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-testid="trends-detail-mask"]').trigger('click')
    expect(wrapper.find('[data-testid="trends-detail"]').exists()).toBe(false)

    await wrapper.find('[data-testid="heatmap-tile-BTCUSDT"]').trigger('click')
    await flushPromises()
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flushPromises()
    expect(wrapper.find('[data-testid="trends-detail"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('自动刷新每 60 秒静默刷新快照与持仓，可关闭', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      const wrapper = page()
      await flushPromises()
      expect(trendsApi.getExchangeTrends).toHaveBeenCalledTimes(1)
      expect(accountApi.getPositions).toHaveBeenCalledTimes(1)
      vi.advanceTimersByTime(60_000)
      await flushPromises()
      expect(trendsApi.getExchangeTrends).toHaveBeenCalledTimes(2)
      expect(accountApi.getPositions).toHaveBeenCalledTimes(2)
      await wrapper.find('[data-testid="trends-auto-refresh"]').setValue(false)
      vi.advanceTimersByTime(120_000)
      await flushPromises()
      expect(trendsApi.getExchangeTrends).toHaveBeenCalledTimes(2)
      wrapper.unmount()
    } finally {
      vi.useRealTimers()
    }
  })

  it('全部合约支持按最新价、资金费率与持仓量排序', async () => {
    const wrapper = page()
    await flushPromises()
    await wrapper.find('[data-testid="trends-tab-all"]').trigger('click')
    await wrapper.find('[data-testid="trends-pin-held"]').setValue(false)
    const symbols = () =>
      wrapper.findAll('[data-testid="trend-row"]').map(row => row.find('strong').text())
    await wrapper.find('[data-testid="sort-last-price"]').trigger('click')
    expect(symbols()).toEqual(['ETHUSDT', 'BTCUSDT', 'SOLUSDT'])
    await wrapper.find('[data-testid="sort-funding"]').trigger('click')
    expect(symbols()).toEqual(['BTCUSDT', 'SOLUSDT', 'ETHUSDT'])
    await wrapper.find('[data-testid="sort-oi"]').trigger('click')
    expect(symbols()).toEqual(['BTCUSDT', 'ETHUSDT', 'SOLUSDT'])
    wrapper.unmount()
  })

  it('页签与涨跌口径偏好保存在本地并在重新进入时恢复', async () => {
    const wrapper = page()
    await flushPromises()
    await wrapper.find('[data-testid="trends-tab-candidates"]').trigger('click')
    await wrapper.find('[data-testid="trends-metric-change_1h_pct"]').trigger('click')
    wrapper.unmount()
    const reopened = page()
    await flushPromises()
    expect(reopened.find('[data-testid="trends-tab-candidates"]').classes()).toContain('active')
    expect(reopened.find('[data-testid="trends-metric-change_1h_pct"]').classes()).toContain('active')
    reopened.unmount()
  })

  it('候选搜索支持回车加入首个匹配合约', async () => {
    const wrapper = page()
    await flushPromises()
    await wrapper.find('[data-testid="trends-tab-candidates"]').trigger('click')
    const input = wrapper.find('[data-testid="candidate-search"]')
    await input.setValue('btc')
    await input.trigger('keydown.enter')
    await flushPromises()
    expect(trendsApi.addExchangeTrendCandidate).toHaveBeenCalledWith('BITGET', 'BTCUSDT')
    expect(wrapper.find('[data-testid="tab-count-candidates"]').text()).toBe('2')
    wrapper.unmount()
  })

  it('陈旧快照展示降级提示，持仓页签标记候选合约', async () => {
    vi.mocked(trendsApi.getExchangeTrends).mockResolvedValue({
      ...response,
      quality_status: 'STALE',
      error: null,
    })
    vi.mocked(trendsApi.getExchangeTrendCandidates).mockResolvedValue({
      venue: 'BITGET',
      product_type: 'USDT-FUTURES',
      candidates: [{ symbol: 'BTCUSDT', created_at: '2026-12-18T01:00:00Z' }],
      count: 1,
      checked_at: '2026-12-18T02:00:00Z',
    })
    const wrapper = page()
    await flushPromises()
    expect(wrapper.find('[data-testid="trends-stale"]').text()).toContain('陈旧')
    expect(wrapper.find('[data-testid="trend-position-candidate-badge"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('全量列表与热力图分批渲染，可展开与加载更多', async () => {
    const extras = Array.from({ length: 230 }, (_, index) => ({
      ...response.contracts[0]!,
      symbol: `C${String(index + 1).padStart(3, '0')}USDT`,
    }))
    vi.mocked(trendsApi.getExchangeTrends).mockResolvedValue({
      ...response,
      contracts: [...response.contracts, ...extras],
    })
    const wrapper = page()
    await flushPromises()
    await wrapper.find('[data-testid="trends-tab-all"]').trigger('click')
    expect(wrapper.findAll('[data-testid="trend-row"]')).toHaveLength(100)
    expect(wrapper.findAll('.heatmap-tile')).toHaveLength(150)
    expect(wrapper.find('[data-testid="trends-table-more"]').text()).toContain('100 / 233')
    await wrapper.find('[data-testid="trends-load-more"]').trigger('click')
    expect(wrapper.findAll('[data-testid="trend-row"]')).toHaveLength(200)
    await wrapper.find('[data-testid="trends-load-more"]').trigger('click')
    expect(wrapper.findAll('[data-testid="trend-row"]')).toHaveLength(233)
    expect(wrapper.find('[data-testid="trends-load-more"]').exists()).toBe(false)
    await wrapper.find('[data-testid="trends-heatmap-toggle"]').trigger('click')
    expect(wrapper.findAll('.heatmap-tile')).toHaveLength(233)
    await wrapper.find('[data-testid="trends-tab-leaderboard"]').trigger('click')
    expect(wrapper.findAll('[data-testid="leaderboard-row"]')).toHaveLength(50)
    expect(wrapper.find('[data-testid="leaderboard-footnote"]').text()).toContain('共 232')
    wrapper.unmount()
  })

  it('趋势排行榜按周期展示涨幅榜与跌幅榜名次，并支持行内加候选', async () => {
    const wrapper = page()
    await flushPromises()
    await wrapper.find('[data-testid="trends-tab-leaderboard"]').trigger('click')
    expect(wrapper.find('[data-testid="trends-heatmap-panel"]').exists()).toBe(false)
    let rows = wrapper.findAll('[data-testid="leaderboard-row"]')
    // 24h 涨幅榜：ETH +9.99 第一、BTC +2.00 第二，SOL 缺失不参与。
    expect(rows).toHaveLength(2)
    expect(rows[0]!.find('strong').text()).toBe('ETHUSDT')
    expect(rows[0]!.find('[data-testid="leaderboard-rank"]').text()).toBe('1')
    expect(rows[1]!.find('strong').text()).toBe('BTCUSDT')
    expect(rows[1]!.find('[data-testid="leaderboard-rank"]').text()).toBe('2')
    expect(wrapper.find('[data-testid="tab-count-leaderboard"]').text()).toBe('2')
    expect(wrapper.find('[data-testid="leaderboard-stats"]').text()).toContain('榜首')
    expect(wrapper.find('[data-testid="leaderboard-stats"]').text()).toContain('ETHUSDT')
    expect(wrapper.find('[data-testid="leaderboard-footnote"]').text()).toContain('不参与排名')

    // 24h 跌幅榜：样本中没有下跌合约，展示空态。
    await wrapper.find('[data-testid="leaderboard-mode-losers"]').trigger('click')
    expect(wrapper.findAll('[data-testid="leaderboard-row"]')).toHaveLength(0)
    expect(wrapper.find('[data-testid="leaderboard-empty"]').text()).toContain('没有下跌合约')

    // 切换 1h 口径：跌幅榜 ETH -2.00%，涨幅榜 BTC +5.26%。
    await wrapper.find('[data-testid="trends-metric-change_1h_pct"]').trigger('click')
    rows = wrapper.findAll('[data-testid="leaderboard-row"]')
    expect(rows).toHaveLength(1)
    expect(rows[0]!.find('strong').text()).toBe('ETHUSDT')
    expect(rows[0]!.find('[data-testid="trend-change-1h"]').text()).toBe('-2.00%')
    await wrapper.find('[data-testid="leaderboard-mode-gainers"]').trigger('click')
    rows = wrapper.findAll('[data-testid="leaderboard-row"]')
    expect(rows).toHaveLength(1)
    expect(rows[0]!.find('strong').text()).toBe('BTCUSDT')
    expect(rows[0]!.find('[data-testid="trend-change-1h"]').text()).toBe('+5.26%')

    await wrapper.find('[data-testid="candidate-toggle-BTCUSDT"]').trigger('click')
    await flushPromises()
    expect(trendsApi.addExchangeTrendCandidate).toHaveBeenCalledWith('BITGET', 'BTCUSDT')
    wrapper.unmount()
  })

  it('趋势排行榜周期列带排序箭头，点击切换口径与方向', async () => {
    const wrapper = page()
    await flushPromises()
    await wrapper.find('[data-testid="trends-tab-leaderboard"]').trigger('click')
    expect(wrapper.find('[data-testid="leaderboard-sort-24h"]').text()).toContain('↓')
    expect(wrapper.find('[data-testid="leaderboard-sort-1h"]').text()).toContain('⇅')

    // 点击 1 小时列：切到 1h 口径，保持涨幅榜，箭头变为 ↓。
    await wrapper.find('[data-testid="leaderboard-sort-1h"]').trigger('click')
    let rows = wrapper.findAll('[data-testid="leaderboard-row"]')
    expect(rows).toHaveLength(1)
    expect(rows[0]!.find('strong').text()).toBe('BTCUSDT')
    expect(wrapper.find('[data-testid="leaderboard-sort-1h"]').text()).toContain('↓')
    expect(wrapper.find('[data-testid="leaderboard-sort-24h"]').text()).toContain('⇅')

    // 再次点击 1 小时列：切换为跌幅榜，箭头变为 ↑。
    await wrapper.find('[data-testid="leaderboard-sort-1h"]').trigger('click')
    rows = wrapper.findAll('[data-testid="leaderboard-row"]')
    expect(rows).toHaveLength(1)
    expect(rows[0]!.find('strong').text()).toBe('ETHUSDT')
    expect(wrapper.find('[data-testid="leaderboard-sort-1h"]').text()).toContain('↑')
    expect(wrapper.find('[data-testid="leaderboard-mode-losers"]').attributes('aria-pressed')).toBe('true')
    wrapper.unmount()
  })
})

describe('合约趋势页交易所切换', () => {
  const binanceResponse: ExchangeTrendsResponse = {
    ...response,
    venue: 'BINANCE',
    product_type: 'USDM-PERPETUAL',
    source: 'binance_usdm_futures_public',
    contracts: response.contracts.map(item => ({ ...item, symbol: item.symbol === 'BTCUSDT' ? 'NVDAUSDT' : item.symbol })),
  }

  beforeEach(() => {
    vi.mocked(trendsApi.getExchangeTrends).mockImplementation(async venue => (venue === 'BINANCE' ? binanceResponse : response))
    vi.mocked(trendsApi.getExchangeTrendCandidates).mockImplementation(async venue => ({
      venue,
      product_type: venue === 'BINANCE' ? 'USDM-PERPETUAL' : 'USDT-FUTURES',
      candidates: venue === 'BINANCE' ? [] : [{ symbol: 'ETHUSDT', created_at: '2026-12-18T01:00:00Z' }],
      count: venue === 'BINANCE' ? 0 : 1,
      checked_at: '2026-12-18T02:00:00Z',
    }))
  })

  it('切换币安后趋势、候选池与 K 线均跟随币安，并持久化选择', async () => {
    const wrapper = page()
    await flushPromises()
    expect(trendsApi.getExchangeTrends).toHaveBeenLastCalledWith('BITGET', expect.anything())
    expect(trendsApi.getExchangeTrendCandidates).toHaveBeenLastCalledWith('BITGET', expect.anything())
    await wrapper.find('[data-testid="trends-venue-binance"]').trigger('click')
    await flushPromises()
    expect(trendsApi.getExchangeTrends).toHaveBeenLastCalledWith('BINANCE', expect.anything())
    expect(trendsApi.getExchangeTrendCandidates).toHaveBeenLastCalledWith('BINANCE', expect.anything())
    expect(accountApi.getPositions).toHaveBeenLastCalledWith('BINANCE', expect.anything())
    expect(localStorage.getItem('trends:venue:v1')).toBe('BINANCE')
    await wrapper.find('[data-testid="trends-tab-all"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-testid="heatmap-tile-NVDAUSDT"]').trigger('click')
    await flushPromises()
    expect(quotesApi.getExchangeCandles).toHaveBeenLastCalledWith(
      'CX:BINANCE:PERP:NVDAUSDT',
      '1h',
      120,
      expect.anything(),
    )
    await wrapper.find('[data-testid="candidate-toggle-NVDAUSDT"]').trigger('click')
    await flushPromises()
    expect(trendsApi.addExchangeTrendCandidate).toHaveBeenLastCalledWith('BINANCE', 'NVDAUSDT')
    wrapper.unmount()
  })

  it('重新进入时恢复上次选择的交易所', async () => {
    localStorage.setItem('trends:venue:v1', 'BINANCE')
    const wrapper = page()
    await flushPromises()
    expect(trendsApi.getExchangeTrends).toHaveBeenLastCalledWith('BINANCE', expect.anything())
    expect(wrapper.find('[data-testid="trends-venue-binance"]').attributes('aria-selected')).toBe('true')
    wrapper.unmount()
  })

  it('双向持仓下正确区分多空行、点击空单展示空单抽屉且缺杠杆不显示 nullx（P1 回归）', async () => {
    vi.mocked(accountApi.getPositions).mockResolvedValue({
      ...positionsResponse,
      venue: 'BITGET' as const,
      spot_balances: [],
      positions: [
        {
          ...positionsResponse.positions[0]!,
          symbol: 'BTCUSDT',
          hold_side: 'long',
          unrealized_pl: '12.5',
          leverage: '20',
          position_amt: null,
          notional: null,
        },
        {
          ...positionsResponse.positions[0]!,
          symbol: 'BTCUSDT',
          hold_side: 'short',
          unrealized_pl: '-8.8',
          leverage: null,
          position_amt: null,
          notional: null,
        },
      ],
    } as never)
    const wrapper = page()
    await flushPromises()
    const rows = wrapper.findAll('[data-testid="trend-position-row"]')
    expect(rows).toHaveLength(2)
    expect(wrapper.text()).not.toContain('nullx')
    // 点击空单行的 K 线按钮，抽屉应展示空单（-8.8）而不是永远落到第一条多单
    await rows[1]!.find('[data-testid="trend-kline-BTCUSDT"]').trigger('click')
    await flushPromises()
    const drawerPos = wrapper.find('.drawer-position')
    expect(drawerPos.exists()).toBe(true)
    expect(drawerPos.text()).toContain('空')
    expect(drawerPos.text()).toContain('-8.8')
    wrapper.unmount()
  })
})
