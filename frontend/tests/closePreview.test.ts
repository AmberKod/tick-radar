import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ClosePreviewPanel from '../src/modules/portfolio/components/ClosePreviewPanel.vue'
import PortfolioPage from '../src/modules/portfolio/views/PortfolioPage.vue'
import { useAuthStore } from '../src/modules/auth'
import type { ClosePreviewResponse, ClosePreviewStatus } from '../src/modules/portfolio/types/closePreview'

const fetchMock = vi.fn<typeof fetch>()
const wrappers: VueWrapper[] = []
const body = { symbol: 'CN:600519', exchange: 'SSE', valuation_date: '2026-07-02' } as const
const result = {
  ...body,
  price_date: '2026-07-02',
  carried_forward: false,
  session_open: '2026-07-02T01:30:00Z',
  session_close: '2026-07-02T07:00:00Z',
  calendar_basis: 'CN_2026_REVIEWED_SHARED',
  calendar_version: 'calendar-v1',
  checked_at: '2026-07-03T01:00:00Z',
  status: 'CLOSE_OBSERVED',
  reason: '日期与收盘条目匹配',
  close: '9007199254740993.12345678',
  currency: 'CNY',
  source: 'TENCENT_HISTORY',
  source_checked_at: '2026-07-03T01:00:00Z',
  input_sha256: 'a'.repeat(64),
  observation_only: true,
  formal_snapshot_ready: false,
  warnings: ['仅供观察核对'],
} satisfies ClosePreviewResponse
const preview = (overrides = {}) => Response.json({ ...result, ...overrides } as ClosePreviewResponse)
const symbol = 'input[name="symbol"]'
const date = 'input[name="valuation_date"]'
const exchange = 'select[name="exchange"]'

