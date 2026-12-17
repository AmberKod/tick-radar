import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'

vi.mock('../src/modules/exchange_account/api', () => ({
  getBitgetPositions: vi.fn(),
  refreshBitgetPositions: vi.fn(),
}))
vi.mock('naive-ui', () => ({
  NButton: { props: ['disabled', 'attrType', 'loading'], template: '<button :disabled="disabled" :type="attrType || \'button\'"><slot /></button>' },
  NAlert: { template: '<div class="alert"><slot /></div>' },
}))

import ExchangePositionsPage from '../src/modules/exchange_account/views/ExchangePositionsPage.vue'
import * as api from '../src/modules/exchange_account/api'
import type { ExchangePositionsResponse } from '../src/modules/exchange_account/types'
import { workspaceModules } from '../src/app/router/modules'

const response: ExchangePositionsResponse = {
  venue: 'BITGET',
  product_type: 'USDT-FUTURES',
  account_mode: 'CLASSIC',
  source: 'bitget_usdt_futures_private',
  configured: true,
  account: {
    margin_coin: 'USDT',
    account_equity: '123.45',
    available: '120.5',
    unrealized_pl: '3.2',
    crossed_risk_rate: '0.12',
    usdt_equity: '123.45',
    max_transfer_out: '100',
    margin_ratio: null,
    position_value: null,
    mmr: null,
    effective_equity: null,
  },
  positions: [
    {
      symbol: 'BTCUSDT',
      hold_side: 'long',
      margin_coin: 'USDT',
      total: '0.002',
      available: '0.002',
      locked: '0',
      open_price_avg: '37355.5',
      mark_price: '37370.5',
      unrealized_pl: '0.03',
      leverage: '20',
      margin_size: '3.73555',
      position_balance: null,
      achieved_profits: '0',
      liquidation_price: '31725.023602417',
      margin_mode: 'crossed',
      pos_mode: 'hedge_mode',
      margin_ratio: '0.029550120396',
      profit_rate: null,
      mmr: null,
      break_even_price: null,
      position_status: null,
      c_time_raw: '1700807507275',
      open_time_utc: '2023-11-24T06:31:47.275000Z',
      u_time_raw: null,
    },
  ],
  received_at: '2026-12-17T15:30:00Z',
  attempted_at: '2026-12-17T15:30:00Z',
  cache_age_seconds: 2.5,
  quality_status: 'UNKNOWN',
  observation_only: true,
  disclosure: '永续合约含杠杆与强制平仓风险，仅供观察，不构成投资建议。',
  error: null,
  warnings: ['私有接口只读快照，非实时推送'],
  checked_at: '2026-12-17T15:30:00Z',
}

function page() {
  return mount(ExchangePositionsPage, {
    global: { stubs: { RouterLink: { props: ['to'], template: '<a><slot /></a>' } } },
  })
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.resetAllMocks()
  vi.mocked(api.getBitgetPositions).mockResolvedValue(response)
  vi.mocked(api.refreshBitgetPositions).mockResolvedValue(response)
})

describe('Bitget 合约持仓页', () => {
  it('导航已登记合约持仓入口', () => {
    const item = workspaceModules.find(module => module.path === '/exchange-positions')
    expect(item?.label).toBe('合约持仓')
    expect(item?.group).toBe('market')
  })

  it('加载只读快照并展示账户摘要、持仓与披露', async () => {
    const wrapper = page()
    await flushPromises()
    expect(api.getBitgetPositions).toHaveBeenCalledTimes(1)
    expect(wrapper.find('[data-testid="positions-disclosure"]').text()).toContain('永续合约含杠杆')
    expect(wrapper.find('[data-testid="account-equity"]').text()).toBe('123.45')
    expect(wrapper.find('[data-testid="account-available"]').text()).toBe('120.5')
    expect(wrapper.find('[data-testid="position-row"]').text()).toContain('BTCUSDT')
    expect(wrapper.find('[data-testid="position-row"]').text()).toContain('多')
    expect(wrapper.find('[data-testid="position-row"]').text()).toContain('20x')
    expect(wrapper.find('[data-testid="position-unrealized"]').text()).toBe('0.03')
    expect(wrapper.text()).toContain('只读展示，不含交易能力')
    wrapper.unmount()
  })

  it('强制刷新走 POST 接口', async () => {
    const wrapper = page()
    await flushPromises()
    await wrapper.find('[data-testid="positions-refresh"]').trigger('click')
    await flushPromises()
    expect(api.refreshBitgetPositions).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('未配置凭据时提示前往系统设置，不显示伪造持仓', async () => {
    vi.mocked(api.getBitgetPositions).mockResolvedValue({
      ...response,
      configured: false,
      account: null,
      positions: [],
      quality_status: 'UNAVAILABLE',
      error: { code: 'NOT_CONFIGURED', message: '尚未在系统设置页配置 Bitget 只读 API 凭据' },
    })
    const wrapper = page()
    await flushPromises()
    expect(wrapper.find('[data-testid="positions-provider-error"]').text()).toContain('NOT_CONFIGURED')
    expect(wrapper.find('[data-testid="positions-provider-error"]').text()).toContain('系统设置')
    expect(wrapper.find('[data-testid="positions-empty"]').text()).toContain('尚未配置')
    expect(wrapper.find('[data-testid="position-row"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('统一交易账户（UTA）展示风险率、持仓价值与保本价', async () => {
    vi.mocked(api.getBitgetPositions).mockResolvedValue({
      ...response,
      account_mode: 'UTA',
      account: {
        ...response.account!,
        crossed_risk_rate: null,
        margin_ratio: '0.0625',
        position_value: '1854.92711852',
        mmr: '34.08',
        max_transfer_out: null,
      },
      positions: [{
        ...response.positions[0]!,
        margin_size: null,
        position_balance: '5.435199',
        break_even_price: '107539.2',
        profit_rate: '-1.7221',
        mmr: '0.025',
        position_status: 'normal',
      }],
    })
    const wrapper = page()
    await flushPromises()
    expect(wrapper.text()).toContain('统一交易账户 (UTA)')
    expect(wrapper.text()).toContain('0.0625')
    expect(wrapper.text()).toContain('1854.92711852')
    expect(wrapper.text()).toContain('5.435199')
    expect(wrapper.text()).toContain('保本 107539.2')
    expect(wrapper.text()).toContain('盈亏率 -1.7221')
    wrapper.unmount()
  })

  it('缺失字段显示破折号而不是补零', async () => {
    vi.mocked(api.getBitgetPositions).mockResolvedValue({
      ...response,
      positions: [{
        ...response.positions[0]!,
        available: null,
        margin_size: null,
        liquidation_price: null,
        margin_mode: null,
        open_time_utc: null,
        c_time_raw: null,
      }],
    })
    const wrapper = page()
    await flushPromises()
    const row = wrapper.find('[data-testid="position-row"]')
    expect(row.text().split('—').length - 1).toBeGreaterThanOrEqual(5)
    wrapper.unmount()
  })
})
