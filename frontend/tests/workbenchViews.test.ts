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
import * as analyticsApi from '../src/modules/analytics/api'
import * as notificationsApi from '../src/modules/notifications/api'
import * as settingsApi from '../src/modules/settings/api'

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

vi.mock('../src/modules/analytics/api', () => ({
  getAnalyticsOverview: vi.fn(),
  getPortfolioRisk: vi.fn(),
}))

vi.mock('../src/modules/notifications/api', () => ({
  getChannels: vi.fn(),
  testNotification: vi.fn(),
}))

vi.mock('../src/modules/settings/api', () => ({
  getEmailSettings: vi.fn(),
  saveEmailSettings: vi.fn(),
  disableEmailSettings: vi.fn(),
  getChannelSettings: vi.fn(),
  saveChannelSettings: vi.fn(),
  disableChannelSettings: vi.fn(),
  getBitgetAccountSettings: vi.fn(),
  saveBitgetAccountSettings: vi.fn(),
  disableBitgetAccountSettings: vi.fn(),
  getBinanceAccountSettings: vi.fn(),
  saveBinanceAccountSettings: vi.fn(),
  disableBinanceAccountSettings: vi.fn(),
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

  it('分析研究页消费后端 analytics 接口，展示回报拆解、HHI 集中度、最大回撤与趋势图', async () => {
    vi.mocked(analyticsApi.getAnalyticsOverview).mockResolvedValue({
      base_currency: 'CNY',
      checked_at: '2026-11-27T14:00:00Z',
      observation_only: true,
      complete: true,
      net_asset_value: '100000.00000000',
      known_net_asset_value: '100000.00000000',
      cash_balance: '20000.00000000',
      known_cash_balance: '20000.00000000',
      market_value: '80000.00000000',
      known_market_value: '80000.00000000',
      position_ratio_pct: '80.00',
      cash_ratio_pct: '20.00',
      total_accounts: 1,
      valued_accounts: 1,
      total_positions: 1,
      hhi_index: '6400.00',
      top_holding_pct: '80.00',
      returns: {
        complete: true,
        unrealized_pnl: '5000.00000000',
        realized_pnl: '1200.00000000',
        dividend_income: '300.00000000',
        standalone_fees: '50.00000000',
        total_observation_return: '6450.00000000',
        known_unrealized_pnl: '5000.00000000',
        known_realized_pnl: '1200.00000000',
        known_dividend_income: '300.00000000',
        known_standalone_fees: '50.00000000',
        warnings: [],
      },
      by_currency: [{ key: 'CNY', label: '人民币 (CNY)', amount: '100000.00000000', weight_pct: '100.00' }],
      by_market: [
        { key: 'CN', label: 'A股 (CN)', amount: '80000.00000000', weight_pct: '80.00' },
        { key: 'CASH', label: '现金余额', amount: '20000.00000000', weight_pct: '20.00' },
      ],
      by_account: [{ key: 'acc-1', label: 'A股主账户 (CNY)', amount: '100000.00000000', weight_pct: '100.00' }],
      top_positions: [
        {
          symbol: 'CN:600519',
          name: '贵州茅台',
          market: 'CN',
          currency: 'CNY',
          native_market_value: '80000.00000000',
          base_market_value: '80000.00000000',
          weight_pct: '80.00',
          native_unrealized_pnl: '5000.00000000',
          base_unrealized_pnl: '5000.00000000',
          concentration_warning: true,
        },
      ],
      nav_trend: [
        { snapshot_id: 'sn1', generated_at: '2026-11-25T10:00:00Z', complete: true, net_asset_value: '100000.00000000', known_net_asset_value: '100000.00000000', interval_pnl: null, external_net_flow: null, previous_snapshot_id: null, external_flow_count: 0, comparison_status: 'FIRST_SNAPSHOT' },
        { snapshot_id: 'sn2', generated_at: '2026-11-26T10:00:00Z', complete: true, net_asset_value: '120000.00000000', known_net_asset_value: '120000.00000000', interval_pnl: '20000.00000000', external_net_flow: '0.00000000', previous_snapshot_id: 'sn1', external_flow_count: 0, comparison_status: 'COMPARABLE' },
        { snapshot_id: 'sn3', generated_at: '2026-11-27T10:00:00Z', complete: true, net_asset_value: '90000.00000000', known_net_asset_value: '90000.00000000', interval_pnl: '-30000.00000000', external_net_flow: '0.00000000', previous_snapshot_id: 'sn2', external_flow_count: 0, comparison_status: 'COMPARABLE' },
      ],
      drawdown: {
        snapshot_count: 2,
        complete_snapshot_count: 2,
        max_drawdown_pct: '25.00',
        peak_nav: '120000.00000000',
        trough_nav: '90000.00000000',
        peak_at: '2026-11-26T10:00:00Z',
        trough_at: '2026-11-27T10:00:00Z',
        min_nav: '90000.00000000',
        max_nav: '120000.00000000',
        cumulative_interval_pnl: '-10000.00000000',
        comparable_intervals: 2,
        current_drawdown_pct: '25.00',
        recovery_status: 'UNDERWATER',
        recovery_days: null,
        included_snapshots: 3,
        excluded_intervals: 0,
        recovery_at: null,
        points: [
          { snapshot_id: 'sn1', generated_at: '2026-11-25T10:00:00Z', segment_id: 'sn1', net_asset_value: '100000.00000000', normalized_nav: '1.00000000', high_water_mark: '1.00000000', drawdown_pct: '0.00' },
          { snapshot_id: 'sn2', generated_at: '2026-11-26T10:00:00Z', segment_id: 'sn1', net_asset_value: '120000.00000000', normalized_nav: '1.20000000', high_water_mark: '1.20000000', drawdown_pct: '0.00' },
          { snapshot_id: 'sn3', generated_at: '2026-11-27T10:00:00Z', segment_id: 'sn1', net_asset_value: '90000.00000000', normalized_nav: '0.90000000', high_water_mark: '1.20000000', drawdown_pct: '25.00000000' },
        ],
      },
      warnings: [],
    })

    vi.mocked(analyticsApi.getPortfolioRisk).mockResolvedValue({
      base_currency: 'CNY',
      checked_at: '2026-11-27T14:00:00Z',
      observation_only: true,
      complete: true,
      flags: [
        {
          key: 'position_concentration',
          label: '个股集中度',
          status: 'alert',
          detail: '第一大持仓占比 80.00%，达到 35% 集中度阈值',
          metrics: { top_holding_pct: '80.00' },
        },
        {
          key: 'sector_concentration',
          label: '行业集中度',
          status: 'unavailable',
          detail: '系统未接入行业分类数据源，不做行业集中度推断',
          metrics: {},
        },
      ],
      by_market: [],
      by_currency: [],
      coverage: { total_positions: 2, priced_positions: 1, missing_price: 1, stale_price: 0 },
      warnings: [],
    } as never)

    const wrapper = mount(AnalyticsPage, { global: { stubs: routerStub } })
    await flushPromises()
    expect(wrapper.find('[data-testid="concentration-alert"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="risk-flags"]').exists()).toBe(true)
    // 缺证据必须显示「数据不足」，不能渲染成正常或 0。
    expect(wrapper.find('[data-testid="risk-flag-sector_concentration"]').text()).toContain('数据不足')
    expect(wrapper.find('[data-testid="risk-flag-position_concentration"]').text()).toContain('已触发')
    expect(wrapper.text()).toContain('已触发 1')
    expect(wrapper.text()).toContain('缺价 1 只')
    expect(wrapper.text()).toContain('CN:600519')
    expect(wrapper.text()).toContain('6400.00')
    expect(wrapper.text()).toContain('-25.00%')
    expect(wrapper.find('[data-testid="drawdown-analysis"]').exists()).toBe(true)
    expect(wrapper.find('svg.drawdown-svg').exists()).toBe(true)
    expect(wrapper.text()).toContain('仍在水下')
    expect(wrapper.text()).toContain('+¥6,450')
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
    vi.mocked(settingsApi.getEmailSettings).mockResolvedValue({
      configured: false, host: '', port: 587, security: 'starttls', username: '',
      password_configured: false, from_address: '', to_addresses: '',
    })
    vi.mocked(settingsApi.getChannelSettings).mockResolvedValue({
      items: [
        { channel: 'FEISHU', configured: false, webhook_url_configured: false, secret_configured: false, server_url: '', device_key_configured: false, chat_id: '', bot_token_configured: false, proxy_configured: false },
        { channel: 'BARK', configured: true, webhook_url_configured: false, secret_configured: false, server_url: 'https://api.day.app', device_key_configured: true, chat_id: '', bot_token_configured: false, proxy_configured: false },
        { channel: 'TELEGRAM', configured: false, webhook_url_configured: false, secret_configured: false, server_url: '', device_key_configured: false, chat_id: '', bot_token_configured: false, proxy_configured: false },
      ],
    })
    vi.mocked(settingsApi.getBitgetAccountSettings).mockResolvedValue({
      venue: 'BITGET', configured: false, api_key_configured: false,
      api_secret_configured: false, passphrase_configured: false, read_only_note: '只读',
    })
    vi.mocked(settingsApi.getBinanceAccountSettings).mockResolvedValue({
      venue: 'BINANCE', configured: true, api_key_configured: true,
      api_secret_configured: true, read_only_note: '只读',
    })
    const system = useSystemStore()
    system.status = {
      tasks: [{ name: 'daily_snapshot', status: 'idle', detail: '尚未创建组合账户；创建账户并录入账本后，自动快照即可开始积累', last_success_at: null, checked_at: '2026-12-10T13:00:00Z', symbol_count: 0 }],
    } as never
    vi.spyOn(system, 'refresh').mockResolvedValue(undefined)

    const wrapper = mount(SettingsPage, { global: { stubs: routerStub } })
    await flushPromises()
    expect(wrapper.text()).toContain('系统设置')
    expect(wrapper.text()).toContain('组合日终观察快照')
    expect(wrapper.text()).toContain('尚未创建组合账户')
    expect(wrapper.text()).toContain('已启用 1 个外部通知渠道')
    expect(wrapper.text()).toContain('外部通知渠道配置')
    expect(wrapper.text()).toContain('飞书自定义机器人')
    expect(wrapper.find('[data-testid="settings-channel-configs"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="settings-bitget-account"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('Bitget 合约账户（只读）')
    // 币安凭据卡片独立于 Bitget，已配置时显示启用状态与停用按钮。
    expect(wrapper.find('[data-testid="settings-binance-account"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="settings-binance-account"]').text()).toContain('币安合约账户（只读）')
    expect(wrapper.find('[data-testid="settings-binance-account"]').text()).toContain('已启用')
    expect(wrapper.find('[data-testid="settings-binance-account"]').findAll('input')).toHaveLength(2)
    await wrapper.find('[data-testid="settings-test-notify"]').trigger('click')
    await flushPromises()
    expect(notificationsApi.testNotification).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('已写入测试通知队列')
    wrapper.unmount()
  })
})
