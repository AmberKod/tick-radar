import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { useAuthStore } from '../src/modules/auth'
import * as registry from '../src/modules/exchange_quotes/registry'
import ExchangeRegistryPanel from '../src/modules/exchange_quotes/components/ExchangeRegistryPanel.vue'
import type { ExchangeSecurity, ExchangeSecurityPage } from '../src/modules/exchange_quotes/registry'

vi.mock('../src/modules/auth/api', () => ({ verifySession: vi.fn() }))
vi.mock('../src/modules/exchange_quotes/registry', async original => ({
  ...await original<typeof import('../src/modules/exchange_quotes/registry')>(),
  getExchangeSecurities: vi.fn(), registerExchangeSecurity: vi.fn(), setExchangeSecurityStatus: vi.fn(),
}))
const row: ExchangeSecurity = {
  id: '00000000-0000-4000-8000-000000000001', symbol: 'CX:BINANCE:PERP:QAUSDT',
  market: 'CX', exchange: 'BINANCE', security_type: 'STOCK_PERP', asset_class: 'EXCHANGE_DERIVATIVE',
  name: '合成测试身份，非真实行情', currency: 'USD', settle_asset: 'USDT', venue_symbol: 'QAUSDT',
  underlying_symbol: 'US:QA', source: 'EXCHANGE_MANUAL', status: 'ACTIVE',
}
const pageResult = (items = [row], total = items.length, page = 1): ExchangeSecurityPage => ({ items, total, page, page_size: 20 })
function panel(authenticated = true) {
  useAuthStore().authenticated = authenticated
  return mount(ExchangeRegistryPanel)
}
async function draft(wrapper: ReturnType<typeof panel>) {
  await wrapper.find('[aria-label="登记平台符号"]').setValue(' qaUSdt ')
  await wrapper.find('[aria-label="登记显示名称"]').setValue('合成测试身份，非真实行情')
  await wrapper.find('[aria-label="登记对应正股"]').setValue('us:qa')
}
beforeEach(() => {
  setActivePinia(createPinia()); vi.resetAllMocks()
  vi.mocked(registry.getExchangeSecurities).mockResolvedValue(pageResult())
  vi.mocked(registry.registerExchangeSecurity).mockResolvedValue(row)
  vi.mocked(registry.setExchangeSecurityStatus).mockResolvedValue({ ...row, status: 'INACTIVE' })
})

describe('CX 显式登记身份', () => {
  it('场所产品自动构成身份，标准化数值但不接受调用方资产类别', () => {
    expect(registry.registrationBody({ venue: 'BINANCE', product: 'PERP', venueSymbol: ' qaUSdt ', name: ' QA ', underlyingSymbol: ' us:qa ' }))
      .toEqual({ symbol: row.symbol, exchange: 'BINANCE', security_type: 'STOCK_PERP', name: 'QA', underlying_symbol: 'US:QA' })
    expect(registry.registrationBody({ venue: 'BITGET', product: 'SPOT', venueSymbol: 'QAUSDT', name: 'QA', underlyingSymbol: '' }).security_type).toBe('TOKEN_SPOT')
  })
  it('对齐总40字符上限，不接受任意代码或未经声明的正股格式', () => {
    const base = { venue: 'BINANCE' as const, product: 'PERP' as const, venueSymbol: 'A'.repeat(24), name: 'QA', underlyingSymbol: '' }
    expect(registry.registrationBody(base).symbol.length).toBe(40)
    expect(() => registry.registrationBody({ ...base, venueSymbol: 'A'.repeat(25) })).toThrow('40')
    expect(() => registry.registrationBody({ ...base, venueSymbol: 'QA-USDT' })).toThrow('原始符号')
    expect(() => registry.registrationBody({ ...base, underlyingSymbol: 'CX:BINANCE:PERP:QAUSDT' })).toThrow('对应正股')
    expect(() => registry.registrationBody({ ...base, name: ' ' })).toThrow('名称')
  })
  it('拒绝串记录、错产品、EQUITY身份与源', () => {
    expect(registry.isExchangeSecurity(row)).toBe(true)
    expect(registry.isExchangeSecurity({ ...row, exchange: 'BITGET' })).toBe(false)
    expect(registry.isExchangeSecurity({ ...row, security_type: 'TOKEN_SPOT' })).toBe(false)
  })
})

