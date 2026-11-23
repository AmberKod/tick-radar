import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ConsolidatedPanel from '../src/modules/portfolio/components/ConsolidatedPanel.vue'
import { useConsolidated } from '../src/modules/portfolio/composables/useConsolidated'
import * as api from '../src/modules/portfolio/api/consolidated'
import { useAuthStore } from '../src/modules/auth'
import { decimalLabel } from '../src/modules/portfolio/composables/format'
vi.mock('../src/modules/portfolio/api/consolidated', () => ({ getConsolidatedValuation: vi.fn(), getLatestFx: vi.fn(), getFxHistory: vi.fn(), refreshFx: vi.fn() }))

const batch = { id: 'batch-1', source: 'FRANKFURTER_ECB_REFERENCE', source_url: 'https://api.frankfurter.app', reference_date: '2026-11-20', pivot_currency: 'EUR', eur_rates: { CNY: '8.2', HKD: '8.9', USD: '1.1' }, fetched_at: '2026-11-20T16:00:00Z' }
const fx = { batch, checked_at: '2026-11-23T00:00:00Z', age_days: 3, status: 'REFERENCE', warnings: [], observation_only: true }
const account = { account_id: 'inactive-1', name: '已停用账户', is_active: false, currency: 'HKD', cash_balance: '12345678901234567.12345678', known_market_value: '0', market_value: '0', net_asset_value: '12345678901234567.12345678', base_cash_balance: '12345678901234567.12345678', base_known_market_value: '0', base_market_value: '0', base_net_asset_value: '12345678901234567.12345678', fx_rate_to_base: '1', fx_status: 'IDENTITY', complete: true, valued_positions: 0, total_positions: 0, positions: [], warnings: [] }
const response = (currency = 'CNY') => ({ base_currency: currency, checked_at: '2026-11-23T00:00:00Z', observation_only: true, complete: false, known_cash_balance: '12345678901234567.12345678', known_market_value: '0', known_net_asset_value: '12345678901234567.12345678', cash_balance: null, market_value: null, net_asset_value: null, total_accounts: 1, valued_accounts: 0, fx, accounts: [account], warnings: ['存在未覆盖估值'] })
const asResponse = (value: unknown) => value as never
beforeEach(() => {
  setActivePinia(createPinia())
  vi.resetAllMocks()
  vi.mocked(api.getConsolidatedValuation).mockImplementation(async currency => asResponse(response(currency)))
  vi.mocked(api.getLatestFx).mockResolvedValue(asResponse(fx))
  vi.mocked(api.getFxHistory).mockResolvedValue(asResponse({ items: [batch], page: 1, page_size: 20, total: 1 }))
  vi.mocked(api.refreshFx).mockResolvedValue(asResponse(fx))
})
function setup() { let store!: ReturnType<typeof useConsolidated>; const wrapper = mount(defineComponent({ setup() { store = useConsolidated(); return () => null } })); return { store, wrapper } }

