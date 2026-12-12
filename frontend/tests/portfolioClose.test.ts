import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import PortfolioClosePanel from '../src/modules/portfolio/components/PortfolioClosePanel.vue'
import PortfolioPage from '../src/modules/portfolio/views/PortfolioPage.vue'
import { useAuthStore } from '../src/modules/auth'
import type { PortfolioCloseResponse } from '../src/modules/portfolio/types/portfolioClose'

const fetchMock = vi.fn<typeof fetch>()
const wrappers: VueWrapper[] = []
const cutoff = '2026-07-02T08:00:00Z'
const body = { cutoff: '2026-07-02T08:00:00.000Z', view: 'RECORDED', base_currency: 'CNY' }
const result: PortfolioCloseResponse = {
  cutoff, known_at: cutoff, view: 'RECORDED', base_currency: 'CNY', checked_at: '2026-07-03T01:00:00Z',
  status: 'INCOMPLETE', data_complete: false, accounts: [], securities: [], excluded_account_count: 2,
  total_securities: 0, checked_securities: 0, security_limit: 10,
  fx: { status: 'MISSING', required_currencies: ['USD'], policy: 'UTC_DATE_7D_KNOWN_AT' },
  blockers: [{ code: 'FX_MISSING', reason: '未找到知悉截止前归档的汇率' }], input_sha256: 'a'.repeat(64),
  ledger_policy: 'GLOBAL_UTC_CUTOFF', session_policy: 'MARKET_LOCAL_DATE_AT_CUTOFF', metadata_basis: 'CURRENT_METADATA',
  observation_only: true, formal_snapshot_ready: false,
}
const response = (overrides: Partial<PortfolioCloseResponse> = {}) => Response.json({ ...result, ...overrides })

