import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import SnapshotsPanel from '../src/modules/portfolio/components/SnapshotsPanel.vue'
import { snapshotStatusLabel, useSnapshots } from '../src/modules/portfolio/composables/useSnapshots'
import * as api from '../src/modules/portfolio/api/snapshots'
import { useAuthStore } from '../src/modules/auth'
import { ApiError } from '../src/shared/api/client'
vi.mock('../src/modules/portfolio/api/snapshots', () => ({ getSnapshots: vi.fn(), getSnapshot: vi.fn(), createSnapshot: vi.fn(), archiveFxReference: vi.fn(), getPortfolioReturns: vi.fn(), backfillSnapshot: vi.fn(), getBackfillCandidates: vi.fn() }))
const cast = (value: unknown) => value as never
const batch = { id: 'batch', source: 'FRANKFURTER_ECB_REFERENCE', source_url: '测试来源', reference_date: '2026-01-01', pivot_currency: 'EUR', eur_rates: { CNY: '8', HKD: '9', USD: '1' }, fetched_at: '2026-01-01T00:00:00Z' }
const snapshot = (status = 'FIRST_SNAPSHOT') => ({ id: 'snapshot', request_id: 'request', base_currency: 'CNY', kind: 'MANUAL_OBSERVATION', generated_at: '2026-01-02T00:00:00Z', note: '', payload_sha256: 'hash', warnings: [], valuation: { base_currency: 'CNY', checked_at: '2026-01-02T00:00:00Z', observation_only: true, complete: false, net_asset_value: null, cash_balance: null, market_value: null, known_net_asset_value: '12345678901234567.12345678', known_cash_balance: '12345678901234567.12345678', known_market_value: '0', total_accounts: 0, valued_accounts: 0, accounts: [], warnings: [], fx: { batch, status: 'REFERENCE', age_days: 1, checked_at: '2026-01-02T00:00:00Z', observation_only: true, warnings: [] } }, comparison: { status, previous_snapshot_id: null, external_net_flow: null, interval_pnl: null, flows: [], missing_fx_dates: [], warnings: [] } })
const page = (currency = 'CNY') => ({ items: [{ id: 'snapshot', base_currency: currency, generated_at: '2026-01-02T00:00:00Z', note: '', complete: false, net_asset_value: null, known_net_asset_value: '12345678901234567.12345678', comparison_status: 'INCOMPLETE_VALUATION', interval_pnl: null }], page: 1, page_size: 20, total: 1 })
function setup() { let state!: ReturnType<typeof useSnapshots>; const wrapper = mount(defineComponent({ setup() { state = useSnapshots(); return () => null } })); return { state, wrapper } }
beforeEach(() => {
  setActivePinia(createPinia()); vi.resetAllMocks()
  vi.mocked(api.getSnapshots).mockImplementation(async currency => cast(page(currency)))
  vi.mocked(api.getSnapshot).mockResolvedValue(cast(snapshot()))
  vi.mocked(api.createSnapshot).mockResolvedValue(cast(snapshot()))
  vi.mocked(api.archiveFxReference).mockResolvedValue(cast({ requested_date: '2026-01-01', batch, checked_at: '2026-01-02T00:00:00Z', observation_only: true, warnings: [] }))
  vi.mocked(api.getPortfolioReturns).mockResolvedValue(cast({ base_currency: 'CNY', snapshot_count: 0, twr_status: 'NO_SNAPSHOTS', twr_cumulative: null, mwr_status: 'NO_SNAPSHOTS', mwr_annualized: null, mwr_from: null, mwr_to: null, periods: [], warnings: [] }))
  vi.mocked(api.getBackfillCandidates).mockResolvedValue(cast({
    base_currency: 'CNY',
    latest_snapshot_at: null,
    items: [
      { trade_date: '2026-12-11', close_at: '2026-12-11T07:00:00Z', already_covered: false },
      { trade_date: '2026-12-10', close_at: '2026-12-10T07:00:00Z', already_covered: true },
    ],
  }))
  vi.mocked(api.backfillSnapshot).mockResolvedValue(cast({ ...snapshot('COMPARABLE'), kind: 'HISTORICAL_CLOSE_BACKFILL', valuation: { ...snapshot().valuation, complete: true, net_asset_value: '11200', cash_balance: '10000', market_value: '1200' } }))
})
describe('观察快照', () => {
  it('收益分析不把无快照呈现为0收益，并标注覆盖不足', async () => {
    const wrapper = mount(SnapshotsPanel); await flushPromises()
    expect(api.getPortfolioReturns).toHaveBeenCalledWith('CNY', expect.objectContaining({ signal: expect.any(AbortSignal) }))
    const panel = wrapper.get('[data-testid="portfolio-return-analysis"]')
    expect(panel.text()).toContain('尚无快照')
    expect(panel.text()).not.toContain('0%')
    wrapper.unmount()
  })
  it('百分比按十进制定点数展示TWR/MWR与现金流区间状态', async () => {
    vi.mocked(api.getPortfolioReturns).mockResolvedValue(cast({
      base_currency: 'CNY', snapshot_count: 2, twr_status: 'AVAILABLE', twr_cumulative: '0.1',
      mwr_status: 'AVAILABLE', mwr_annualized: '0.05', mwr_from: '2026-01-01T00:00:00Z', mwr_to: '2026-02-01T00:00:00Z',
      periods: [{ from_snapshot_id: 'a', to_snapshot_id: 'b', from_time: '2026-01-01T00:00:00Z', to_time: '2026-02-01T00:00:00Z', interval_pnl: '10', external_net_flow: '0', return_rate: '0.1', status: 'TWR_COMPUTABLE' }], warnings: [],
    }))
    const wrapper = mount(SnapshotsPanel); await flushPromises()
    const panel = wrapper.get('[data-testid="portfolio-return-analysis"]')
    expect(panel.text()).toContain('10%')
    expect(panel.text()).toContain('5%')
    expect(panel.text()).not.toContain('1,000%')
    expect(panel.text()).toContain('2026/2/1')
    wrapper.unmount()
  })
  it('切换基准币种后迟到的旧收益响应不能覆盖新币种结果', async () => {
    let resolveOld!: (value: never) => void
    vi.mocked(api.getPortfolioReturns).mockImplementationOnce(() => new Promise(done => { resolveOld = done }))
    const wrapper = mount(SnapshotsPanel)
    await flushPromises()
    await wrapper.get('[aria-label="快照基准币种"]').setValue('USD')
    await flushPromises()
    expect(api.getPortfolioReturns).toHaveBeenLastCalledWith('USD', expect.objectContaining({ signal: expect.any(AbortSignal) }))
    resolveOld(cast({ base_currency: 'CNY', snapshot_count: 0, twr_status: 'NO_SNAPSHOTS', twr_cumulative: null, mwr_status: 'NO_SNAPSHOTS', mwr_annualized: null, periods: [], warnings: [] }))
    await flushPromises()
    expect(wrapper.get('[data-testid="portfolio-return-analysis"]').text()).toContain('USD')
    wrapper.unmount()
  })
  it('空列表只发 GET，不自动生成或归档', async () => {
    vi.mocked(api.getSnapshots).mockResolvedValue(cast({ items: [], page: 1, page_size: 20, total: 0 }))
    const wrapper = mount(SnapshotsPanel); await flushPromises()
    expect(wrapper.text()).toContain('当前基准币种尚无观察快照')
    expect(api.createSnapshot).not.toHaveBeenCalled(); expect(api.archiveFxReference).not.toHaveBeenCalled()
    wrapper.unmount()
  })
  it('不完整估值不伪装零，精确显示大金额小计，首次没有差额', async () => {
    const wrapper = mount(SnapshotsPanel); await flushPromises()
    await wrapper.findAll('button').find(button => button.text() === '查看冻结详情')!.trigger('click'); await flushPromises()
    expect(wrapper.text()).toContain('12,345,678,901,234,567.12345678')
    expect(wrapper.text()).toContain('已覆盖资产小计（非总资产）')
    expect(wrapper.find('.snapshot-detail').text()).toContain('净资产总额未覆盖')
    expect(wrapper.text()).toContain('首次快照，暂无区间差额')
    expect(wrapper.text()).toContain('暂无可比差额')
    expect(api.createSnapshot).not.toHaveBeenCalled()
    wrapper.unmount()
  })
  it('五种比较状态各自清晰标识', () => {
    expect(snapshotStatusLabel('FIRST_SNAPSHOT')).toContain('首次')
    expect(snapshotStatusLabel('INCOMPLETE_VALUATION')).toContain('估值不完整')
    expect(snapshotStatusLabel('LEDGER_REVISED')).toContain('账本追溯调整')
    expect(snapshotStatusLabel('MISSING_FLOW_FX')).toContain('缺少历史资金流汇率')
    expect(snapshotStatusLabel('COMPARABLE')).toBe('区间观察差额')
  })
  it('首次点击仅预览，确认后才提交，失败保持 UUID 和载荷并冻结修改', async () => {
    const { state, wrapper } = setup()
    state.editNote('冻结备注'); state.preview()
    expect(api.createSnapshot).not.toHaveBeenCalled()
    const body = { ...state.confirmation.value }
    vi.mocked(api.createSnapshot).mockRejectedValueOnce(new ApiError('超时', 0, 'TIMEOUT', 'test'))
    await state.confirmCreate()
    expect(state.uncertain.value).toBe(true); expect(state.busy.value).toBe(true)
    state.editNote('禁止修改'); await state.selectCurrency('USD'); state.cancelPreview()
    expect(state.note.value).toBe('冻结备注'); expect(state.baseCurrency.value).toBe('CNY')
    expect(state.confirmation.value).toEqual(body)
    await state.confirmCreate()
    expect(api.createSnapshot).toHaveBeenNthCalledWith(1, body, expect.anything())
    expect(api.createSnapshot).toHaveBeenNthCalledWith(2, body, expect.anything())
    expect(state.uncertain.value).toBe(false); expect(state.busy.value).toBe(false)
    state.preview(); expect(state.confirmation.value?.request_id).not.toBe(body.request_id)
    wrapper.unmount()
  })
  it('明确400错误后修改内容会更换 UUID，不能复用不同载荷', async () => {
    const { state, wrapper } = setup(); state.preview()
    const oldId = state.confirmation.value?.request_id
    vi.mocked(api.createSnapshot).mockRejectedValueOnce(new ApiError('无效', 400, 'INVALID', 'test'))
    await state.confirmCreate(); expect(state.uncertain.value).toBe(false)
    state.editNote('新内容'); expect(state.confirmation.value).toBeNull()
    state.preview(); expect(state.confirmation.value?.request_id).not.toBe(oldId)
    wrapper.unmount()
  })
  it('双击确认只发送一个 POST，提交中不切币种', async () => {
    const { state, wrapper } = setup(); state.preview()
    let resolve!: (value: never) => void
    vi.mocked(api.createSnapshot).mockImplementationOnce(() => new Promise(done => { resolve = done }))
    const pending = state.confirmCreate(); await state.confirmCreate(); await state.selectCurrency('USD')
    expect(api.createSnapshot).toHaveBeenCalledTimes(1); expect(state.baseCurrency.value).toBe('CNY')
    resolve(cast(snapshot())); await pending; wrapper.unmount()
  })
  it('旧币种迟到列表不会覆盖新币种', async () => {
    const { state, wrapper } = setup(); let resolve!: (value: never) => void
    vi.mocked(api.getSnapshots).mockImplementationOnce(() => new Promise(done => { resolve = done }))
    const pending = state.load(); await state.selectCurrency('USD'); resolve(cast(page('CNY'))); await pending
    expect(state.list.value?.items[0]?.base_currency).toBe('USD'); wrapper.unmount()
  })
  it('退出清除草稿详情，旧请求不能回填新会话', async () => {
    const { state, wrapper } = setup(); let resolve!: (value: never) => void
    state.editNote('私有草稿'); state.preview()
    vi.mocked(api.getSnapshot).mockImplementationOnce(() => new Promise(done => { resolve = done }))
    const pending = state.selectSnapshot('snapshot'); useAuthStore().logout(); resolve(cast(snapshot())); await pending
    expect(state.detail.value).toBeNull(); expect(state.note.value).toBe(''); expect(state.confirmation.value).toBeNull(); expect(state.list.value).toBeNull()
    wrapper.unmount()
  })
  it('仅最新详情请求可填充详情，并验证同基准币种', async () => {
    const { state, wrapper } = setup(); let resolve!: (value: never) => void
    vi.mocked(api.getSnapshot).mockImplementationOnce(() => new Promise(done => { resolve = done }))
    const pending = state.selectSnapshot('old'); await state.selectSnapshot('new'); resolve(cast({ ...snapshot(), id: 'old' })); await pending
    expect(state.detail.value?.id).toBe('snapshot')
    vi.mocked(api.getSnapshot).mockResolvedValueOnce(cast({ ...snapshot(), base_currency: 'USD' })); await state.selectSnapshot('other')
    expect(state.detail.value).toBeNull(); expect(state.detailError.value).toContain('当前基准币种'); wrapper.unmount()
  })
  it('缺历史汇率只能显式归档，归档不会改写旧快照且尝试失败也冷却60秒', async () => {
    const missing = { ...snapshot('MISSING_FLOW_FX'), comparison: { ...snapshot('MISSING_FLOW_FX').comparison, missing_fx_dates: ['2026-01-01'], flows: [{ entry_id: 'flow', account_id: 'account', occurred_at: '2026-01-01T00:00:00Z', currency: 'USD', native_amount: '-12345678901234567.12345678', base_amount: null, fx_basis: 'MISSING', fx_batch: null }] } }
    vi.mocked(api.getSnapshot).mockResolvedValue(cast(missing))
    const wrapper = mount(SnapshotsPanel); await flushPromises()
    await wrapper.findAll('button').find(button => button.text() === '查看冻结详情')!.trigger('click'); await flushPromises()
    expect(api.archiveFxReference).not.toHaveBeenCalled()
    const frozen = wrapper.find('.snapshot-detail').text()
    expect(frozen).toContain('-12,345,678,901,234,567.12345678')
    await wrapper.findAll('button').find(button => button.text() === '2026-01-01')!.trigger('click')
    await wrapper.findAll('button').find(button => button.text() === '获取历史日参考并归档')!.trigger('click'); await flushPromises()
    expect(api.archiveFxReference).toHaveBeenCalledTimes(1)
    expect(wrapper.find('.snapshot-detail').text()).toBe(frozen)
    expect(api.getSnapshot).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('历史快照不回写，请创建新观察快照')
    wrapper.unmount()
    const { state, wrapper: host } = setup(); state.referenceDate.value = '2026-01-01'
    vi.mocked(api.archiveFxReference).mockRejectedValueOnce(new Error('失败'))
    await state.archiveReference(); expect(state.cooldown.value).toBe(60)
    await state.archiveReference(); expect(api.archiveFxReference).toHaveBeenCalledTimes(2)
    host.unmount()
  })

  it('按历史收盘价补录快照：提交日期与备注并回显区间差额', async () => {
    const wrapper = mount(SnapshotsPanel); await flushPromises()
    await wrapper.get('[aria-label="补录交易日"]').setValue('2026-01-05')
    await wrapper.get('[aria-label="补录备注"]').setValue('补昨天')
    await wrapper.get('[data-testid="backfill-form"]').trigger('submit')
    await flushPromises()
    const body = vi.mocked(api.backfillSnapshot).mock.calls[0]![0]
    expect(body.base_currency).toBe('CNY')
    expect(body.trade_date).toBe('2026-01-05')
    expect(body.note).toBe('补昨天')
    expect(body.request_id).toMatch(/-/)
    const result = wrapper.get('[data-testid="backfill-result"]')
    expect(result.text()).toContain('11,200')
    expect(result.text()).toContain('与前一快照差额')
    wrapper.unmount()
  })

  it('候选日期从早到晚排列，已被覆盖的置灰，点一下填入交易日', async () => {
    const wrapper = mount(SnapshotsPanel); await flushPromises()
    const chips = wrapper.findAll('[data-testid^="candidate-"]')
    expect(chips.map(chip => chip.attributes('data-testid'))).toEqual(['candidate-2026-12-10', 'candidate-2026-12-11'])
    expect(chips[0]!.attributes('disabled')).toBeDefined()
    await chips[1]!.trigger('click')
    expect((wrapper.get('[aria-label="补录交易日"]').element as HTMLInputElement).value).toBe('2026-12-11')
    wrapper.unmount()
  })
})
