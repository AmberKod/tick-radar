import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import DashboardPage from '../src/modules/dashboard/views/DashboardPage.vue'
import IndicatorsPage from '../src/modules/indicators/views/IndicatorsPage.vue'
import AnalyticsPage from '../src/modules/analytics/views/AnalyticsPage.vue'
import SettingsPage from '../src/modules/settings/views/SettingsPage.vue'
import { workspaceModules } from '../src/app/router/modules'
import { useAuthStore } from '../src/modules/auth/stores/auth'
import { useSystemStore } from '../src/modules/system/stores/system'
import * as dashboardApi from '../src/modules/dashboard/api'
import * as consolidatedApi from '../src/modules/portfolio/api/consolidated'
import * as snapshotsApi from '../src/modules/portfolio/api/snapshots'
import * as notificationsApi from '../src/modules/notifications/api'

vi.mock('../src/modules/dashboard/api', async importOriginal => {
  const actual = await importOriginal<typeof import('../src/modules/dashboard/api')>()
  return {
    ...actual,
    getDashboardCalendar: vi.fn(),
    getDashboardValuation: vi.fn(),
    getDashboardGroups: vi.fn(),
    getDashboardGroupItems: vi.fn(),
    getDashboardQuotes: vi.fn(),
    getDashboardRules: vi.fn(),
    getDashboardEvents: vi.fn(),
    getDashboardSchedules: vi.fn(),
    getDashboardInbox: vi.fn(),
  }
})

vi.mock('../src/modules/portfolio/api/consolidated', () => ({
  getConsolidatedValuation: vi.fn(),
}))

vi.mock('../src/modules/portfolio/api/snapshots', () => ({
  getSnapshots: vi.fn(),
}))

vi.mock('../src/modules/notifications/api', () => ({
  getChannels: vi.fn(),
  testNotification: vi.fn(),
}))

vi.mock('../src/modules/indicators/api', () => ({
  listProfiles: vi.fn().mockResolvedValue({ items: [] }),
  getProfileDefault: vi.fn().mockResolvedValue({
    context: { timeframe: 'day', price_adjustment: 'qfq', market: 'CN' },
    status: 'UNSET',
    pinned: null,
  }),
}))

const routerStub = { RouterLink: { props: ['to'], template: '<a :data-to="typeof to === \'string\' ? to : JSON.stringify(to)"><slot /></a>' } }

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  useAuthStore().authenticated = true
  useAuthStore().username = 'admin'
})

