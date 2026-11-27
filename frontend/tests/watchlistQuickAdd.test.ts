import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'

vi.mock('../src/modules/watchlist/api', () => ({
  getGroups: vi.fn(),
  getItems: vi.fn(),
  registerEquityFromQuote: vi.fn(),
  addItem: vi.fn(),
  updateNote: vi.fn(),
  deleteItem: vi.fn(),
  moveItem: vi.fn(),
  orderGroups: vi.fn(),
  orderItems: vi.fn(),
}))
vi.mock('naive-ui', () => ({
  NButton: { props: ['disabled', 'attrType', 'loading', 'size', 'type'], template: '<button :disabled="disabled" :type="attrType || \'button\'"><slot /></button>' },
  NInput: { props: ['value', 'disabled', 'placeholder'], emits: ['update:value'], template: '<input :value="value" :disabled="disabled" :placeholder="placeholder" @input="$emit(\'update:value\', $event.target.value)" />' },
  NSelect: { props: ['value', 'options', 'disabled', 'placeholder'], emits: ['update:value'], template: '<select :value="value ?? \'\'" :disabled="disabled" @change="$emit(\'update:value\', $event.target.value || null)"><option value="">{{ placeholder || "" }}</option><option v-for="o in options" :key="o.value" :value="o.value">{{ o.label }}</option></select>' },
  NAlert: { template: '<div role="alert"><slot /></div>' },
  NModal: { props: ['show'], template: '<div v-if="show"><slot /></div>' },
  NPopconfirm: { template: '<div><slot name="trigger" /></div>' },
}))

import * as api from '../src/modules/watchlist/api'
import { useAuthStore } from '../src/modules/auth/stores/auth'
import WatchlistQuickAdd from '../src/modules/watchlist/components/WatchlistQuickAdd.vue'
import MemberTable from '../src/modules/watchlist/components/MemberTable.vue'
import type { Item } from '../src/modules/watchlist/types'

const GROUP_ID = '03a4fb6a-1e16-48a7-9bce-e4262e846b11'
const SEC_ID = '8e32a1b4-3f62-4e85-9a21-6c8b9c2047a1'

function loginSession() {
  const auth = useAuthStore()
  auth.authenticated = true
  auth.username = 'admin'
  return auth
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.resetAllMocks()
})

