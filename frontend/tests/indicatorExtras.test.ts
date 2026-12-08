import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { reactive } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import HistoryPage from '../src/modules/market/views/HistoryPage.vue'
import HistoryChart from '../src/modules/market/components/HistoryChart.vue'
import type { DailyIndicatorsResponse, HistoryResponse } from '../src/modules/market/types'
type Series = { kind: string; pane: number; options: Record<string, unknown>; setData: ReturnType<typeof vi.fn>; applyOptions: ReturnType<typeof vi.fn>; createPriceLine: ReturnType<typeof vi.fn> }
const chart = vi.hoisted(() => ({ series: [] as Series[], removeSeries: vi.fn() }))
const route = reactive<{ query: { symbol?: string } }>({ query: {} })
vi.mock('vue-router', () => ({ useRoute: () => route, useRouter: () => ({ push: async (value: { query: { symbol?: string } }) => { route.query = value.query } }) }))
vi.mock('lightweight-charts', () => ({
  createSeriesMarkers: () => ({ setMarkers: vi.fn() }),
  CandlestickSeries: 'candlestick', HistogramSeries: 'histogram', LineSeries: 'line', ColorType: { Solid: 'solid' },
  createChart: () => ({ addSeries: (kind: string, options: Record<string, unknown>, pane = 0) => { const series = { kind, pane, options, setData: vi.fn(), applyOptions: vi.fn(), createPriceLine: vi.fn(), coordinateToPrice: () => 100, priceToCoordinate: () => 40 }; chart.series.push(series); return series }, removeSeries: chart.removeSeries, panes: () => [{ setStretchFactor: vi.fn() }, { setHeight: vi.fn(), setStretchFactor: vi.fn() }, { setHeight: vi.fn(), setStretchFactor: vi.fn() }], priceScale: () => ({ width: () => 60 }), subscribeCrosshairMove: vi.fn(), subscribeClick: vi.fn(), timeScale: () => ({ fitContent: vi.fn(), subscribeVisibleLogicalRangeChange: () => undefined, getVisibleLogicalRange: () => null, timeToCoordinate: () => 80 }), remove: vi.fn(), resize: vi.fn() }),
}))
vi.mock('naive-ui', () => ({
  NButton: { props: ['disabled', 'attrType'], template: '<button :disabled="disabled" :type="attrType || \'button\'"><slot /></button>' },
  NInput: { props: ['value'], emits: ['update:value'], template: '<input :value="value" @input="$emit(\'update:value\', $event.target.value)" />' },
  NSelect: { props: ['value', 'options'], emits: ['update:value'], template: '<select :value="value"><option v-for="option in options" :key="option.value" :value="option.value">{{ option.label }}</option></select>' },
  NAlert: { template: '<div><slot /></div>' },
}))
vi.mock('../src/modules/indicators/components/IndicatorProfilePanel.vue', () => ({ default: { template: '<div />' } }))
const bars = [{ date: '2026-11-19', open: '100', high: '102', low: '99', close: '101', volume: '10' }, { date: '2026-11-20', open: '101', high: '103', low: '100', close: '102', volume: '20' }]
const history: HistoryResponse = { symbol: 'US:AAPL', market: 'US', currency: 'USD', source: 'tencent_history_public', adjustment: 'raw', period: 'day', bars, requested_limit: 120, actual_count: 2, latest_date: '2026-11-20', earliest_date: '2026-11-19', checked_at: '2026-11-22T08:00:00Z', data_as_of: '2026-11-20', observation_only: true, warnings: [], history_complete: true, coverage_reason: '' }
const points = [{ date: bars[0]!.date, ma: null, dif: null, dea: null, macd: null, k: null, d: null, j: null, atr: null }, { date: bars[1]!.date, ma: '101', dif: '0.1', dea: '0.05', macd: '0.1', k: '51', d: '50', j: '53', atr: '3' }]
const extraPoints = [{ date: bars[0]!.date, rsi: null, boll_mid: null, boll_upper: null, boll_lower: null }, { date: bars[1]!.date, rsi: '66.6666666667', boll_mid: '101.5000000000', boll_upper: '102.5000000000', boll_lower: '100.5000000000' }]
const extras = { parameters: { rsi_period: 6, boll_period: 20, boll_multiplier: '2.5' }, algorithm_version: 'daily-extras-v1' as const, parameter_hash: 'extra-hash', warmup_requested: 31, points: extraPoints, formula_notes: ['RSI 按 Wilder 递推'] }
function result(withExtras: boolean): DailyIndicatorsResponse {
  return { history, parameters: { ma_period: 10, macd_fast: 6, macd_slow: 13, macd_signal: 5, kdj_lookback: 13, kdj_k: 5, kdj_d: 5, atr_period: 14 }, algorithm_version: 'daily-v1', parameter_hash: 'hash', source_bars: 2, warmup_bars: 0, warmup_requested: 70, visible_bars: 2, points, as_of: '2026-11-20', calculated_at: '2026-11-22T08:00:00Z', warnings: [], observation_only: true, formula_notes: [], ...(withExtras ? { extras } : {}) }
}
const fetcher = () => vi.mocked(globalThis.fetch)
const sentBody = (index: number) => JSON.parse(fetcher().mock.calls[index]![1]!.body as string)
beforeEach(() => {
  setActivePinia(createPinia()); vi.clearAllMocks(); chart.series.length = 0; route.query = {}
  vi.stubGlobal('fetch', vi.fn().mockImplementation(async (_url: string, init: RequestInit) => new Response(JSON.stringify(result('extras' in JSON.parse(init.body as string))), { status: 200 })))
  vi.stubGlobal('ResizeObserver', class { observe = vi.fn(); disconnect = vi.fn() })
})
afterEach(() => vi.unstubAllGlobals())
async function query(wrapper: ReturnType<typeof mount>) { await wrapper.find('input[aria-label="历史证券代码"]').setValue('US:AAPL'); await wrapper.find('form').trigger('submit'); await flushPromises() }
describe('RSI 与 BOLL', () => {
  it('默认不请求 extras，请求体与原先一致；勾选后才随查询提交', async () => {
    const wrapper = mount(HistoryPage); await query(wrapper)
    expect(sentBody(0)).not.toHaveProperty('extras'); expect(wrapper.find('[data-testid="extras-metadata"]').exists()).toBe(false)
    await wrapper.get('[aria-label="同时计算 RSI 与 BOLL"]').setValue(true)
    expect(fetcher()).toHaveBeenCalledTimes(1)
    await wrapper.get('[aria-label="RSI 周期"]').setValue('6'); await wrapper.get('[aria-label="BOLL 倍数"]').setValue(' 2.5 ')
    await wrapper.find('form').trigger('submit'); await flushPromises()
    expect(sentBody(1).extras).toEqual({ rsi_period: 6, boll_period: 20, boll_multiplier: '2.5' })
    const metadata = wrapper.get('[data-testid="extras-metadata"]').text()
    expect(metadata).toContain('RSI 6'); expect(metadata).toContain('BOLL 20 / 2.5'); expect(metadata).toContain('daily-extras-v1')
    expect(wrapper.text()).toContain('extra-hash'); wrapper.unmount()
  })
  it('参数非法时不发请求并给出原因', async () => {
    const wrapper = mount(HistoryPage); await wrapper.find('input[aria-label="历史证券代码"]').setValue('US:AAPL')
    await wrapper.get('[aria-label="同时计算 RSI 与 BOLL"]').setValue(true)
    for (const [label, value, message] of [['RSI 周期', '1', '2–120'], ['BOLL 倍数', '5.5', '0.1–5'], ['BOLL 倍数', '2.123', '最多两位小数'], ['BOLL 倍数', '1e1', '0.1–5']] as const) {
      await wrapper.get(`[aria-label="${label}"]`).setValue(value)
      expect(wrapper.get('.parameter-error').text()).toContain(message)
      await wrapper.find('form').trigger('submit'); await flushPromises()
      await wrapper.get(`[aria-label="${label}"]`).setValue(label === 'RSI 周期' ? '14' : '2')
    }
    expect(fetcher()).not.toHaveBeenCalled(); wrapper.unmount()
  })
  it('请求了 extras 但响应缺失或未对齐时拒绝绘图', async () => {
    const wrapper = mount(HistoryPage); await wrapper.get('[aria-label="同时计算 RSI 与 BOLL"]').setValue(true)
    fetcher().mockImplementationOnce(async () => new Response(JSON.stringify(result(false)), { status: 200 }))
    await query(wrapper); expect(wrapper.text()).toContain('响应未包含对应数据'); expect(chart.series).toHaveLength(0)
    fetcher().mockImplementationOnce(async () => new Response(JSON.stringify({ ...result(false), extras: { ...extras, points: [extraPoints[1], extraPoints[0]] } }), { status: 200 }))
    await wrapper.find('form').trigger('submit'); await flushPromises()
    expect(wrapper.text()).toContain('RSI/BOLL 数据格式异常或日期未对齐'); expect(chart.series).toHaveLength(0); wrapper.unmount()
  })
  it('图表在主图叠加三条 BOLL，RSI 作为第四个副图标签，空值不画成零', async () => {
    const wrapper = mount(HistoryChart, { props: { bars, points, parameters: result(false).parameters, extraPoints, extraParameters: extras.parameters } })
    const boll = chart.series.filter(series => series.kind === 'line' && series.pane === 0 && series.options.lastValueVisible === false)
    expect(boll).toHaveLength(3); expect(boll[0]!.setData.mock.calls[0]![0]).toEqual([{ time: '2026-11-19' }, { time: '2026-11-20', value: 102.5 }])
    expect(wrapper.findAll('[role="tab"]').map(tab => tab.text())).toEqual(['MACD', 'KDJ', 'ATR', 'RSI'])
    expect(wrapper.text()).toContain('BOLL 20/2.5'); expect(wrapper.text()).toContain('BOLL上 102.5000000000')
    await wrapper.findAll('[role="tab"]')[3]!.trigger('click')
    const rsi = chart.series.at(-1)!
    expect(rsi.pane).toBe(2); expect(rsi.setData.mock.calls[0]![0]).toEqual([{ time: '2026-11-19' }, { time: '2026-11-20', value: 66.6666666667 }])
    expect(rsi.createPriceLine.mock.calls.map(call => call[0].price)).toEqual([30, 70]); expect(wrapper.text()).toContain('RSI 66.6666666667')
    await wrapper.get('[aria-label="显示 BOLL"]').setValue(false)
    expect(boll.every(series => series.applyOptions.mock.calls.at(-1)![0].visible === false)).toBe(true); expect(wrapper.text()).not.toContain('BOLL上'); wrapper.unmount()
  })
  it('未提供 extras 时图表保持原有三个副图标签且不新增主图线', () => {
    const wrapper = mount(HistoryChart, { props: { bars, points, parameters: result(false).parameters } })
    expect(wrapper.findAll('[role="tab"]').map(tab => tab.text())).toEqual(['MACD', 'KDJ', 'ATR'])
    expect(chart.series.filter(series => series.kind === 'line' && series.pane === 0)).toHaveLength(1); expect(wrapper.find('[aria-label="显示 BOLL"]').exists()).toBe(false); wrapper.unmount()
  })
})