describe('P0 工作台主视图与正式页面', () => {
  it('全部 12 个导航模块均为已启用正式页面，不再残留灰色占位页', () => {
    expect(workspaceModules[0]?.path).toBe('/dashboard')
    expect(workspaceModules.every(m => m.enabled)).toBe(true)
    expect(workspaceModules.some(m => m.path === '/indicators')).toBe(true)
    expect(workspaceModules.some(m => m.path === '/analytics')).toBe(true)
    expect(workspaceModules.some(m => m.path === '/settings')).toBe(true)
  })

  it('Dashboard 首页空库时展示开箱引导，并展示 4 个市场状态条与核心 KPI', async () => {
    vi.mocked(dashboardApi.getDashboardCalendar).mockResolvedValue({
      checked_at: '2026-11-27T14:00:00Z',
      statuses: [
        { exchange: 'SSE', state: 'MARKET_CLOSED', next_open: '2026-11-30T01:30:00Z' },
        { exchange: 'HKEX', state: 'MARKET_CLOSED', next_open: '2026-11-30T01:30:00Z' },
        { exchange: 'NASDAQ', state: 'REGULAR_SESSION', next_open: null },
      ],
    })
    vi.mocked(dashboardApi.getDashboardValuation).mockResolvedValue({
      base_currency: 'CNY',
      complete: true,
      net_asset_value: '0',
      cash_balance: '0',
      market_value: '0',
      known_cash_balance: '0',
      known_market_value: '0',
      known_net_asset_value: '0',
      valued_accounts: 0,
      total_accounts: 0,
      checked_at: '2026-11-27T14:00:00Z',
      warnings: [],
      fx: { status: 'UNAVAILABLE', batch: null, age_days: null, warnings: [] },
      accounts: [],
    } as never)
    vi.mocked(dashboardApi.getDashboardGroups).mockResolvedValue({ groups: [] })
    vi.mocked(dashboardApi.getDashboardRules).mockResolvedValue({ items: [] } as never)
    vi.mocked(dashboardApi.getDashboardEvents).mockResolvedValue({ items: [], total: 0, page: 1, page_size: 6 } as never)
    vi.mocked(dashboardApi.getDashboardSchedules).mockResolvedValue({ items: [] } as never)
    vi.mocked(dashboardApi.getDashboardInbox).mockResolvedValue({ items: [], total: 0, unread_count: 0, page: 1, page_size: 5 } as never)

    const wrapper = mount(DashboardPage, { global: { stubs: routerStub } })
    await flushPromises()
    expect(wrapper.text()).toContain('工作台总览')
    expect(wrapper.text()).toContain('美股 · NASDAQ')
    expect(wrapper.text()).toContain('交易中')
    expect(wrapper.text()).toContain('7×24 观察')
    expect(wrapper.find('[data-testid="empty-workspace-guide"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('指标中心支持套用短线观察组合参数', async () => {
    const wrapper = mount(IndicatorsPage, { global: { stubs: routerStub } })
    await flushPromises()
    expect(wrapper.text()).toContain('指标中心')
    expect(wrapper.text()).toContain('MACD(12, 26, 9)')
    const presetBtn = wrapper.findAll('button').find(b => b.text().includes('套用短线观察组合'))!
    await presetBtn.trigger('click')
    expect(wrapper.text()).toContain('MACD(6, 13, 5)')
    expect(wrapper.text()).toContain('KDJ(13, 5, 5)')
    wrapper.unmount()
  })

  it('分析研究页展示币种分布、单票集中度提醒与观察快照趋势图', async () => {
    vi.mocked(consolidatedApi.getConsolidatedValuation).mockResolvedValue({
      base_currency: 'CNY',
      complete: true,
      net_asset_value: '100000',
      cash_balance: '20000',
      market_value: '80000',
      known_cash_balance: '20000',
      known_market_value: '80000',
      known_net_asset_value: '100000',
      valued_accounts: 1,
      total_accounts: 1,
      checked_at: '2026-11-27T14:00:00Z',
      warnings: [],
      fx: { status: 'REFERENCE', batch: null, age_days: 0, warnings: [] },
      accounts: [
        {
          account_id: 'acc-1',
          name: 'A股主账户',
          currency: 'CNY',
          is_active: true,
          complete: true,
          fx_status: 'IDENTITY',
          fx_rate_to_base: '1',
          cash_balance: '20000',
          market_value: '80000',
          known_market_value: '80000',
          net_asset_value: '100000',
          base_cash_balance: '20000',
          base_market_value: '80000',
          base_known_market_value: '80000',
          base_net_asset_value: '100000',
          valued_positions: 1,
          total_positions: 1,
          warnings: [],
          positions: [
            { security_id: 's1', symbol: 'CN:600519', name: '贵州茅台', currency: 'CNY', quantity: '50', price: '1600', market_value: '80000', quote: null },
          ],
        },
      ],
    } as never)
    vi.mocked(snapshotsApi.getSnapshots).mockResolvedValue({
      page: 1,
      page_size: 20,
      total: 2,
      items: [
        { id: 'sn2', base_currency: 'CNY', generated_at: '2026-11-27T10:00:00Z', complete: true, net_asset_value: '100000', known_net_asset_value: '100000', comparison_status: 'COMPARABLE', interval_pnl: '2000', note: '' },
        { id: 'sn1', base_currency: 'CNY', generated_at: '2026-11-26T10:00:00Z', complete: true, net_asset_value: '98000', known_net_asset_value: '98000', comparison_status: 'BASELINE', interval_pnl: null, note: '' },
      ],
    } as never)

    const wrapper = mount(AnalyticsPage, { global: { stubs: routerStub } })
    await flushPromises()
    expect(wrapper.text()).toContain('单票集中度提醒')
    expect(wrapper.text()).toContain('CN:600519')
    expect(wrapper.text()).toContain('80%')
    expect(wrapper.find('svg.trend-svg').exists()).toBe(true)
    wrapper.unmount()
  })

  it('系统设置页展示渠道状态并可一键发送测试通知', async () => {
    vi.mocked(notificationsApi.getChannels).mockResolvedValue({
      items: [
        { channel: 'IN_APP', configured: true },
        { channel: 'FEISHU', configured: false },
        { channel: 'BARK', configured: true },
      ],
    } as never)
    vi.mocked(notificationsApi.testNotification).mockResolvedValue({ id: 'ob-1' } as never)
    const system = useSystemStore()
    vi.spyOn(system, 'refresh').mockResolvedValue(undefined)

    const wrapper = mount(SettingsPage, { global: { stubs: routerStub } })
    await flushPromises()
    expect(wrapper.text()).toContain('系统设置')
    expect(wrapper.text()).toContain('已启用 1 个外部通知渠道')
    await wrapper.find('[data-testid="settings-test-notify"]').trigger('click')
    await flushPromises()
    expect(notificationsApi.testNotification).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('已写入测试通知队列')
    wrapper.unmount()
  })
})