describe('统一币种观察估值', () => {
  it('十进制字符串金额精确显示，缺失总额不伪装成零或小计', async () => {
    const wrapper = mount(ConsolidatedPanel)
    await flushPromises()
    expect(wrapper.text()).toContain('12,345,678,901,234,567.12345678')
    expect(wrapper.text()).toContain('未覆盖')
    expect(wrapper.text()).toContain('已覆盖资产小计（非总资产）')
    expect(wrapper.text()).toContain('停用账户（仍计入汇总）')
    expect(wrapper.text()).not.toContain('净资产总额 · CNY\n0')
    expect(decimalLabel(null)).toBe('未覆盖')
    wrapper.unmount()
  })
  it('基准币种变化立即清旧值，迟到的旧币种响应不会覆盖新结果', async () => {
    const { store, wrapper } = setup()
    let resolveOld!: (value: never) => void
    vi.mocked(api.getConsolidatedValuation).mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve }))
    const oldRequest = store.refreshValuation()
    await store.selectCurrency('USD')
    expect(store.valuation.value?.base_currency).toBe('USD')
    resolveOld(asResponse(response('CNY')))
    await oldRequest
    expect(store.valuation.value?.base_currency).toBe('USD')
    wrapper.unmount()
  })
  it('退出后清除估值与汇率，旧请求不能在新会话回填', async () => {
    const { store, wrapper } = setup()
    let resolveOld!: (value: never) => void
    vi.mocked(api.getConsolidatedValuation).mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve }))
    const pending = store.refreshValuation()
    useAuthStore().logout()
    resolveOld(asResponse(response()))
    await pending
    expect(store.valuation.value).toBeNull()
    expect(store.fx.value).toBeNull()
    wrapper.unmount()
  })
  it('获取最新日参考失败保留已有估值和汇率且不生成假数据', async () => {
    const { store, wrapper } = setup()
    await store.refreshAll()
    const previousValuation = store.valuation.value
    const previousFx = store.fx.value
    vi.mocked(api.refreshFx).mockRejectedValueOnce(new Error('请求失败'))
    await store.fetchLatestFx()
    expect(store.valuation.value).toBe(previousValuation)
    expect(store.fx.value).toBe(previousFx)
    expect(store.fxError.value).toContain('请求失败')
    expect(api.refreshFx).toHaveBeenCalledWith(expect.objectContaining({ signal: expect.any(AbortSignal) }))
    wrapper.unmount()
  })
  it('同币种较早请求不能覆盖较新估值或解除其忙碌状态', async () => {
    const { store, wrapper } = setup()
    let resolveOld!: (value: never) => void
    let resolveNew!: (value: never) => void
    vi.mocked(api.getConsolidatedValuation)
      .mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve }))
      .mockImplementationOnce(() => new Promise(resolve => { resolveNew = resolve }))
    const old = store.refreshValuation(), latest = store.refreshValuation()
    resolveOld(asResponse(response()))
    await old
    expect(store.valuationBusy.value).toBe(true)
    resolveNew(asResponse({ ...response(), known_cash_balance: '999' }))
    await latest
    expect(store.valuation.value?.known_cash_balance).toBe('999')
    expect(store.valuationBusy.value).toBe(false)
    wrapper.unmount()
  })
  it('获取汇率时切换币种不会锁死按钮，旧响应不能污染新币种', async () => {
    const { store, wrapper } = setup()
    let resolvePost!: (value: never) => void
    vi.mocked(api.refreshFx).mockImplementationOnce(() => new Promise(resolve => { resolvePost = resolve }))
    const pending = store.fetchLatestFx()
    await store.selectCurrency('USD')
    expect(store.fxBusy.value).toBe(false)
    expect(store.valuation.value?.base_currency).toBe('USD')
    resolvePost(asResponse({ ...fx, batch: { ...batch, id: 'old-post' } }))
    await pending
    expect(store.fxBusy.value).toBe(false)
    expect(store.fx.value?.batch?.id).toBe('batch-1')
    wrapper.unmount()
  })
  it('估值来源绑定实际计算批次，独立最新批次不覆盖金额来源', async () => {
    vi.mocked(api.getLatestFx).mockResolvedValue(asResponse({ ...fx, batch: { ...batch, reference_date: '2026-11-23' } }))
    const wrapper = mount(ConsolidatedPanel)
    await flushPromises()
    expect(wrapper.find('.fx-meta').text()).toContain('参考日 2026-11-20')
    expect(wrapper.find('.fx-meta').text()).not.toContain('参考日 2026-11-23')
    wrapper.unmount()
  })
  it('持仓只显示合同内原币数值和报价质量', async () => {
    const held = { security_id: 's', symbol: 'US:AAPL', name: '示例持仓', currency: 'USD', quantity: '1', total_cost: '10', average_cost: '10', realized_pnl: '0', dividend_income: '0', price: '20', market_value: '20', unrealized_pnl: '10', quote: { source: 'tencent_public', quality_status: 'STALE' } }
    vi.mocked(api.getConsolidatedValuation).mockResolvedValue(asResponse({ ...response(), accounts: [{ ...account, positions: [held] }] }))
    const wrapper = mount(ConsolidatedPanel)
    await flushPromises()
    expect(wrapper.find('.position-note').text()).toContain('原币市值 20 · USD')
    expect(wrapper.find('.position-note').text()).toContain('STALE')
    expect(wrapper.find('.position-note').text()).not.toContain('折算市值')
    wrapper.unmount()
  })
  it('刷新与读取历史均调用独立mock API', async () => {
    const { store, wrapper } = setup()
    await store.refreshAll()
    await store.openHistory(true)
    expect(api.getConsolidatedValuation).toHaveBeenCalledWith('CNY', expect.anything())
    expect(api.getLatestFx).toHaveBeenCalled()
    expect(store.history.value?.items).toHaveLength(1)
    wrapper.unmount()
  })
})