beforeEach(() => {
  setActivePinia(createPinia())
  useAuthStore().authenticated = true
  vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2026-07-02T16:30:00Z'))
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => {
  for (const wrapper of wrappers.splice(0)) wrapper.unmount()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

function open() {
  const wrapper = mount(ClosePreviewPanel)
  wrappers.push(wrapper)
  return wrapper
}
async function fill(wrapper: VueWrapper, updates: Partial<{ symbol: string; exchange: string; valuation_date: string }> = {}) {
  const values = { ...body, ...updates }
  await wrapper.get(symbol).setValue(values.symbol)
  await wrapper.get(exchange).setValue(values.exchange)
  await wrapper.get(date).setValue(values.valuation_date)
}
async function submit(wrapper: VueWrapper) {
  await wrapper.get('form').trigger('submit')
  await flushPromises()
}
function deferResponse() {
  let resolve!: (value: Response) => void
  fetchMock.mockImplementationOnce(() => new Promise(done => { resolve = done }))
  return (value: Response) => resolve(value)
}

describe('日终预检', () => {
  it('空证券和北京时间默认日期不触发请求，组合页日终预检标签按需挂载', async () => {
    fetchMock.mockResolvedValueOnce(Response.json({ items: [] }))
    const wrapper = mount(PortfolioPage)
    wrappers.push(wrapper)
    await flushPromises()
    const tabs = wrapper.findAll('[role="tab"]')
    expect(tabs).toHaveLength(10)
    expect(wrapper.find('input[name="symbol"]').exists()).toBe(false)
    expect(tabs[8]!.text()).toBe('日终预检')
    await tabs[8]!.trigger('click')
    await flushPromises()
    expect((wrapper.get(symbol).element as HTMLInputElement).value).toBe('')
    expect((wrapper.get(date).element as HTMLInputElement).value).toBe('2026-07-03')
    expect(wrapper.get(date).attributes('max')).toBe('2026-07-03')
    expect(fetchMock.mock.calls.map(([, options]) => options?.method)).toEqual(['GET'])
  })

  it('编辑不自动请求，提交仅 POST 三个字段且不请求报价或换汇', async () => {
    const wrapper = open()
    await fill(wrapper, { symbol: ' cn:600519 ' })
    expect(fetchMock).not.toHaveBeenCalled()
    fetchMock.mockResolvedValueOnce(preview())
    await submit(wrapper)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock).toHaveBeenCalledWith('/api/v1/portfolio/close-preview', expect.objectContaining({ method: 'POST', signal: expect.any(AbortSignal) }))
    expect(JSON.parse(String(fetchMock.mock.calls[0]![1]?.body))).toEqual(body)
  })

  it('A 股自动推断不发送 exchange，美股缺少对应交易所时本地拒绝', async () => {
    const wrapper = open()
    await fill(wrapper, { symbol: 'US:AAPL', exchange: '' })
    await submit(wrapper)
    expect(wrapper.get('[role="alert"]').text()).toContain('请选择 NASDAQ、NYSE 或 AMEX')
    expect(fetchMock).not.toHaveBeenCalled()
    await wrapper.get(symbol).setValue(body.symbol)
    fetchMock.mockResolvedValueOnce(preview())
    await submit(wrapper)
    expect(JSON.parse(String(fetchMock.mock.calls[0]![1]?.body))).toEqual({ symbol: body.symbol, valuation_date: body.valuation_date })
  })

  it.each(['2026-07-04', '1899-12-31', '2026-02-30'])('禁止非法、超范围或未来日期 %s', async valuation_date => {
    const wrapper = open()
    await fill(wrapper, { valuation_date })
    await submit(wrapper)
    expect(fetchMock).not.toHaveBeenCalled()
    expect(wrapper.get('[role="alert"]').text()).toContain('日')
  })

  it.each<[ClosePreviewStatus, string]>([
    ['CALENDAR_UNKNOWN', '日历未覆盖'],
    ['WAITING_CLOSE', '尚未收市'],
    ['HISTORY_DATE_UNAVAILABLE', '日线尚未开放'],
    ['PRICE_MISSING', '缺少目标日收盘条目'],
    ['SOURCE_UNAVAILABLE', '来源暂不可用'],
    ['CLOSE_OBSERVED', '已观察到收盘条目'],
  ])('准确显示 %s，保留正式快照条件未完成', async (status, label) => {
    const wrapper = open()
    await fill(wrapper)
    fetchMock.mockResolvedValueOnce(preview({ status, close: status === 'CLOSE_OBSERVED' ? result.close : null }))
    await submit(wrapper)
    expect(wrapper.get('[role="status"]').text()).toBe(label)
    expect(wrapper.text()).toContain('正式快照条件未完成')
    if (status !== 'CLOSE_OBSERVED') expect(wrapper.text()).toContain('未复权收盘价未覆盖')
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('保留收盘原币精度、来源和输入审计，休市沿用显示实际价格日期和两地时间', async () => {
    const wrapper = open()
    const request = { symbol: 'US:AAPL', exchange: 'NASDAQ', valuation_date: '2026-07-03' }
    await fill(wrapper, request)
    fetchMock.mockResolvedValueOnce(preview({ ...request, price_date: '2026-07-02', session_open: '2026-07-02T13:30:00Z', session_close: '2026-07-02T20:00:00Z', carried_forward: true, currency: 'USD' }))
    await submit(wrapper)
    for (const text of ['9,007,199,254,740,993.12345678', 'USD', '2026-07-02（休市沿用）', '当地 2026/7/2 16:00:00', '北京 2026/7/3 04:00:00', 'GMT+8', 'TENCENT_HISTORY', '检验时点', '来源查询时点', 'calendar-v1', 'CN_2026_REVIEWED_SHARED', result.input_sha256, result.warnings[0]]) {
      expect(wrapper.text()).toContain(text)
    }
  })

  it('编辑会取消旧请求，旧响应晚到不会覆盖新证券，已展示结果随编辑清空', async () => {
    const wrapper = open()
    const resolveOld = deferResponse()
    await fill(wrapper)
    await submit(wrapper)
    const oldSignal = fetchMock.mock.calls[0]![1]?.signal
    await fill(wrapper, { symbol: 'CN:600000' })
    expect(oldSignal?.aborted).toBe(true)
    fetchMock.mockResolvedValueOnce(preview({ symbol: 'CN:600000' }))
    await submit(wrapper)
    resolveOld(preview())
    await flushPromises()
    expect(wrapper.get('.close-result').text()).toContain('CN:600000')
    expect(wrapper.get('.close-result').text()).not.toContain(body.symbol)
    await wrapper.get(exchange).setValue('SZSE')
    expect(wrapper.find('.close-result').exists()).toBe(false)
  })

  it('退出后清空表单和结果并中止请求，迟到值不能回填', async () => {
    const wrapper = open()
    await fill(wrapper)
    fetchMock.mockResolvedValueOnce(preview())
    await submit(wrapper)
    expect(wrapper.find('.close-result').exists()).toBe(true)
    const resolve = deferResponse()
    await submit(wrapper)
    const signal = fetchMock.mock.calls[1]![1]?.signal
    useAuthStore().logout()
    resolve(preview())
    await flushPromises()
    expect(signal?.aborted).toBe(true)
    expect(wrapper.find('.close-result').exists()).toBe(false)
    for (const selector of [symbol, date, exchange]) expect((wrapper.get(selector).element as HTMLInputElement).value).toBe('')
  })

  it.each([{ symbol: 'CN:600000' }, { valuation_date: '2026-07-01' }, { exchange: 'SZSE' }])('拒绝与请求不匹配的响应 %j', async overrides => {
    const wrapper = open()
    await fill(wrapper)
    fetchMock.mockResolvedValueOnce(preview(overrides))
    await submit(wrapper)
    expect(wrapper.get('[role="alert"]').text()).toContain('与查询条件不一致')
    expect(wrapper.find('.close-result').exists()).toBe(false)
  })

  it('失败清空已见价格并沿用接口错误消息、代码和请求 ID', async () => {
    const wrapper = open()
    await fill(wrapper)
    fetchMock.mockResolvedValueOnce(preview())
    await submit(wrapper)
    fetchMock.mockResolvedValueOnce(Response.json({ code: 'EXCHANGE_MISMATCH', message: '交易所与证券代码冲突' }, { status: 409, headers: { 'X-Request-ID': 'preview-rid' } }))
    await submit(wrapper)
    expect(wrapper.get('[role="alert"]').text()).toBe('交易所与证券代码冲突（EXCHANGE_MISMATCH；请求 ID：preview-rid）')
    expect(wrapper.text()).toContain('未复权收盘价：未覆盖')
    expect(wrapper.find('.close-result').exists()).toBe(false)
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })
})
