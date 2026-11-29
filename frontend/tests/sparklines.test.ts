import { beforeEach, describe, expect, it, vi } from 'vitest'
import { computed, defineComponent } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import QuoteSparkline from '../src/modules/market/components/QuoteSparkline.vue'
import QuoteTable from '../src/modules/market/components/QuoteTable.vue'
import GroupSummaryBar from '../src/modules/market/components/GroupSummaryBar.vue'
import { useSparklines } from '../src/modules/market/composables/useSparklines'
import type { QuoteDTO, SparklineItem } from '../src/modules/market/types'
import * as api from '../src/modules/market/api'

vi.mock('../src/modules/market/api', () => ({ getSparklines: vi.fn() }))
vi.mock('vue-router', () => ({ RouterLink: { name: 'RouterLink', props: ['to'], template: '<a><slot /></a>' } }))

const baseQuote: QuoteDTO = {
  symbol: 'US:AMD', name: 'AMD', market: 'US', currency: 'USD', currency_basis: 'MARKET_METADATA',
  timestamp_semantics: 'VENDOR_UPDATE_UNVERIFIED', timestamp_timezone_basis: 'UNKNOWN', source: 'finnhub_ws',
  fallback_used: false, provider_symbol: 'usAMD', price: '100', prev_close: '99', change: null, change_percent: null,
  market_timestamp: null, source_time_raw: null, received_at: null, cache_age_seconds: null,
  source_time_status: 'UNKNOWN', market_status: 'UNKNOWN', market_state: 'UNKNOWN', market_state_reason: '',
  market_state_basis: 'UNAVAILABLE', delay_status: 'UNKNOWN', quality_status: 'UNKNOWN', error: null,
  observation_only: true, warnings: [],
}

function sparkline(points: Array<[string, string]>, percent = '1.5000'): SparklineItem & { points: NonNullable<SparklineItem['points']> } {
  return {
    symbol: 'US:AMD', market: 'US', currency: 'USD', source: 'tencent_history_public',
    points: points.map(([date, close]) => ({ date, close })), point_count: points.length,
    first_close: points[0]?.[1] ?? null, last_close: points.at(-1)?.[1] ?? null,
    period_change_percent: percent, cached: false, error: null,
  }
}

beforeEach(() => { vi.clearAllMocks() })

describe('迷你走势图', () => {
  it('上涨用红色、下跌用绿色，并按收盘生成折线', () => {
    const up = mount(QuoteSparkline, { props: { points: sparkline([['2026-11-20', '100'], ['2026-11-21', '105']]).points, symbol: 'US:AMD', changePercent: '5.0000' } })
    const line = up.find('path:last-of-type')
    expect(line.attributes('stroke')).toBe('#d03050')
    expect(line.attributes('d')).toContain('M0.00')
    expect(up.find('.quote-sparkline').attributes('title')).toContain('2 个交易日')
    up.unmount()
    const down = mount(QuoteSparkline, { props: { points: sparkline([['2026-11-20', '100'], ['2026-11-21', '95']], '-5.0000').points } })
    expect(down.find('path:last-of-type').attributes('stroke')).toBe('#16804a')
    down.unmount()
  })

  it('可用点不足两点时显示占位而不画线', () => {
    const wrapper = mount(QuoteSparkline, { props: { points: [] } })
    expect(wrapper.find('svg').exists()).toBe(false)
    expect(wrapper.text()).toContain('—')
    wrapper.unmount()
  })

  it('报价表在提供走势时才新增列，缺失行显示占位', () => {
    const plain = mount(QuoteTable, { props: { quotes: [baseQuote] } })
    expect(plain.text()).not.toContain('近20日')
    plain.unmount()

    const wrapper = mount(QuoteTable, {
      props: {
        quotes: [{ ...baseQuote, change_percent: '2.0000' }],
        sparklines: { 'US:AMD': sparkline([['2026-11-20', '100'], ['2026-11-21', '102']]) },
      },
    })
    expect(wrapper.text()).toContain('近20日')
    expect(wrapper.find('[data-testid="quote-sparkline"] svg').exists()).toBe(true)
    wrapper.unmount()

    const missing = mount(QuoteTable, { props: { quotes: [baseQuote], sparklines: {} } })
    expect(missing.find('[data-testid="quote-sparkline"]').text()).toContain('—')
    missing.unmount()
  })
})

