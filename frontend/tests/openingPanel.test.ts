import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import OpeningPanel from '../src/modules/portfolio/components/OpeningPanel.vue'
import { openingPayload, openingPreview, newOpeningRow } from '../src/modules/portfolio/composables/openingDraft'
import * as api from '../src/modules/portfolio/api'
import * as snapshotsApi from '../src/modules/portfolio/api/snapshots'
import * as marketApi from '../src/modules/market/api'
import type { SecurityDTO } from '../src/modules/securities'
import type { PortfolioAccount, PortfolioOpeningResult } from '../src/modules/portfolio/types'

vi.mock('../src/modules/portfolio/api', () => ({ createOpening: vi.fn() }))
vi.mock('../src/modules/portfolio/api/snapshots', () => ({ backfillSnapshot: vi.fn(), getBackfillCandidates: vi.fn() }))
vi.mock('../src/modules/market/api', () => ({ getSparklines: vi.fn() }))

const account: PortfolioAccount = { id: 'a', name: '测试人民币', currency: 'CNY', is_active: true, created_at: '', updated_at: '' }
const maotai: SecurityDTO = { id: 's1', symbol: 'CN:600519', name: '贵州茅台', currency: 'CNY', market: 'CN', exchange: 'SSE', security_type: 'STOCK', status: 'ACTIVE', source: 'MANUAL', asset_class: 'EQUITY', venue_symbol: null, underlying_symbol: null, settle_asset: null, created_at: '', updated_at: '' }
const pingan: SecurityDTO = { ...maotai, id: 's2', symbol: 'CN:601318', name: '中国平安' }
const apple: SecurityDTO = { ...maotai, id: 's3', symbol: 'US:AAPL', name: '苹果', currency: 'USD', market: 'US', exchange: 'NASDAQ' }
const searchStub = { data: () => ({ a: maotai, b: pingan, c: apple }), template: '<div><button data-testid="pick-a" @click="$emit(\'select\', a)" /><button data-testid="pick-b" @click="$emit(\'select\', b)" /><button data-testid="pick-c" @click="$emit(\'select\', c)" /></div>' }
const result: PortfolioOpeningResult = {
  account_id: 'a', currency: 'CNY', replayed: false, occurred_at: '2026-01-01T10:00:00Z', position_count: 1,
  cost_total: '1000.00000000', fee_total: '5.00000000', cash: '10.00000000', deposit_total: '1015.00000000',
  deposit: { id: 'e1', account_id: 'a', sequence: 1, request_id: 'r', kind: 'DEPOSIT', occurred_at: '2026-01-01T10:00:00Z', security_id: null, symbol: null, security_name: null, currency: 'CNY', quantity: '0', price: '0', amount: '1015', fee: '0', tax: '0', gross_amount: '1015', cash_delta: '1015', status: 'ACTIVE', reversal_of_id: null, reversed_by_id: null, note: '', created_at: '' },
  positions: [{ security_id: 's1', symbol: 'CN:600519', security_name: '贵州茅台', entry_id: 'e2', quantity: '100.00000000', price: '10.00000000', fee: '5.00000000', tax: '0.00000000', cost: '1005.00000000' }],
}

function setup() {
  return mount(OpeningPanel, { props: { account, busy: false }, global: { stubs: { SecuritySearch: searchStub } } })
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(snapshotsApi.getBackfillCandidates).mockResolvedValue({
    base_currency: 'CNY',
    latest_snapshot_at: null,
    items: [
      { trade_date: '2026-01-06', close_at: '2026-01-06T07:00:00Z', already_covered: false },
      { trade_date: '2026-01-05', close_at: '2026-01-05T07:00:00Z', already_covered: true },
    ],
  } as never)
  vi.mocked(marketApi.getSparklines).mockResolvedValue({
    items: [
      { symbol: 'CN:600519', market: 'CN', currency: 'CNY', source: 'tencent_history_public', points: [{ date: '2026-12-11', close: '1542' }], point_count: 1, first_close: '1542', last_close: '1542', period_change_percent: '0', cached: false, error: null },
      { symbol: 'CN:601318', market: 'CN', currency: 'CNY', source: 'tencent_history_public', points: [{ date: '2026-12-11', close: '52.3' }], point_count: 1, first_close: '52.3', last_close: '52.3', period_change_percent: '0', cached: false, error: null },
    ],
  } as never)
})