beforeEach(() => {
  setActivePinia(createPinia())
  useAuthStore().authenticated = true
  vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2026-07-03T01:00:00Z'))
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => {
  for (const wrapper of wrappers.splice(0)) wrapper.unmount()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})
function open() {
  const wrapper = mount(PortfolioClosePanel)
  wrappers.push(wrapper)
  return wrapper
}
async function fill(wrapper: VueWrapper) { await wrapper.get('[name="cutoff"]').setValue('2026-07-02T16:00:00') }
async function submit(wrapper: VueWrapper) { await wrapper.get('form').trigger('submit'); await flushPromises() }
function deferResponse() {
  let resolve!: (value: Response) => void
  fetchMock.mockImplementationOnce(() => new Promise(done => { resolve = done }))
  return (value: Response) => resolve(value)
}
const sentBody = (index = 0) => JSON.parse(String(fetchMock.mock.calls[index]![1]?.body))

describe('组合级只读日终预检', () => {
  it('组合页独立懒加载页签互斥且初始只读账户，不自动预检', async () => {
    fetchMock.mockResolvedValueOnce(Response.json({ items: [] }))
    const wrapper = mount(PortfolioPage)
    wrappers.push(wrapper)
    await flushPromises()
    expect(wrapper.findComponent(PortfolioClosePanel).exists()).toBe(false)
    const tabs = wrapper.findAll('[role="tab"]')
    expect(tabs.map(tab => tab.text())).toEqual(['账户账本', '内部划转与换汇', '统一估值', '观察快照', '历史账本', '导入 CSV', '期初建仓', '批量记账', '日终预检', '组合预检'])
    await tabs[9]!.trigger('click')
    await flushPromises()
    expect(wrapper.findComponent(PortfolioClosePanel).exists()).toBe(true)
    expect(wrapper.findAll('[role="tab"][aria-selected="true"]')).toHaveLength(1)
    expect(fetchMock.mock.calls.map(([, options]) => options?.method)).toEqual(['GET'])
    await tabs[8]!.trigger('click')
    await flushPromises()
    expect(wrapper.findComponent(PortfolioClosePanel).exists()).toBe(false)
    await vi.waitFor(() => expect(wrapper.find('input[name="symbol"]').exists()).toBe(true))
  })

  it('默认北京时间，不随编辑请求；显式提交 UTC 和基准币，一次 POST', async () => {
    const wrapper = open()
    expect((wrapper.get('[name="cutoff"]').element as HTMLInputElement).value).toBe('2026-07-03T09:00')
    await fill(wrapper)
    await wrapper.get('[name="base_currency"]').setValue('USD')
    expect(fetchMock).not.toHaveBeenCalled()
    fetchMock.mockResolvedValueOnce(response({ base_currency: 'USD' }))
    await submit(wrapper)
    expect(sentBody()).toEqual({ ...body, base_currency: 'USD' })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock).toHaveBeenCalledWith('/api/v1/portfolio/close-readiness', expect.objectContaining({ method: 'POST', signal: expect.any(AbortSignal) }))
  })

  it('RECORDED 可选知悉截止转 UTC，RESTATED 清除且不发送 known_at', async () => {
    const wrapper = open()
    await fill(wrapper)
    await wrapper.get('[name="custom_known_at"]').setValue(true)
    await wrapper.get('[name="known_at"]').setValue('2026-07-02T17:00:00')
    fetchMock.mockResolvedValueOnce(response({ known_at: '2026-07-02T09:00:00Z' }))
    await submit(wrapper)
    expect(sentBody()).toEqual({ ...body, known_at: '2026-07-02T09:00:00.000Z' })
    await wrapper.get('[name="view"]').setValue('RESTATED')
    expect(wrapper.find('[name="known_at"]').exists()).toBe(false)
    expect(wrapper.find('.close-result').exists()).toBe(false)
    fetchMock.mockResolvedValueOnce(response({ view: 'RESTATED' }))
    await submit(wrapper)
    expect(sentBody(1)).toEqual({ ...body, view: 'RESTATED' })
  })

  it.each(['', '2026-07-04T00:00:00', '1899-12-31T00:00:00'])('非法或未来业务截止本地拒绝 %s', async value => {
    const wrapper = open()
    await wrapper.get('[name="cutoff"]').setValue(value)
    await submit(wrapper)
    expect(fetchMock).not.toHaveBeenCalled()
    expect(wrapper.get('[role="alert"]').text()).toContain('时间')
  })

  it.each(['2026-07-02T15:59:59', '2026-07-04T00:00:00', ''])('知悉截止必须在 cutoff 和现在之间 %s', async value => {
    const wrapper = open()
    await fill(wrapper)
    await wrapper.get('[name="custom_known_at"]').setValue(true)
    await wrapper.get('[name="known_at"]').setValue(value)
    await submit(wrapper)
    expect(fetchMock).not.toHaveBeenCalled()
    expect(wrapper.find('[role="alert"]').exists()).toBe(true)
  })

  it('请求中重复提交被抑制，编辑 Abort 旧请求且迟到响应不覆盖新结果', async () => {
    const wrapper = open()
    await fill(wrapper)
    const resolveOld = deferResponse()
    await submit(wrapper)
    await submit(wrapper)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    const signal = fetchMock.mock.calls[0]![1]?.signal
    await wrapper.get('[name="base_currency"]').setValue('HKD')
    expect(signal?.aborted).toBe(true)
    fetchMock.mockResolvedValueOnce(response({ base_currency: 'HKD' }))
    await submit(wrapper)
    resolveOld(response())
    await flushPromises()
    expect(wrapper.get('.close-result').text()).toContain('RECORDED / HKD')
    await wrapper.get('[name="view"]').setValue('RESTATED')
    expect(wrapper.find('.close-result').exists()).toBe(false)
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it.each(['logout', 'epoch', 'event', 'unmount'])('%s 清空并中止，迟到结果不回填', async mode => {
    const wrapper = open()
    await fill(wrapper)
    fetchMock.mockResolvedValueOnce(response())
    await submit(wrapper)
    const resolve = deferResponse()
    await submit(wrapper)
    const signal = fetchMock.mock.calls[1]![1]?.signal
    if (mode === 'logout') useAuthStore().logout()
    else if (mode === 'epoch') useAuthStore().epoch++
    else if (mode === 'event') window.dispatchEvent(new CustomEvent('auth:cleared'))
    else { wrapper.unmount(); wrappers.splice(wrappers.indexOf(wrapper), 1) }
    resolve(response())
    await flushPromises()
    expect(signal?.aborted).toBe(true)
    if (mode !== 'unmount') {
      expect(wrapper.find('.close-result').exists()).toBe(false)
      expect((wrapper.get('[name="cutoff"]').element as HTMLInputElement).value).toBe('')
    }
  })

  it.each<PortfolioCloseResponse['status']>(['EMPTY', 'INCOMPLETE', 'DATA_OBSERVED'])('%s 保留正式 false 提示且不输出净值', async status => {
    const wrapper = open()
    await fill(wrapper)
    fetchMock.mockResolvedValueOnce(response({ status, data_complete: status === 'DATA_OBSERVED' }))
    await submit(wrapper)
    expect(wrapper.get('[role="status"]').text()).toContain(status)
    expect(wrapper.get('.close-result').text()).toContain('正式快照条件未完成')
    expect(wrapper.get('.close-result').text()).not.toContain('NAV')
  })

  it('缺项、ledger 错误、证券预算和汇率均明确未覆盖，金额保留字符串精度', async () => {
    const wrapper = open()
    await fill(wrapper)
    const account = { id: 'account-1', name: '停用账户', currency: 'USD', is_active: false, created_at: cutoff, updated_at: cutoff }
    fetchMock.mockResolvedValueOnce(response({
      accounts: [{ account, status: 'REPLAYED', cash_balance: '9007199254740993.12345678', total_cost: '123.45678901', included_entry_count: 1, reversed_entry_count: 0, excluded_late_entry_count: 0, recorded_split_count: 0,
        positions: [{ security_id: 'aapl', symbol: 'US:AAPL', name: '示例证券', currency: 'USD', quantity: '0.12345678', total_cost: '123.45678901' }] },
      { account: { ...account, id: 'broken' }, status: 'LEDGER_INVALID', error_code: 'INSUFFICIENT_CASH', reason: '现金不足', included_entry_count: 0, reversed_entry_count: 0, excluded_late_entry_count: 0, recorded_split_count: 0 }],
      securities: [
        { security_id: 'aapl', symbol: 'US:AAPL', exchange: 'NASDAQ', currency: 'USD', status: 'TIME_BUDGET_EXCEEDED', reason: '预算已耗尽' },
        { security_id: 'more', symbol: 'US:MORE', exchange: 'NYSE', currency: 'USD', status: 'LIMIT_EXCEEDED' },
      ], total_securities: 11, checked_securities: 0,
    }))
    await submit(wrapper)
    for (const text of ['9,007,199,254,740,993.12345678', '0.12345678', '123.45678901', 'INSUFFICIENT_CASH', '现金不足', '超过时间预算，未覆盖', '超过证券上限，未覆盖', '收盘条目与会话：未覆盖', '汇率批次未覆盖', 'FX_MISSING', '未覆盖', '11 / 0 / 10']) expect(wrapper.text()).toContain(text)
  })

  it('显示实际会话、收盘状态来源 checkedAt、归档批次和知悉政策', async () => {
    const wrapper = open()
    await fill(wrapper)
    fetchMock.mockResolvedValueOnce(response({ securities: [{ security_id: 'aapl', symbol: 'US:AAPL', exchange: 'NASDAQ', currency: 'USD', status: 'CHECKED', preview: {
      symbol: 'US:AAPL', exchange: 'NASDAQ', valuation_date: '2026-07-02', price_date: '2026-07-01', carried_forward: true,
      session_open: '2026-07-01T13:30:00Z', session_close: '2026-07-01T20:00:00Z', calendar_basis: 'REVIEWED', calendar_version: 'v1', checked_at: '2026-07-03T01:00:00Z',
      status: 'WAITING_CLOSE', reason: '业务截止早于收市', currency: 'USD', source: 'HISTORY_SOURCE', source_checked_at: '2026-07-03T00:00:00Z', observation_only: true, formal_snapshot_ready: false,
    } }], fx: { status: 'ARCHIVED_REFERENCE', policy: 'UTC_DATE_7D_KNOWN_AT', batch: { id: 'fx-batch', reference_date: '2026-07-01', fetched_at: '2026-07-02T00:00:00Z', source: 'FRANKFURTER_ECB_REFERENCE', source_url: 'https://example.test/fx', pivot_currency: 'EUR', eur_rates: { USD: '1.12345678' } } } }))
    await submit(wrapper)
    for (const text of ['业务截止时尚未收市', '2026-07-01（休市沿用）', '实际会话收市', '2026/7/2 04:00:00', 'HISTORY_SOURCE', '来源核对时点', 'fx-batch / 2026-07-01', '知悉截止前归档', '未覆盖']) expect(wrapper.text()).toContain(text)
  })

  it('来源说明默认折叠且全部可展开，正式阻塞项始终常显', async () => {
    const wrapper = open()
    await fill(wrapper)
    fetchMock.mockResolvedValueOnce(response({
      warnings: ['合成组合口径'],
      securities: [{ security_id: 'cn', symbol: 'CN:600519', exchange: 'SSE', currency: 'CNY', status: 'CHECKED', preview: {
        symbol: 'CN:600519', exchange: 'SSE', valuation_date: '2026-07-02', carried_forward: false,
        calendar_basis: 'REVIEWED', calendar_version: 'v1', checked_at: cutoff,
        status: 'PRICE_MISSING', reason: '缺少目标条目', currency: 'CNY',
        warnings: ['合成来源口径'], observation_only: true, formal_snapshot_ready: false,
      } }],
    }))
    await submit(wrapper)
    const disclosures = wrapper.findAll('details.source-notes')
    expect(disclosures).toHaveLength(2)
    for (const details of disclosures) {
      expect(details.attributes('open')).toBeUndefined()
      // jsdom不模拟原生details展开；显式切换open后核对toggle与内容可见性。
      details.element.setAttribute('open', '')
      await details.trigger('toggle')
      expect(details.get('ul').isVisible()).toBe(true)
    }
    expect(disclosures[0]!.get('summary').text()).toBe('查看来源与口径说明（1 项）')
    expect(disclosures[0]!.text()).toContain('合成来源口径')
    expect(disclosures[1]!.text()).toContain('合成组合口径')
    expect(wrapper.get('[aria-label="组合阻塞项"]').element.closest('details')).toBeNull()
    expect(wrapper.get('[aria-label="组合阻塞项"]').text()).toContain('FX_MISSING')
    expect(wrapper.get('.close-badge').text()).toBe('正式快照条件未完成')
    expect(wrapper.text()).toContain('缺少目标条目')
  })

  it('接口错误保留代码和请求 ID，重新查询清空已展示结果', async () => {
    const wrapper = open()
    await fill(wrapper)
    fetchMock.mockResolvedValueOnce(response())
    await submit(wrapper)
    fetchMock.mockResolvedValueOnce(Response.json({ code: 'ACCOUNT_LIMIT', message: '账户超过上限' }, { status: 422, headers: { 'X-Request-ID': 'close-rid' } }))
    await submit(wrapper)
    expect(wrapper.get('[role="alert"]').text()).toBe('账户超过上限（ACCOUNT_LIMIT；请求 ID：close-rid）')
    expect(wrapper.find('.close-result').exists()).toBe(false)
  })

  it('API 明确使用 25000ms 超时', async () => {
    const timer = vi.spyOn(globalThis, 'setTimeout')
    const wrapper = open()
    await fill(wrapper)
    fetchMock.mockResolvedValueOnce(response())
    await submit(wrapper)
    expect(timer).toHaveBeenCalledWith(expect.any(Function), 25_000)
  })

  it.each([{ cutoff: '2026-07-02T07:00:00Z' }, { view: 'RESTATED' as const }, { base_currency: 'USD' as const }])('拒绝返回条件不匹配 %j', async override => {
    const wrapper = open()
    await fill(wrapper)
    fetchMock.mockResolvedValueOnce(response(override))
    await submit(wrapper)
    expect(wrapper.get('[role="alert"]').text()).toContain('与查询条件不一致')
    expect(wrapper.find('.close-result').exists()).toBe(false)
  })
})
