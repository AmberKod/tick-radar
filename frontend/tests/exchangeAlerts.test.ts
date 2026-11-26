import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { useAuthStore } from '../src/modules/auth'
import * as registry from '../src/modules/exchange_quotes/registry'
import ExchangeSecuritySearch from '../src/modules/alerts/components/ExchangeSecuritySearch.vue'
import RuleEditor from '../src/modules/alerts/components/RuleEditor.vue'
import type { ExchangeSecurity, ExchangeSecurityPage } from '../src/modules/exchange_quotes/registry'

vi.mock('../src/modules/auth/api', () => ({ verifySession: vi.fn() }))
vi.mock('../src/modules/exchange_quotes/registry', async original => ({
  ...await original<typeof import('../src/modules/exchange_quotes/registry')>(),
  getExchangeSecurities: vi.fn(),
}))

const perp: ExchangeSecurity = {
  id: '00000000-0000-4000-8000-000000000011',
  symbol: 'CX:BITGET:PERP:NVDAUSDT',
  market: 'CX',
  exchange: 'BITGET',
  security_type: 'STOCK_PERP',
  asset_class: 'EXCHANGE_DERIVATIVE',
  name: 'NVDA 股票永续（合成测试）',
  currency: 'USD',
  settle_asset: 'USDT',
  venue_symbol: 'NVDAUSDT',
  underlying_symbol: 'US:NVDA',
  source: 'EXCHANGE_MANUAL',
  status: 'ACTIVE',
}
const spot: ExchangeSecurity = {
  ...perp,
  id: '00000000-0000-4000-8000-000000000012',
  symbol: 'CX:BITGET:SPOT:NVDABUSDT',
  security_type: 'TOKEN_SPOT',
  asset_class: 'TOKENIZED_EQUITY',
  venue_symbol: 'NVDABUSDT',
  name: 'NVDA 代币化现货（合成测试）',
}
const inactive: ExchangeSecurity = { ...perp, id: '00000000-0000-4000-8000-000000000013', status: 'INACTIVE' }
const page = (items: ExchangeSecurity[]): ExchangeSecurityPage => ({ items, total: items.length, page: 1, page_size: 20 })

beforeEach(() => {
  setActivePinia(createPinia())
  vi.resetAllMocks()
  useAuthStore().authenticated = true
  vi.mocked(registry.getExchangeSecurities).mockResolvedValue(page([perp, spot, inactive]))
})

describe('币股预警选择器与规则编辑器适配', () => {
  it('仅允许选择已启用的股票永续，代币化现货与停用项禁选，退出取消迟到响应', async () => {
    const wrapper = mount(ExchangeSecuritySearch)
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(registry.getExchangeSecurities).toHaveBeenCalledWith('', 1, expect.objectContaining({ signal: expect.any(AbortSignal) }))
    const rows = wrapper.findAll('.search-result')
    expect(rows).toHaveLength(3)
    expect(rows[0]!.find('button').attributes('disabled')).toBeUndefined()
    expect(rows[1]!.find('button').attributes('disabled')).toBeDefined()
    expect(rows[2]!.find('button').attributes('disabled')).toBeDefined()
    await rows[1]!.find('button').trigger('click')
    expect(wrapper.emitted('select')).toBeUndefined()
    await rows[0]!.find('button').trigger('click')
    expect(wrapper.emitted('select')).toEqual([[perp]])

    let finish!: (value: ExchangeSecurityPage) => void
    vi.mocked(registry.getExchangeSecurities).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    await wrapper.find('input').setValue('NVDA')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    useAuthStore().logout()
    await flushPromises()
    finish(page([perp]))
    await flushPromises()
    expect(wrapper.findAll('.search-result')).toHaveLength(0)
    wrapper.unmount()
  })

  it('规则编辑器默认股票域；切换到币股永续后仅开放价格穿越规则并展示 7×24 观察披露', async () => {
    const submit = vi.fn().mockResolvedValue(true)
    const wrapper = mount(RuleEditor, {
      props: { rule: null, accounts: [], busy: false, submit },
      global: { stubs: { SecuritySearch: { template: '<div data-testid="equity-search" />' } } },
    })
    expect(wrapper.find('[data-testid="equity-search"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="cx-alert-search"]').exists()).toBe(false)

    await wrapper.get('[aria-label="规则类型"]').setValue('DAY_CHANGE_ABOVE')
    await wrapper.findAll('button').find(b => b.text().includes('币股永续'))!.trigger('click')
    await wrapper.get('[data-testid="cx-alert-search"] form').trigger('submit')
    await flushPromises()
    await wrapper.findAll('[data-testid="cx-alert-search"] .search-result button')[0]!.trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="cx-rule-notice"]').text()).toContain('7×24')
    const options = wrapper.findAll('[aria-label="规则类型"] option').map(o => o.attributes('value'))
    expect(options).toEqual(['PRICE_CROSS_UP', 'PRICE_CROSS_DOWN'])
    expect((wrapper.get('[aria-label="规则类型"]').element as HTMLSelectElement).value).toBe('PRICE_CROSS_UP')

    await wrapper.get('[aria-label="规则名称"]').setValue('NVDA永续突破观察')
    await wrapper.get('[aria-label="触发阈值"]').setValue('150')
    await wrapper.get('[aria-label="重置阈值"]').setValue('145')
    await wrapper.get('form.alert-form').trigger('submit')
    await flushPromises()
    expect(submit).toHaveBeenCalledWith(expect.objectContaining({
      security_id: perp.id,
      rule_type: 'PRICE_CROSS_UP',
      account_id: null,
      threshold: '150',
      reset_threshold: '145',
      mode: 'OBSERVATION',
    }))
    wrapper.unmount()
  })
})