describe('分组概览与异动雷达', () => {
  it('统计涨跌家数、等权平均与异动榜，不伪造缺失数据', () => {
    const quotes: QuoteDTO[] = [
      { ...baseQuote, symbol: 'US:AMD', change_percent: '5.0000' },
      { ...baseQuote, symbol: 'US:IWM', change_percent: '-4.0000' },
      { ...baseQuote, symbol: 'US:AAPL', change_percent: '1.0000' },
      { ...baseQuote, symbol: 'US:NVDA', change_percent: '0' },
      { ...baseQuote, symbol: 'US:TSLA', change_percent: null, price: null, quality_status: 'UNAVAILABLE' },
    ]
    const wrapper = mount(GroupSummaryBar, { props: { quotes } })
    const text = wrapper.text()
    expect(text).toContain('上涨 2')
    expect(text).toContain('下跌 1')
    expect(text).toContain('平盘 1')
    expect(wrapper.find('[data-testid="group-summary-average"]').text()).toContain('+0.50%')
    expect(text).toContain('覆盖 4 / 5 只')
    const movements = wrapper.find('[data-testid="group-movements"]').text()
    expect(movements).toContain('US:AMD +5.00%')
    expect(movements).toContain('US:IWM -4.00%')
    expect(movements).not.toContain('US:AAPL')
    wrapper.unmount()
  })

  it('全部不可用时明确提示，不生成 0% 汇总', () => {
    const wrapper = mount(GroupSummaryBar, { props: { quotes: [{ ...baseQuote, price: null, change_percent: null }] } })
    expect(wrapper.text()).toContain('暂不生成分组汇总')
    expect(wrapper.text()).not.toContain('等权平均 0.00%')
    wrapper.unmount()
  })
})

describe('走势批量拉取', () => {
  const Harness = defineComponent({
    props: { symbols: { type: Array, required: true }, enabled: { type: Boolean, default: true } },
    setup(props) {
      const symbols = computed(() => props.symbols as string[])
      const enabled = computed(() => props.enabled)
      const { items, error } = useSparklines(symbols, enabled, 10)
      return { items, error }
    },
    template: '<div><span v-for="(item, symbol) in items" :key="symbol" class="item">{{ symbol }}</span><span v-if="error" class="err">{{ error }}</span></div>',
  })

  it('去重、限制 20 只并按返回填充映射', async () => {
    vi.useFakeTimers()
    vi.mocked(api.getSparklines).mockResolvedValue({ items: [sparkline([['2026-11-20', '100'], ['2026-11-21', '101']])], checked_at: '', observation_only: true, warnings: [] })
    const wrapper = mount(Harness, { props: { symbols: Array.from({ length: 25 }, (_, index) => `US:S${index % 22}`) } })
    await vi.advanceTimersByTimeAsync(300)
    await flushPromises()
    expect(api.getSparklines).toHaveBeenCalledTimes(1)
    const [list, points] = vi.mocked(api.getSparklines).mock.calls[0]!
    expect(list).toHaveLength(20)
    expect(new Set(list).size).toBe(20)
    expect(points).toBe(10)
    expect(wrapper.findAll('.item')).toHaveLength(1)
    wrapper.unmount()
    vi.useRealTimers()
  })

  it('未启用时不请求', async () => {
    vi.useFakeTimers()
    const wrapper = mount(Harness, { props: { symbols: ['US:AMD'], enabled: false } })
    await vi.advanceTimersByTimeAsync(400)
    expect(api.getSparklines).not.toHaveBeenCalled()
    wrapper.unmount()
    vi.useRealTimers()
  })
})
