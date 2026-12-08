import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { reactive } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import HistoryPage from '../src/modules/market/views/HistoryPage.vue'
import HistoryChart from '../src/modules/market/components/HistoryChart.vue'
import { setAccessToken } from '../src/shared/api/client'
import type { HistoryResponse } from '../src/modules/market/types'
const chart = vi.hoisted(() => ({ remove: vi.fn(), resize: vi.fn(), fitContent: vi.fn(), setData: vi.fn(), hover: vi.fn(), click: vi.fn(), disconnect: vi.fn(), observe: vi.fn() }))
const routing = vi.hoisted(() => ({ push: vi.fn() }))
const route = reactive<{ query: { symbol?: string; indicators?: string } }>({ query: {} })
vi.mock('vue-router', () => ({ useRoute: () => route, useRouter: () => routing }))
vi.mock('lightweight-charts', () => ({
  createSeriesMarkers: () => ({ setMarkers: vi.fn() }),
  CandlestickSeries: 'candlestick', HistogramSeries: 'histogram', ColorType: { Solid: 'solid' },
  createChart: () => ({ addSeries: () => ({ setData: chart.setData, coordinateToPrice: (y: number) => 200 - y, priceToCoordinate: (price: number) => 200 - price }), panes: () => [{ setStretchFactor: vi.fn() }, { setHeight: vi.fn(), setStretchFactor: vi.fn() }], priceScale: () => ({ width: () => 60 }), subscribeCrosshairMove: chart.hover, subscribeClick: chart.click, timeScale: () => ({ fitContent: chart.fitContent, subscribeVisibleLogicalRangeChange: () => undefined, getVisibleLogicalRange: () => null, timeToCoordinate: (time: unknown) => String(time) === '2026-11-21' ? 120 : 80, coordinateToTime: (x: number) => x >= 100 ? '2026-11-21' : '2026-11-20' }), remove: chart.remove, resize: chart.resize }),
}))
vi.mock('naive-ui', () => ({
  NButton: { props: ['disabled', 'attrType'], template: '<button :disabled="disabled" :type="attrType || \'button\'"><slot /></button>' },
  NInput: { props: ['value'], emits: ['update:value'], template: '<input :value="value" @input="$emit(\'update:value\', $event.target.value)" />' },
  NSelect: { props: ['value', 'options'], emits: ['update:value'], template: '<select :value="value" @change="$emit(\'update:value\', typeof value === \'number\' ? Number($event.target.value) : $event.target.value)"><option v-for="option in options" :key="option.value" :value="option.value">{{ option.label }}</option></select>' },
  NAlert: { template: '<div><slot /></div>' },
}))
const bars = [{ date: '2026-11-20', open: '100.00100', high: '102.10000', low: '99.00000', close: '101.01000', volume: '123456.0000' }]
function history(overrides: Partial<HistoryResponse> = {}): HistoryResponse {
  return { symbol: 'US:AAPL', market: 'US', currency: 'USD', source: 'tencent_history_public', adjustment: 'raw', period: 'day', bars, requested_limit: 120, actual_count: 1, latest_date: '2026-11-20', earliest_date: '2026-11-20', checked_at: '2026-11-22T08:00:00Z', data_as_of: '2026-11-20', observation_only: true, warnings: [], history_complete: false, coverage_reason: '供应商仅返回一根历史数据', ...overrides }
}
const response = (data: HistoryResponse) => new Response(JSON.stringify(data), { status: 200 })
let resizeCallback: ResizeObserverCallback
beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
  vi.clearAllMocks(); route.query = { indicators: 'off' }; setAccessToken('')
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response(history())))
  vi.stubGlobal('ResizeObserver', class { constructor(callback: ResizeObserverCallback) { resizeCallback = callback } observe = chart.observe; disconnect = chart.disconnect })
  routing.push.mockImplementation(async (value: { query: { symbol?: string; indicators?: string } }) => { route.query = value.query })
})
afterEach(() => { vi.unstubAllGlobals() })
describe('公共历史日线', () => {
  it.each([
    ['80692545.000', '8,069.25 万', '80,692,545'],
    ['123456789.2500', '1.23 亿', '123,456,789.25'],
    ['99999999.999', '1 亿', '99,999,999.999'],
    ['0.000', '0', '0'],
    ['9876.5000', '9,876.5', '9,876.5'],
    ['9007199254740993.000', '90,071,992.55 亿', '9,007,199,254,740,993'],
  ])('成交量%s以万亿简写，完整值可切换且源端不变', async (volume, compact, full) => {
    const wrapper = mount(HistoryChart, { props: { bars: [{ ...bars[0]!, volume }] } })
    expect(wrapper.find('.volume-readout').text()).toBe(`成交量 ${compact}`)
    expect(wrapper.find('.volume-readout').attributes('title')).toContain(volume)
    await wrapper.find('.volume-format').trigger('click')
    expect(wrapper.find('.volume-readout').text()).toBe(`成交量 ${full}`)
    expect(wrapper.props('bars')[0]!.volume).toBe(volume)
    wrapper.unmount()
  })
  it('路由代码自动请求默认参数，显示覆盖与精确读数，图表与观察器卸载清理', async () => {
    route.query = { symbol: 'US:AAPL', indicators: 'off' }
    const wrapper = mount(HistoryPage); await flushPromises()
    expect(fetch).toHaveBeenCalledWith('/api/v1/market/history?symbol=US%3AAAPL&limit=120&adjustment=raw', expect.objectContaining({ method: 'GET' }))
    const init = vi.mocked(fetch).mock.calls[0]![1]!
    expect(init.headers).not.toHaveProperty('Authorization')
    expect(wrapper.text()).toContain('供应商仅返回一根历史数据')
    expect(wrapper.text()).toContain('历史截至 2026-11-20')
    expect(wrapper.text()).toContain('100.00100')
    expect(wrapper.text()).toContain('成交量 12.35 万')
    expect(wrapper.find('.volume-readout').attributes('title')).toContain('123456.0000')
    chart.hover.mock.calls[0]![0]({ time: { year: 2026, month: 11, day: 20 } })
    await flushPromises()
    expect(wrapper.text()).toContain('101.01000')
    expect(wrapper.text()).toContain('历史数据不是实时行情')
    expect(chart.setData).toHaveBeenCalledWith([{ time: '2026-11-20', open: 100.001, high: 102.1, low: 99, close: 101.01 }])
    resizeCallback([], {} as ResizeObserver); expect(chart.resize).toHaveBeenCalled()
    wrapper.unmount(); expect(chart.remove).toHaveBeenCalledOnce(); expect(chart.disconnect).toHaveBeenCalledOnce()
  })
  it('查询提交根数和复权，示例只携带symbol路由参数', async () => {
    const wrapper = mount(HistoryPage)
    await wrapper.find('input').setValue('hk:00700')
    await wrapper.find('select[aria-label="历史根数"]').setValue('250')
    await wrapper.find('select[aria-label="复权方式"]').setValue('qfq')
    await wrapper.find('form').trigger('submit'); await flushPromises()
    expect(routing.push).toHaveBeenCalledWith({ path: '/market/history', query: { symbol: 'HK:00700', indicators: 'off' } })
    expect(fetch).toHaveBeenCalledWith('/api/v1/market/history?symbol=HK%3A00700&limit=250&adjustment=qfq', expect.anything())
    const sample = wrapper.findAll('button').find(button => button.text() === 'CN:600519')!
    await sample.trigger('click'); await flushPromises()
    expect(routing.push).toHaveBeenLastCalledWith({ path: '/market/history', query: { symbol: 'CN:600519', indicators: 'off' } })
    wrapper.unmount()
  })
  it('切换代码取消旧请求且迟到旧响应不能覆盖新图', async () => {
    let finish!: (value: Response) => void
    vi.mocked(fetch).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    route.query = { symbol: 'US:AAPL', indicators: 'off' }
    const wrapper = mount(HistoryPage); await flushPromises()
    const oldSignal = vi.mocked(fetch).mock.calls[0]![1]!.signal!
    route.query = { symbol: 'HK:00700' }; await flushPromises()
    expect(oldSignal.aborted).toBe(true)
    finish(response(history({ symbol: 'US:OLD' }))); await flushPromises()
    expect(wrapper.text()).not.toContain('US:OLD')
    expect(fetch).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })
  it('新请求加载时清理旧图，明确显示复权错误且不降级', async () => {
    route.query = { symbol: 'US:AAPL', indicators: 'off' }
    const wrapper = mount(HistoryPage); await flushPromises()
    vi.mocked(fetch).mockResolvedValueOnce(new Response(JSON.stringify({ message: '供应商不支持美股后复权', code: 'ADJUSTMENT_UNSUPPORTED' }), { status: 422 }))
    await wrapper.find('select[aria-label="复权方式"]').setValue('hfq')
    await wrapper.find('form').trigger('submit'); await flushPromises()
    expect(chart.remove).toHaveBeenCalledOnce()
    expect(wrapper.findComponent(HistoryChart).exists()).toBe(false)
    expect(wrapper.text()).toContain('供应商不支持美股后复权')
    expect(fetch).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })
  it('空数据和无效数值不绘制图表，显示原因', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(response(history({ bars: [], actual_count: 0, latest_date: null, earliest_date: null })))
    route.query = { symbol: 'US:AAPL', indicators: 'off' }
    const wrapper = mount(HistoryPage); await flushPromises()
    expect(wrapper.text()).toContain('暂无可用历史日线')
    expect(wrapper.findComponent(HistoryChart).exists()).toBe(false)
    vi.mocked(fetch).mockResolvedValueOnce(response(history({ bars: [{ ...bars[0]!, close: 'Infinity' }] })))
    await wrapper.find('form').trigger('submit'); await flushPromises()
    expect(wrapper.text()).toContain('历史数据格式异常')
    expect(chart.setData).not.toHaveBeenCalled()
    wrapper.unmount()
  })
  it('手绘水平线、趋势线和区间框，按标的/周期本地保存并可删除', async () => {
    const wrapper = mount(HistoryChart, { props: { bars, symbol: 'US:AAPL', period: 'day' } })
    const click = chart.click.mock.calls.at(-1)![0] as (param: { time: string; point: { y: number } }) => void
    await wrapper.find('[data-testid="draw-horizontal"]').trigger('click')
    click({ time: '2026-11-20', point: { y: 90 } })
    await wrapper.find('[data-testid="draw-trendline"]').trigger('click')
    click({ time: '2026-11-19', point: { y: 80 } })
    click({ time: '2026-11-20', point: { y: 60 } })
    await wrapper.find('[data-testid="draw-rectangle"]').trigger('click')
    click({ time: '2026-11-19', point: { y: 50 } })
    click({ time: '2026-11-20', point: { y: 30 } })
    const key = 'tick-radar:chart-drawings:v1:US%3AAAPL:day'
    const saved = JSON.parse(localStorage.getItem(key)!) as { drawings: { tool: string }[] }
    expect(saved.drawings.map(item => item.tool)).toEqual(['horizontal', 'trendline', 'rectangle'])
    await flushPromises()
    expect(wrapper.findAll('.manual-drawing').length).toBe(3)
    const svg = wrapper.find('.manual-drawing-overlay')
    Object.defineProperty(svg.element, 'getBoundingClientRect', { value: () => ({ left: 0, top: 0, width: 800, height: 580, right: 800, bottom: 580, x: 0, y: 0, toJSON: () => ({}) }) })
    const dispatchPointer = (target: Element, type: string, props: Record<string, number>) => {
      const event = new Event(type, { bubbles: true })
      for (const [name, value] of Object.entries(props)) Object.defineProperty(event, name, { value })
      target.dispatchEvent(event)
    }
    dispatchPointer(wrapper.findAll('.manual-drawing')[0]!.element, 'pointerdown', { pointerId: 1, clientX: 80, clientY: 100 })
    dispatchPointer(svg.element, 'pointermove', { pointerId: 1, clientX: 90, clientY: 110 })
    dispatchPointer(svg.element, 'pointerup', { pointerId: 1, clientX: 90, clientY: 110 })
    dispatchPointer(wrapper.findAll('.manual-drawing')[2]!.element, 'pointerdown', { pointerId: 2, clientX: 80, clientY: 100 })
    dispatchPointer(svg.element, 'pointermove', { pointerId: 2, clientX: 90, clientY: 110 })
    dispatchPointer(svg.element, 'pointerup', { pointerId: 2, clientX: 90, clientY: 110 })
    const moved = JSON.parse(localStorage.getItem(key)!) as { drawings: { anchors: { time: string; price: number }[] }[] }
    expect(moved.drawings[0]!.anchors[0]).toEqual({ time: '2026-11-20', price: 100 })
    expect(moved.drawings[2]!.anchors[0]).toEqual({ time: '2026-11-20', price: 140 })
    await flushPromises()
    dispatchPointer(wrapper.find('[data-testid="drawing-anchor-1"]').element, 'pointerdown', { pointerId: 3, clientX: 80, clientY: 100 })
    dispatchPointer(svg.element, 'pointermove', { pointerId: 3, clientX: 120, clientY: 110 })
    dispatchPointer(svg.element, 'pointerup', { pointerId: 3, clientX: 120, clientY: 110 })
    const resized = JSON.parse(localStorage.getItem(key)!) as { drawings: { anchors: { time: string; price: number }[] }[] }
    expect(resized.drawings[2]!.anchors[0]).toEqual({ time: '2026-11-20', price: 140 })
    expect(resized.drawings[2]!.anchors[1]).toEqual({ time: '2026-11-21', price: 150 })
    await wrapper.find('[data-testid="draw-delete"]').trigger('click')
    expect(JSON.parse(localStorage.getItem(key)!).drawings).toHaveLength(2)
    wrapper.unmount()
    const restored = mount(HistoryChart, { props: { bars, symbol: 'US:AAPL', period: 'day' } })
    await flushPromises()
    expect(restored.findAll('.manual-drawing').length).toBe(2)
    restored.unmount()
  })
  it('区间测量展示变化百分比、价格差、K线数和精确成交量合计', async () => {
    const measureBars = [
      { ...bars[0]!, date: '2026-11-19', open: '99', high: '102', low: '98', close: '100', volume: '9007199254740993.25' },
      { ...bars[0]!, date: '2026-11-20', open: '100', high: '105', low: '99', close: '102', volume: '2.5' },
      { ...bars[0]!, date: '2026-11-21', open: '102', high: '108', low: '101', close: '105', volume: '3.25' },
    ]
    const wrapper = mount(HistoryChart, { props: { bars: measureBars, symbol: 'US:AAPL', period: 'day' } })
    const click = chart.click.mock.calls.at(-1)![0] as (param: { time: string; point: { y: number } }) => void
    await wrapper.find('[data-testid="draw-measure"]').trigger('click')
    click({ time: '2026-11-19', point: { y: 100 } })
    click({ time: '2026-11-21', point: { y: 50 } })
    await flushPromises()
    expect(wrapper.find('.measure-label').text()).toContain('+50 (+50.00%)')
    expect(wrapper.find('.measure-label').text()).toContain('3 根K')
    expect(wrapper.find('.measure-label').text()).toContain('9007199254740999')
    wrapper.unmount()
  })
  it('Fib回撤按两锚价格区间绘制常用参考位并按周期保存', async () => {
    const wrapper = mount(HistoryChart, { props: { bars, symbol: 'US:AAPL', period: 'day' } })
    const click = chart.click.mock.calls.at(-1)![0] as (param: { time: string; point: { y: number } }) => void
    await wrapper.find('[data-testid="draw-fibonacci"]').trigger('click')
    click({ time: '2026-11-19', point: { y: 100 } })
    click({ time: '2026-11-20', point: { y: 80 } })
    await flushPromises()
    const key = 'tick-radar:chart-drawings:v1:US%3AAAPL:day'
    const stored = JSON.parse(localStorage.getItem(key)!) as { drawings: { tool: string; anchors: { price: number }[] }[] }
    expect(stored.drawings[0]).toMatchObject({ tool: 'fibonacci', anchors: [{ price: 100 }, { price: 120 }] })
    expect(wrapper.findAll('.fib-levels line')).toHaveLength(7)
    expect(wrapper.find('.fib-levels').text()).toContain('61.8% · 112.36')
    wrapper.unmount()
  })
  it('保存区间测量快照和备注，重载后保留冻结统计', async () => {
    const measureBars = [
      { ...bars[0]!, date: '2026-11-19', open: '99', high: '102', low: '98', close: '100', volume: '10' },
      { ...bars[0]!, date: '2026-11-20', open: '100', high: '105', low: '99', close: '105', volume: '20' },
    ]
    const wrapper = mount(HistoryChart, { props: { bars: measureBars, symbol: 'US:AAPL', period: 'day' } })
    const click = chart.click.mock.calls.at(-1)![0] as (param: { time: string; point: { y: number } }) => void
    await wrapper.find('[data-testid="draw-measure"]').trigger('click')
    click({ time: '2026-11-19', point: { y: 100 } })
    click({ time: '2026-11-20', point: { y: 50 } })
    await flushPromises()
    await wrapper.find('[data-testid="measurement-snapshot-0"]').trigger('click')
    await wrapper.find('[aria-label="测量备注"]').setValue('突破区间')
    await wrapper.find('[data-testid="save-measurement"]').trigger('click')
    const key = 'tick-radar:chart-drawings:v1:US%3AAAPL:day'
    const stored = JSON.parse(localStorage.getItem(key)!) as { drawings: { note?: string; frozenStats?: { percent: string; volume: string } }[] }
    expect(stored.drawings[0]!.note).toBe('突破区间')
    expect(stored.drawings[0]!.frozenStats).toMatchObject({ percent: '+50.00%', volume: '30' })
    wrapper.unmount()
    const restored = mount(HistoryChart, { props: { bars: measureBars, symbol: 'US:AAPL', period: 'day' } })
    await flushPromises()
    expect(restored.find('[data-testid="measurement-snapshot-0"]').text()).toContain('突破区间')
    restored.unmount()
  })
  it('无证券上下文时禁用手绘，现有双击设预警行为保持不变', async () => {
    const wrapper = mount(HistoryChart, { props: { bars } })
    expect((wrapper.find('[data-testid="draw-trendline"]').element as HTMLButtonElement).disabled).toBe(true)
    await wrapper.find('.chart-canvas').trigger('dblclick', { clientX: 20, clientY: 20 })
    expect(wrapper.emitted('quick-alert')).toHaveLength(1)
    wrapper.unmount()
  })
  it('请求切换到加载状态立即移除旧图，卸载取消正在读取的请求', async () => {
    route.query = { symbol: 'US:AAPL', indicators: 'off' }
    const wrapper = mount(HistoryPage); await flushPromises()
    vi.mocked(fetch).mockImplementationOnce(() => new Promise(() => {}))
    route.query = { symbol: 'CN:600519' }; await flushPromises()
    expect(wrapper.text()).toContain('正在读取历史日线')
    expect(wrapper.findComponent(HistoryChart).exists()).toBe(false)
    const signal = vi.mocked(fetch).mock.calls[1]![1]!.signal!
    wrapper.unmount(); expect(signal.aborted).toBe(true)
  })
})
