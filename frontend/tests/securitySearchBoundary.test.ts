import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { apiGet } from '../src/shared/api/client'
import * as securitiesApi from '../src/modules/securities/api'
import SecuritySearch from '../src/modules/securities/components/SecuritySearch.vue'
import { useAuthStore } from '../src/modules/auth'
import type { SecurityDTO, SecurityPage } from '../src/modules/securities/types'

vi.mock('../src/shared/api/client', async original => ({
  ...await original<typeof import('../src/shared/api/client')>(), apiGet: vi.fn(),
}))
vi.mock('../src/modules/auth/api', () => ({ verifySession: vi.fn() }))
vi.mock('naive-ui', () => ({
  NButton: { props: ['disabled', 'attrType'], template: '<button :disabled="disabled" :type="attrType || \'button\'"><slot /></button>' },
  NInput: { props: ['value'], emits: ['update:value'], template: '<input :value="value" @input="$emit(\'update:value\', $event.target.value)" />' },
  NAlert: { template: '<div><slot /></div>' }, NPagination: { template: '<div />' },
}))
// 合成身份数据，仅测产品边界，不是行情。
const equity = {
  id: '00000000-0000-4000-8000-000000000001', symbol: 'US:QA', market: 'US', exchange: 'NASDAQ',
  security_type: 'STOCK', name: '合成股票', currency: 'USD', asset_class: 'EQUITY', status: 'ACTIVE', source: 'MANUAL',
  created_at: '2026-11-26T00:00:00Z', updated_at: '2026-11-26T00:00:00Z',
} as unknown as SecurityDTO
const cx = { ...equity, id: '00000000-0000-4000-8000-000000000002', symbol: 'CX:BINANCE:PERP:QAUSDT', market: 'CX', asset_class: 'EXCHANGE_DERIVATIVE' } as unknown as SecurityDTO
const result = (items: SecurityDTO[]): SecurityPage => ({ items, page: 1, page_size: 20, total: items.length })
beforeEach(() => { setActivePinia(createPinia()); useAuthStore().authenticated = true; vi.mocked(apiGet).mockReset() })
afterEach(() => vi.restoreAllMocks())

describe('股票主数据选择器隔离', () => {
  it('请求固定EQUITY并保留第四参数signal，不改原API参数位置', async () => {
    vi.mocked(apiGet).mockResolvedValue(result([]))
    const signal = new AbortController().signal
    await securitiesApi.searchSecurities('QA', 'US', 2, { signal }, 'EQUITY')
    const [url, options] = vi.mocked(apiGet).mock.calls[0]!
    expect(String(url)).toContain('asset_class=EQUITY')
    expect(String(url)).toContain('market=US')
    expect(options?.signal).toBe(signal)
  })
  it('股票选项可添加，同USD的CX或缺失类别禁选，不发emit', async () => {
    vi.mocked(apiGet).mockResolvedValue(result([equity, cx, { ...equity, id: 'missing', asset_class: undefined } as unknown as SecurityDTO]))
    const wrapper = mount(SecuritySearch)
    await wrapper.find('form').trigger('submit'); await flushPromises()
    expect(String(vi.mocked(apiGet).mock.calls[0]?.[0])).toContain('asset_class=EQUITY')
    const rows = wrapper.findAll('.search-result')
    expect(rows[0]!.find('button').attributes('disabled')).toBeUndefined()
    expect(rows[1]!.find('button').attributes('disabled')).toBeDefined()
    expect(rows[2]!.find('button').attributes('disabled')).toBeDefined()
    await rows[1]!.find('button').trigger('click')
    expect(wrapper.emitted('select')).toBeUndefined()
    await rows[0]!.find('button').trigger('click')
    expect(wrapper.emitted('select')).toEqual([[equity]])
    wrapper.unmount()
  })
  it('disabled与停用股票仍不能选择', async () => {
    vi.mocked(apiGet).mockResolvedValue(result([{ ...equity, status: 'INACTIVE' }]))
    const wrapper = mount(SecuritySearch)
    await wrapper.find('form').trigger('submit'); await flushPromises()
    expect(wrapper.find('.search-result button').attributes('disabled')).toBeDefined()
    await wrapper.setProps({ disabled: true }); await wrapper.find('form').trigger('submit')
    expect(apiGet).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })
  it('退出取消请求并清空输入，迟到结果不能回填', async () => {
    let finish!: (v: SecurityPage) => void
    vi.mocked(apiGet).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const wrapper = mount(SecuritySearch)
    await wrapper.find('input').setValue('私有搜索'); await wrapper.find('form').trigger('submit'); await flushPromises()
    const options = vi.mocked(apiGet).mock.calls[0]?.[1]
    useAuthStore().logout(); await flushPromises(); finish(result([equity])); await flushPromises()
    expect(options?.signal?.aborted).toBe(true)
    expect(wrapper.findAll('.search-result').length).toBe(0)
    expect(wrapper.find<HTMLInputElement>('input').element.value).toBe('')
    wrapper.unmount()
  })
})
