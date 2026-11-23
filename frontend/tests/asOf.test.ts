import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent } from 'vue'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import HistoricalLedgerPanel from '../src/modules/portfolio/components/HistoricalLedgerPanel.vue'
import { ledgerTimeToUtc, useHistoricalLedger } from '../src/modules/portfolio/composables/useHistoricalLedger'
import * as api from '../src/modules/portfolio/api/asOf'
import { useAuthStore } from '../src/modules/auth'
import { ApiError } from '../src/shared/api/client'
import type { PortfolioAccount } from '../src/modules/portfolio/types'
vi.mock('../src/modules/portfolio/api/asOf', () => ({ queryAsOf: vi.fn() }))
const cast = (value: unknown) => value as never
const accounts = [{ id: 'a', name: '测试账户', currency: 'CNY', is_active: true }, { id: 'b', name: '停用账户', currency: 'USD', is_active: false }] as PortfolioAccount[]
const response = (accountId = 'a', view = 'RECORDED') => ({ account_id: accountId, cutoff: '2026-01-01T00:00:00Z', known_at: '2026-01-01T00:00:00Z', view, summary: { account: accounts.find(a => a.id === accountId), checked_at: '2026-01-02T00:00:00Z', cash_balance: '12345678901234567.12345678', total_cost: '0', realized_pnl: '-12.3', dividend_income: '0', standalone_fees: '0', external_net_flow: '0', internal_net_flow: '0', positions: [], warnings: [] }, included_entry_ids: ['entry'], reversed_entry_ids: ['reversed'], excluded_late_entry_count: 2, audit_sha256: 'abcdef0123456789', policy_version: 'as-of-v1', metadata_basis: 'CURRENT_METADATA', warnings: ['测试重放警告'] })
function setup() {
  let state!: ReturnType<typeof useHistoricalLedger>
  const wrapper = mount(defineComponent({ setup() { state = useHistoricalLedger({ accounts, selected: 'b' }); return () => null } }))
  state.cutoff.value = '2026-01-01T08:00:00'
  return { state, wrapper }
}
beforeEach(() => {
  setActivePinia(createPinia()); vi.resetAllMocks(); useAuthStore().authenticated = true
  vi.mocked(api.queryAsOf).mockImplementation(async (id, body) => cast(response(id, body.view)))
})
describe('历史账本', () => {
  it('首次挂载不查询，并选中父页当前账户，保留停用账户', () => {
    const { state, wrapper } = setup()
    expect(state.accountId.value).toBe('b'); expect(api.queryAsOf).not.toHaveBeenCalled(); wrapper.unmount()
  })
  it('北京时间独立于浏览器时区转换UTC，验证秒和跨日', () => {
    expect(ledgerTimeToUtc('2026-01-01T00:15:23')).toBe('2025-12-31T16:15:23.000Z')
    expect(ledgerTimeToUtc('2026-01-01T08:00')).toBe('2026-01-01T00:00:00.000Z')
    expect(() => ledgerTimeToUtc('2026-02-30T08:00:00')).toThrow('有效')
    expect(() => ledgerTimeToUtc('2999-01-01T08:00:00')).toThrow('晚于现在')
  })
  it('明确查询只提交一次，默认知悉时间省略，重述必须省略知悉时间', async () => {
    const { state, wrapper } = setup(); await state.query()
    expect(api.queryAsOf).toHaveBeenCalledTimes(1)
    expect(api.queryAsOf).toHaveBeenLastCalledWith('b', { cutoff: '2026-01-01T00:00:00.000Z', view: 'RECORDED' }, expect.anything())
    state.customKnownAt.value = true; state.knownAt.value = '2026-01-02T08:00:00'; await state.query()
    expect(vi.mocked(api.queryAsOf).mock.calls[1]![1].known_at).toBe('2026-01-02T00:00:00.000Z')
    state.view.value = 'RESTATED'; await state.query()
    expect(vi.mocked(api.queryAsOf).mock.calls[2]![1]).not.toHaveProperty('known_at'); wrapper.unmount()
  })
  it('本地阻止知悉时间早于业务截止或晚于现在', async () => {
    const { state, wrapper } = setup(); state.customKnownAt.value = true; state.knownAt.value = '2025-12-31T08:00:00'; await state.query()
    expect(state.error.value).toContain('不能早于'); expect(api.queryAsOf).not.toHaveBeenCalled()
    state.knownAt.value = '2999-01-01T08:00:00'; await state.query()
    expect(state.error.value).toContain('晚于现在'); expect(api.queryAsOf).not.toHaveBeenCalled(); wrapper.unmount()
  })
  it('修改条件取消请求，迟到旧账户响应不能覆盖新结果', async () => {
    const { state, wrapper } = setup(); let resolve!: (value: never) => void
    vi.mocked(api.queryAsOf).mockImplementationOnce(() => new Promise(done => { resolve = done }))
    const pending = state.query(); const signal = vi.mocked(api.queryAsOf).mock.calls[0]![2]!.signal!
    state.accountId.value = 'a'; expect(signal.aborted).toBe(true); await state.query()
    resolve(cast(response('b'))); await pending
    expect(state.result.value?.account_id).toBe('a'); state.cutoff.value = '2026-01-01T09:00:00'
    expect(state.result.value).toBeNull(); expect(api.queryAsOf).toHaveBeenCalledTimes(2); wrapper.unmount()
  })
  it('切换视图不自动请求，旧视图迟到响应被忽略', async () => {
    const { state, wrapper } = setup(); let resolve!: (value: never) => void
    vi.mocked(api.queryAsOf).mockImplementationOnce(() => new Promise(done => { resolve = done }))
    const pending = state.query(); state.view.value = 'RESTATED'
    expect(api.queryAsOf).toHaveBeenCalledTimes(1); await state.query()
    resolve(cast(response('b', 'RECORDED'))); await pending
    expect(state.result.value?.view).toBe('RESTATED'); wrapper.unmount()
  })
  it('未指定账户默认第一项，返回错误账户或视图拒绝展示', async () => {
    const wrapper = mount(HistoricalLedgerPanel, { props: { accounts } })
    expect((wrapper.find('select').element as HTMLSelectElement).value).toBe('a'); wrapper.unmount()
    const { state, wrapper: host } = setup()
    vi.mocked(api.queryAsOf).mockResolvedValueOnce(cast(response('a'))); await state.query()
    expect(state.result.value).toBeNull(); expect(state.error.value).toContain('不一致'); host.unmount()
  })
  it('退出清理草稿及数据，阻止旧会话响应回填和未鉴权POST', async () => {
    const { state, wrapper } = setup(); let resolve!: (value: never) => void
    vi.mocked(api.queryAsOf).mockImplementationOnce(() => new Promise(done => { resolve = done }))
    const pending = state.query(); useAuthStore().logout(); resolve(cast(response('b'))); await pending
    expect(state.result.value).toBeNull(); expect(state.accountId.value).toBe(''); expect(state.cutoff.value).toBe('')
    state.accountId.value = 'a'; await state.query(); expect(api.queryAsOf).toHaveBeenCalledTimes(1)
    expect(state.error.value).toContain('身份'); wrapper.unmount()
  })
  it('最新失败清空旧结果，409呈现实际业务信息与请求ID', async () => {
    const { state, wrapper } = setup(); await state.query(); expect(state.result.value).not.toBeNull()
    vi.mocked(api.queryAsOf).mockRejectedValueOnce(new ApiError('历史重放存在负持仓，无法生成', 409, 'AS_OF_INVALID_HISTORY', 'request-id'))
    await state.query(); expect(state.result.value).toBeNull(); expect(state.error.value).toContain('历史重放存在负持仓')
    expect(state.error.value).toContain('AS_OF_INVALID_HISTORY'); expect(state.error.value).toContain('request-id'); expect(state.error.value).not.toContain('名称或证券'); wrapper.unmount()
  })
  it('空账户显示提示且无请求、无错误', async () => {
    const wrapper = mount(HistoricalLedgerPanel, { props: { accounts: [] } }); await flushPromises()
    expect(wrapper.text()).toContain('尚无账户'); expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    expect(api.queryAsOf).not.toHaveBeenCalled(); wrapper.unmount()
  })
  it('精确展示超过2^53的金额、当前资料口径、审计和实际北京时间，无市值字段', async () => {
    const wrapper = mount(HistoricalLedgerPanel, { props: { accounts } })
    await wrapper.find('input[type="datetime-local"]').setValue('2026-01-01T08:00:00'); await wrapper.find('form').trigger('submit'); await flushPromises()
    const text = wrapper.find('.historical-result').text()
    expect(text).toContain('12,345,678,901,234,567.12345678'); expect(text).toContain('账户名称、证券名称和启停状态为当前资料')
    expect(text).toContain('纳入 1 条'); expect(text).toContain('纠错排除 1 条'); expect(text).toContain('晚录排除 2 条'); expect(text).toContain('abcdef0123456789')
    expect(text).toContain('GMT+8'); expect(text).toContain('测试重放警告'); expect(text).not.toMatch(/市值|净资产|浮动盈亏/)
    expect(wrapper.find('.portfolio-loss').text()).toBe('-12.3'); wrapper.unmount()
  })
  it('卸载清空数据并中止请求，迟到响应不能恢复', async () => {
    const { state, wrapper } = setup(); let resolve!: (value: never) => void
    vi.mocked(api.queryAsOf).mockImplementationOnce(() => new Promise(done => { resolve = done }))
    const pending = state.query(); wrapper.unmount(); resolve(cast(response('b'))); await pending
    expect(state.result.value).toBeNull(); expect(state.cutoff.value).toBe(''); expect(state.loading.value).toBe(false)
  })
})