describe('期初建仓', () => {
  it('添加标的、按成本价加费用加现金反推入金金额并提交', async () => {
    vi.mocked(api.createOpening).mockResolvedValue(result)
    const wrapper = setup()
    await wrapper.get('[data-testid="pick-a"]').trigger('click')
    await wrapper.get('[aria-label="数量1"]').setValue('100')
    await wrapper.get('[aria-label="成本价1"]').setValue('10')
    await wrapper.get('[aria-label="手续费1"]').setValue('5')
    await wrapper.get('[aria-label="期初现金"]').setValue('10')
    expect(wrapper.text()).toContain('1,015')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    const body = vi.mocked(api.createOpening).mock.calls[0]!
    expect(body[0]).toBe('a')
    expect(body[1].cash).toBe('10')
    expect(body[1].positions).toEqual([{ security_id: 's1', quantity: '100', price: '10', fee: '5', tax: '0' }])
    expect(body[1].occurred_at).toMatch(/Z$/)
    expect(wrapper.get('[data-testid="opening-result"]').text()).toContain('1,015')
    expect(wrapper.findAll('[data-testid="opening-row-0"]')).toHaveLength(0)
    expect(wrapper.emitted('changed')).toHaveLength(1)
  })

  it('沪深非整数股与币种不一致都在本地拦下，不发请求', async () => {
    const wrapper = setup()
    await wrapper.get('[data-testid="pick-a"]').trigger('click')
    await wrapper.get('[aria-label="数量1"]').setValue('100.5')
    await wrapper.get('[aria-label="成本价1"]').setValue('10')
    expect(wrapper.text()).toContain('沪深京和港股数量须为整数股/份')
    await wrapper.get('[aria-label="数量1"]').setValue('100')
    await wrapper.get('[data-testid="pick-c"]').trigger('click')
    expect(wrapper.text()).toContain('证券币种为USD，与账户币种CNY不一致')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(api.createOpening).not.toHaveBeenCalled()
  })

  it('同一标的重复加入直接提示，不产生两行', async () => {
    const wrapper = setup()
    await wrapper.get('[data-testid="pick-a"]').trigger('click')
    await wrapper.get('[data-testid="pick-a"]').trigger('click')
    expect(wrapper.text()).toContain('已在清单中')
    expect(wrapper.findAll('[data-testid^="opening-row-"]')).toHaveLength(1)
  })

  it('载荷构造按行报错且拒绝重复标的与空清单', () => {
    const row = newOpeningRow(maotai)
    expect(() => openingPayload([], '0', '2026-01-01T10:00', '', account, 'r')).toThrow('请至少添加一行持仓')
    expect(() => openingPayload([row], '0', '2026-01-01T10:00', '', account, 'r')).toThrow('第1行：数量须为')
    const filled = { ...row, quantity: '100', price: '10' }
    expect(() => openingPayload([filled, { ...filled, key: 'x' }], '0', '2026-01-01T10:00', '', account, 'r')).toThrow('已在清单中')
    expect(openingPayload([filled], '2.5', '2026-01-01T10:00', '', account, 'r').cash).toBe('2.5')
    expect(openingPreview([filled], '2.5')).toMatchObject({ cost: '1000.00000000', total: '1002.50000000' })
  })

  it('建仓成功后给出一键补录昨日收盘快照，已被覆盖的日期不可点', async () => {
    vi.mocked(api.createOpening).mockResolvedValue(result)
    vi.mocked(snapshotsApi.backfillSnapshot).mockResolvedValue({
      kind: 'HISTORICAL_CLOSE_BACKFILL',
      valuation: { complete: true, net_asset_value: '11200.00000000' },
      comparison: { status: 'COMPARABLE', interval_pnl: '1648.00000000' },
    } as never)
    const wrapper = setup()
    await wrapper.get('[data-testid="pick-a"]').trigger('click')
    await wrapper.get('[aria-label="数量1"]').setValue('100')
    await wrapper.get('[aria-label="成本价1"]').setValue('10')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(snapshotsApi.getBackfillCandidates).toHaveBeenCalledWith('CNY', 3)
    expect(wrapper.get('[data-testid="backfill-2026-01-05"]').attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid="backfill-2026-01-06"]').trigger('click')
    await flushPromises()
    const body = vi.mocked(snapshotsApi.backfillSnapshot).mock.calls[0]![0]
    expect(body.base_currency).toBe('CNY')
    expect(body.trade_date).toBe('2026-01-06')
    expect(body.note).toContain('2026-01-06')
    expect(body.request_id).toMatch(/-/)
    const shown = wrapper.get('[data-testid="opening-backfill-result"]').text()
    expect(shown).toContain('11,200')
    expect(shown).toContain('1,648')
    wrapper.unmount()
  })

  it('按最近收盘价一键填入成本价，并标注来源日期', async () => {
    const wrapper = setup()
    await wrapper.get('[data-testid="pick-a"]').trigger('click')
    await wrapper.get('[data-testid="pick-b"]').trigger('click')
    await wrapper.get('[data-testid="prefill-prices"]').trigger('click')
    await flushPromises()
    expect(marketApi.getSparklines).toHaveBeenCalledWith(['CN:600519', 'CN:601318'], 5)
    expect((wrapper.get('[aria-label="成本价1"]').element as HTMLInputElement).value).toBe('1542')
    expect((wrapper.get('[aria-label="成本价2"]').element as HTMLInputElement).value).toBe('52.3')
    expect(wrapper.text()).toContain('按 2026-12-11 收盘 1542 填入')
    await wrapper.get('[aria-label="数量1"]').setValue('100')
    await wrapper.get('[aria-label="数量2"]').setValue('100')
    expect(wrapper.text()).toContain('159,430')
    await wrapper.get('[aria-label="成本价1"]').setValue('1500')
    expect(wrapper.text()).not.toContain('按 2026-12-11 收盘 1542 填入')
    wrapper.unmount()
  })

  it('取不到收盘价的标的提示手动填写，其余照常填入', async () => {
    vi.mocked(marketApi.getSparklines).mockResolvedValue({
      items: [
        { symbol: 'CN:600519', market: 'CN', currency: 'CNY', source: 'tencent_history_public', points: [], point_count: 0, first_close: null, last_close: null, period_change_percent: null, cached: false, error: { code: 'UPSTREAM', message: '无数据' } },
      ],
    } as never)
    const wrapper = setup()
    await wrapper.get('[data-testid="pick-a"]').trigger('click')
    await wrapper.get('[data-testid="prefill-prices"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('CN:600519 取不到最近收盘价')
    expect((wrapper.get('[aria-label="成本价1"]').element as HTMLInputElement).value).toBe('')
    wrapper.unmount()
  })
})