describe('自选页按代码一键加入（WatchlistQuickAdd）', () => {
  it.each([
    { code: 'CN:600519', exchange: 'SSE', security_type: 'STOCK', name: '贵州茅台' },
    { code: 'CN:510300', exchange: 'SSE', security_type: 'ETF', name: '沪深300ETF' },
    { code: 'CN:159915', exchange: 'SZSE', security_type: 'ETF', name: '创业板ETF' },
    { code: 'CN:920001', exchange: 'BSE', security_type: 'STOCK', name: '北交所标的' },
    { code: 'HK:00700', exchange: 'HKEX', security_type: 'STOCK', name: '腾讯控股' },
  ])('自动识别 $code -> $exchange / $security_type 并一键登记加入当前分组', async ({ code, exchange, security_type, name }) => {
    loginSession()
    vi.mocked(api.registerEquityFromQuote).mockResolvedValue({
      id: SEC_ID,
      symbol: code,
      name,
      market: code.split(':')[0] as 'CN' | 'HK',
      exchange: exchange as api.EquityExchange,
      security_type: security_type as api.EquitySecurityType,
    })
    vi.mocked(api.addItem).mockResolvedValue({} as Item)

    const wrapper = mount(WatchlistQuickAdd, { props: { groupId: GROUP_ID } })
    await wrapper.find('input').setValue(code.toLowerCase())
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(api.registerEquityFromQuote).toHaveBeenCalledWith(
      { symbol: code, exchange, security_type },
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    )
    expect(api.addItem).toHaveBeenCalledWith(
      GROUP_ID,
      SEC_ID,
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    )
    expect(wrapper.emitted('added')?.[0]).toEqual([code])
    expect(wrapper.text()).toContain('已加入当前自选分组')
    wrapper.unmount()
  })

  it('美股不猜测交易所，必须手工选择后才允许提交', async () => {
    loginSession()
    vi.mocked(api.registerEquityFromQuote).mockResolvedValue({
      id: SEC_ID,
      symbol: 'US:AAPL',
      name: 'Apple',
      market: 'US',
      exchange: 'NASDAQ',
      security_type: 'STOCK',
    })
    vi.mocked(api.addItem).mockResolvedValue({} as Item)

    const wrapper = mount(WatchlistQuickAdd, { props: { groupId: GROUP_ID } })
    await wrapper.find('input').setValue('US:AAPL')
    const submitBtn = wrapper.find('button[type="submit"]')
    expect(submitBtn.attributes('disabled')).toBeDefined()

    await wrapper.find('select[aria-label="快速加入交易所"]').setValue('NASDAQ')
    expect(submitBtn.attributes('disabled')).toBeUndefined()
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(api.registerEquityFromQuote).toHaveBeenCalledWith(
      { symbol: 'US:AAPL', exchange: 'NASDAQ', security_type: 'STOCK' },
      expect.anything(),
    )
    wrapper.unmount()
  })

  it('拒绝币股 CX 代码并引导至币股观察页，不发起任何请求', async () => {
    loginSession()
    const wrapper = mount(WatchlistQuickAdd, { props: { groupId: GROUP_ID } })
    await wrapper.find('input').setValue('CX:BITGET:PERP:NVDAUSDT')
    expect(wrapper.text()).toContain('币股观察')
    expect(wrapper.find('button[type="submit"]').attributes('disabled')).toBeDefined()
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(api.registerEquityFromQuote).not.toHaveBeenCalled()
    expect(api.addItem).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('提交中途退出登录会取消在途并阻止迟到响应继续加入分组', async () => {
    const auth = loginSession()
    let finish!: (value: api.QuickRegisteredSecurity) => void
    vi.mocked(api.registerEquityFromQuote).mockImplementation(
      () => new Promise(resolve => { finish = resolve }),
    )
    const wrapper = mount(WatchlistQuickAdd, { props: { groupId: GROUP_ID } })
    await wrapper.find('input').setValue('CN:600519')
    await wrapper.find('form').trigger('submit')
    const signal = vi.mocked(api.registerEquityFromQuote).mock.calls[0]?.[1]?.signal
    expect(signal?.aborted).toBe(false)

    auth.logout()
    expect(signal?.aborted).toBe(true)
    finish({
      id: SEC_ID,
      symbol: 'CN:600519',
      name: '贵州茅台',
      market: 'CN',
      exchange: 'SSE',
      security_type: 'STOCK',
    })
    await flushPromises()
    expect(api.addItem).not.toHaveBeenCalled()
    expect(wrapper.emitted('added')).toBeUndefined()
    wrapper.unmount()
  })
})

describe('自选成员表格历史 K 线入口（MemberTable）', () => {
  it('每行渲染指向 /market/history?symbol=... 的历史 K 线直达入口', () => {
    const item = {
      id: 'item-1',
      group_id: GROUP_ID,
      position: 0,
      note: '观察标的',
      security: {
        id: SEC_ID,
        symbol: 'CN:600519',
        name: '贵州茅台',
        market: 'CN',
        exchange: 'SSE',
        security_type: 'STOCK',
        currency: 'CNY',
        status: 'ACTIVE',
      },
    } as unknown as Item

    const wrapper = mount(MemberTable, {
      props: { items: [item], groups: [{ id: GROUP_ID, name: 'A股', position: 0 }], busy: false, loading: false },
      global: {
        stubs: {
          RouterLink: {
            props: ['to'],
            template: '<a :data-to="JSON.stringify(to)"><slot /></a>',
          },
        },
      },
    })
    const link = wrapper.find('[data-testid="member-kline-CN:600519"]')
    expect(link.exists()).toBe(true)
    expect(link.text()).toBe('历史K线')
    expect(JSON.parse(link.attributes('data-to')!)).toEqual({
      path: '/market/history',
      query: { symbol: 'CN:600519' },
    })
    wrapper.unmount()
  })
})