describe('CX 私有清单与写入', () => {
  it('匿名不加载私有清单且没有可提交表单', async () => {
    const wrapper = panel(false); await flushPromises()
    expect(registry.getExchangeSecurities).not.toHaveBeenCalled()
    expect(wrapper.find('[data-testid="cx-registry-locked"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="cx-register-form"]').exists()).toBe(false)
    wrapper.unmount()
  })
  it('登录自动读取CX第一页，两类产品区别显示，不触发报价或K线请求', async () => {
    const wrapper = panel(); await flushPromises()
    expect(registry.getExchangeSecurities).toHaveBeenCalledWith('', 1, expect.objectContaining({ signal: expect.any(AbortSignal) }))
    expect(wrapper.text()).toContain('EXCHANGE_MANUAL')
    expect(wrapper.text()).toContain('不自动请求整页报价')
    expect(wrapper.emitted('observe')).toBeUndefined()
    wrapper.unmount()
  })
  it('登记成功刷新私有清单，清空草稿，不自动查报价或加入自选', async () => {
    const wrapper = panel(); await flushPromises(); await draft(wrapper)
    await wrapper.find('[data-testid="cx-register-form"]').trigger('submit'); await flushPromises()
    expect(registry.registerExchangeSecurity).toHaveBeenCalledWith({
      symbol: row.symbol, exchange: 'BINANCE', security_type: 'STOCK_PERP',
      name: row.name, underlying_symbol: 'US:QA',
    }, expect.objectContaining({ signal: expect.any(AbortSignal) }))
    expect(wrapper.find('[data-testid="cx-registry-message"]').text()).toContain('未加入股票自选')
    expect(wrapper.find<HTMLInputElement>('[aria-label="登记平台符号"]').element.value).toBe('')
    expect(wrapper.emitted('observe')).toBeUndefined()
    expect(registry.getExchangeSecurities).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })
  it('重复409保留草稿，显示需要刷新核对，不覆盖记录', async () => {
    vi.mocked(registry.registerExchangeSecurity).mockRejectedValueOnce(new Error('CONFLICT：标准代码已登记'))
    const wrapper = panel(); await flushPromises(); await draft(wrapper)
    await wrapper.find('[data-testid="cx-register-form"]').trigger('submit'); await flushPromises()
    expect(wrapper.find('[data-testid="cx-registry-error"]').text()).toContain('不会覆盖旧记录')
    expect(wrapper.find<HTMLInputElement>('[aria-label="登记平台符号"]').element.value).toContain('qaUSdt')
    expect(registry.getExchangeSecurities).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })
  it('停用需要二次确认，只更新状态；停用条目禁看', async () => {
    const wrapper = panel(); await flushPromises()
    const stop = wrapper.findAll('button').find(b => b.text() === '停用标的')!
    await stop.trigger('click')
    expect(registry.setExchangeSecurityStatus).not.toHaveBeenCalled()
    vi.mocked(registry.getExchangeSecurities).mockResolvedValueOnce(pageResult([{ ...row, status: 'INACTIVE' }]))
    await wrapper.findAll('button').find(b => b.text() === '确认停用')!.trigger('click'); await flushPromises()
    expect(registry.setExchangeSecurityStatus).toHaveBeenCalledWith(row.id, 'INACTIVE', expect.anything())
    expect(wrapper.findAll('button').find(b => b.text() === '查看 K 线')!.attributes('disabled')).toBeDefined()
    expect(wrapper.emitted('observe')).toBeUndefined()
    wrapper.unmount()
  })
  it('分页显式读取下一页，不把第一页当全量；清单动作只发选中标的', async () => {
    vi.mocked(registry.getExchangeSecurities).mockResolvedValueOnce(pageResult([row], 21))
    const wrapper = panel(); await flushPromises()
    await wrapper.findAll('button').find(b => b.text() === '查看 K 线')!.trigger('click')
    expect(wrapper.emitted('observe')).toEqual([[row.symbol, true]])
    vi.mocked(registry.getExchangeSecurities).mockResolvedValueOnce(pageResult([row], 21, 2))
    await wrapper.findAll('button').find(b => b.text() === '下一页')!.trigger('click'); await flushPromises()
    expect(vi.mocked(registry.getExchangeSecurities).mock.calls.at(-1)?.[1]).toBe(2)
    wrapper.unmount()
  })
  it('错误响应身份拒显且不会允许操作', async () => {
    vi.mocked(registry.getExchangeSecurities).mockResolvedValueOnce(pageResult([{ ...row, venue_symbol: 'WRONG' }]))
    const wrapper = panel(); await flushPromises()
    expect(wrapper.find('[data-testid="cx-registry-error"]').text()).toContain('异常')
    expect(wrapper.findAll('[data-symbol]').length).toBe(0)
    wrapper.unmount()
  })
  it('退出清理草稿/清单，并阻止相同Token重新登录后旧响应回填', async () => {
    let finish!: (v: ExchangeSecurityPage) => void
    vi.mocked(registry.getExchangeSecurities).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const wrapper = panel(); await flushPromises()
    useAuthStore().logout(); await flushPromises()
    useAuthStore().authenticated = true; await flushPromises()
    finish(pageResult([{ ...row, name: '旧会话私有记录' }])); await flushPromises()
    expect(wrapper.text()).not.toContain('旧会话私有记录')
    expect(wrapper.text()).toContain(row.name)
    wrapper.unmount()
  })
  it('写入迟到后不在退出页面显示成功，不自动重提', async () => {
    let finish!: (v: ExchangeSecurity) => void
    vi.mocked(registry.registerExchangeSecurity).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const wrapper = panel(); await flushPromises(); await draft(wrapper)
    await wrapper.find('[data-testid="cx-register-form"]').trigger('submit'); await flushPromises()
    useAuthStore().logout(); await flushPromises(); finish(row); await flushPromises()
    expect(wrapper.find('[data-testid="cx-registry-message"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="cx-register-form"]').exists()).toBe(false)
    expect(registry.registerExchangeSecurity).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })
})
