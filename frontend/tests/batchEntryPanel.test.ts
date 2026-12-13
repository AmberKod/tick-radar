import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import BatchEntryPanel from '../src/modules/portfolio/components/BatchEntryPanel.vue'
import { batchPayload, newBatchRow } from '../src/modules/portfolio/composables/batchDraft'
import * as api from '../src/modules/portfolio/api'
import * as marketApi from '../src/modules/market/api'
import type { SecurityDTO } from '../src/modules/securities'
import type { PortfolioAccount, PortfolioBatchResult } from '../src/modules/portfolio/types'

vi.mock('../src/modules/portfolio/api', () => ({ createBatchEntries: vi.fn() }))
vi.mock('../src/modules/market/api', () => ({ getSparklines: vi.fn() }))

const account: PortfolioAccount = { id: 'a', name: '测试人民币', currency: 'CNY', is_active: true, created_at: '', updated_at: '' }
const maotai: SecurityDTO = { id: 's1', symbol: 'CN:600519', name: '贵州茅台', currency: 'CNY', market: 'CN', exchange: 'SSE', security_type: 'STOCK', status: 'ACTIVE', source: 'MANUAL', asset_class: 'EQUITY', venue_symbol: null, underlying_symbol: null, settle_asset: null, created_at: '', updated_at: '' }
const searchStub = { data: () => ({ pick: maotai }), template: '<button data-testid="pick" @click="$emit(\'select\', pick)" />' }
const entry = { id: 'e1', account_id: 'a', sequence: 1, request_id: 'r', kind: 'BUY', occurred_at: '2026-01-01T10:00:00Z', security_id: 's1', symbol: 'CN:600519', security_name: '贵州茅台', currency: 'CNY', quantity: '100.00000000', price: '10.00000000', amount: '0.00000000', fee: '0.00000000', tax: '0.00000000', split_new_shares: null, split_old_shares: null, split_quantity_step: null, gross_amount: '1000.00000000', cash_delta: '-1000.00000000', status: 'ACTIVE', reversal_of_id: null, reversed_by_id: null, note: '', created_at: '' } as PortfolioBatchResult['entries'][number]
const result: PortfolioBatchResult = { account_id: 'a', count: 1, replayed: false, entries: [entry] }

function setup() {
  return mount(BatchEntryPanel, { props: { account, busy: false }, global: { stubs: { SecuritySearch: searchStub } } })
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(marketApi.getSparklines).mockResolvedValue({
    items: [{ symbol: 'CN:600519', market: 'CN', currency: 'CNY', source: 'tencent_history_public', points: [{ date: '2026-12-11', close: '1542' }], point_count: 1, first_close: '1542', last_close: '1542', period_change_percent: '0', cached: false, error: null }],
  } as never)
})

describe('批量记账', () => {
  it('选证券加一行买入，一次提交整批', async () => {
    vi.mocked(api.createBatchEntries).mockResolvedValue(result)
    const wrapper = setup()
    await wrapper.get('[data-testid="pick"]').trigger('click')
    await wrapper.findAll('button').find(item => item.text() === '添加一行')!.trigger('click')
    await wrapper.get('[aria-label="数量1"]').setValue('100')
    await wrapper.get('[aria-label="价格1"]').setValue('10')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    const [accountId, body] = vi.mocked(api.createBatchEntries).mock.calls[0]!
    expect(accountId).toBe('a')
    expect(body.entries).toHaveLength(1)
    expect(body.entries[0]).toMatchObject({ kind: 'BUY', security_id: 's1', quantity: '100', price: '10' })
    expect(wrapper.get('[data-testid="batch-result"]').text()).toContain('已提交 1 笔流水')
    expect(wrapper.findAll('[data-testid^="batch-row-"]')).toHaveLength(0)
    expect(wrapper.emitted('changed')).toHaveLength(1)
  })

  it('现金类行不需要证券，切换类型后可直接添加', async () => {
    const wrapper = setup()
    await wrapper.get('[aria-label="待添加行类型"]').setValue('DEPOSIT')
    expect(wrapper.text()).not.toContain('选择证券：')
    await wrapper.findAll('button').find(item => item.text() === '添加一行')!.trigger('click')
    await wrapper.get('[aria-label="金额1"]').setValue('1000')
    expect(wrapper.findAll('[data-testid^="batch-row-"]')).toHaveLength(1)
  })

  it('交易行未选证券时不能添加，且逐行报错定位到行号', () => {
    const wrapper = setup()
    expect(wrapper.findAll('button').find(item => item.text() === '添加一行')!.attributes('disabled')).toBeDefined()
    const row = newBatchRow('BUY', maotai)
    expect(() => batchPayload([row], '2026-01-01T10:00', account, 'r')).toThrow('第1行：金额与数量须为非负十进制数')
    expect(() => batchPayload([], '2026-01-01T10:00', account, 'r')).toThrow('请至少添加一行流水')
    const filled = { ...row, quantity: '100', price: '10' }
    expect(() => batchPayload([filled, { ...filled, key: 'x' }], '2026-01-01T10:00', account, 'r')).toThrow('完全重复')
    expect(batchPayload([filled], '2026-01-01T10:00', account, 'r').entries[0]).not.toHaveProperty('request_id')
  })

  it('按最近收盘价只补空白价格，手填价格不被覆盖', async () => {
    const wrapper = setup()
    await wrapper.get('[data-testid="pick"]').trigger('click')
    await wrapper.findAll('button').find(item => item.text() === '添加一行')!.trigger('click')
    await wrapper.get('[data-testid="pick"]').trigger('click')
    await wrapper.findAll('button').find(item => item.text() === '添加一行')!.trigger('click')
    await wrapper.get('[aria-label="价格2"]').setValue('1500')
    await wrapper.get('[data-testid="prefill-batch-prices"]').trigger('click')
    await flushPromises()
    expect(marketApi.getSparklines).toHaveBeenCalledWith(['CN:600519'], 5)
    expect((wrapper.get('[aria-label="价格1"]').element as HTMLInputElement).value).toBe('1542')
    expect((wrapper.get('[aria-label="价格2"]').element as HTMLInputElement).value).toBe('1500')
    expect(wrapper.text()).toContain('已按最近收盘价填入 1 行')
    expect(wrapper.text()).toContain('按 2026-12-11 收盘 1542 填入')
    wrapper.unmount()
  })
})
