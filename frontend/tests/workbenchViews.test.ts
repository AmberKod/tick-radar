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
import * as exchangeAccountApi from '../src/modules/exchange_account/api'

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

vi.mock('../src/modules/notifications/api/channels', () => ({
  channelTypeLabels: {
    FEISHU: '飞书群机器人',
    FEISHU_APP: '飞书应用机器人',
    EMAIL: '邮件（SMTP）',
    TELEGRAM: 'Telegram Bot',
    BARK: 'Bark 推送',
  },
  isPushChannel: (item: { channel_type: string }) => item.channel_type !== 'FEISHU_BOT',
  listNotificationChannels: vi.fn().mockResolvedValue({ items: [] }),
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
  getTrendDigests: vi.fn().mockResolvedValue({ items: [] }),
  createTrendDigest: vi.fn(),
  updateTrendDigest: vi.fn(),
  deleteTrendDigest: vi.fn(),
  previewTrendDigest: vi.fn(),
  sendTrendDigestNow: vi.fn(),
}))

vi.mock('../src/modules/exchange_account/api', () => ({
  getPositions: vi.fn(),
  refreshPositions: vi.fn(),
  getBitgetPositions: vi.fn(),
  refreshBitgetPositions: vi.fn(),
  getBinancePositions: vi.fn(),
  refreshBinancePositions: vi.fn(),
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

function mockDashboardDefaults() {
  vi.mocked(dashboardApi.getDashboardCalendar).mockResolvedValue({
    checked_at: '2026-12-18T15:30:00Z',
    statuses: [
      { exchange: 'SSE', state: 'MARKET_CLOSED', next_open: null },
      { exchange: 'HKEX', state: 'MARKET_CLOSED', next_open: null },
      { exchange: 'NASDAQ', state: 'REGULAR_SESSION', next_open: null },
    ],
  } as never)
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
    checked_at: '2026-12-18T15:30:00Z',
    warnings: [],
    fx: { status: 'UNAVAILABLE', batch: null, age_days: null, warnings: [] },
    accounts: [],
  } as never)
  vi.mocked(dashboardApi.getDashboardGroups).mockResolvedValue({ groups: [] })
  vi.mocked(dashboardApi.getDashboardRules).mockResolvedValue({ items: [] } as never)
  vi.mocked(dashboardApi.getDashboardEvents).mockResolvedValue({ items: [], total: 0, page: 1, page_size: 6 } as never)
  vi.mocked(dashboardApi.getDashboardSchedules).mockResolvedValue({ items: [] } as never)
  vi.mocked(dashboardApi.getDashboardInbox).mockResolvedValue({ items: [], total: 0, unread_count: 0, page: 1, page_size: 5 } as never)
}

const bitgetPositionsFixture = {
  venue: 'BITGET',
  product_type: 'USDT-FUTURES',
  account_mode: 'UTA',
  source: 'bitget_usdt_futures_private',
  configured: true,
  account: {
    margin_coin: 'USDT', account_equity: '500.00', available: '420.00', unrealized_pl: '12.50',
    crossed_risk_rate: null, usdt_equity: '500.00', max_transfer_out: '400.00',
    margin_ratio: '0.06', position_value: '80.00', mmr: '1.50', effective_equity: '490.00',
  },
  positions: [
    {
      symbol: 'BTCUSDT', hold_side: 'long', margin_coin: 'USDT', total: '0.002', position_amt: null,
      available: '0.002', locked: '0', open_price_avg: '37355.5', mark_price: '37370.5',
      unrealized_pl: '0.03', leverage: '20', margin_size: '3.73', position_balance: null,
      achieved_profits: '0', liquidation_price: '31725', margin_mode: 'crossed', pos_mode: 'hedge_mode',
      margin_ratio: '0.02', profit_rate: null, mmr: null, break_even_price: null, position_status: null,
      notional: null, c_time_raw: '1700807507275', open_time_utc: null, u_time_raw: null,
    },
  ],
  spot_balances: [],
  received_at: '2026-12-18T15:30:00Z',
  attempted_at: '2026-12-18T15:30:00Z',
  cache_age_seconds: 3,
  quality_status: 'UNKNOWN',
  observation_only: true,
  disclosure: '只读',
  error: null,
  warnings: [],
  checked_at: '2026-12-18T15:30:00Z',
}

const binancePositionsFixture = {
  ...bitgetPositionsFixture,
  venue: 'BINANCE',
  product_type: 'USDM-PERPETUAL',
  account_mode: 'HEDGE',
  source: 'binance_usdm_private',
  account: { ...bitgetPositionsFixture.account, account_equity: '125.43', available: '109.62', unrealized_pl: '-63.15' },
  positions: [
    {
      ...bitgetPositionsFixture.positions[0],
      symbol: 'AAPLUSDT', hold_side: 'short', total: '0.15', position_amt: '-0.15',
      open_price_avg: '336.35', mark_price: '333.95', unrealized_pl: '0.36', leverage: '10',
      margin_mode: 'cross', pos_mode: 'hedge_mode', liquidation_price: '1131.15', notional: '-50.09',
    },
    {
      ...bitgetPositionsFixture.positions[0],
      symbol: 'NVDLUSDT', hold_side: 'long', total: '2.76', position_amt: '2.76',
      open_price_avg: '21.66', mark_price: '10.78', unrealized_pl: '-30.01', leverage: '20',
      margin_mode: 'cross', pos_mode: 'hedge_mode', liquidation_price: null, notional: '29.76',
    },
  ],
  spot_balances: [{ asset: 'USDC', free: '0.54794520', locked: '0.00000000' }],
  error: null,
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  useAuthStore().authenticated = true
  useAuthStore().username = 'admin'
  vi.mocked(exchangeAccountApi.getPositions).mockImplementation(async venue =>
    (venue === 'BINANCE' ? binancePositionsFixture : bitgetPositionsFixture) as never,
  )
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
    expect(wrapper.text()).toContain('通知渠道与定时播报')
    expect(wrapper.find('[data-testid="settings-manage-channels"]').exists()).toBe(true)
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

  it('工作台总览展示两所只读合约持仓，按未实现盈亏绝对值降序并支持按交易所筛选', async () => {
    mockDashboardDefaults()
    const wrapper = mount(DashboardPage, { global: { stubs: routerStub } })
    await flushPromises()

    expect(exchangeAccountApi.getPositions).toHaveBeenCalledWith('BITGET', expect.anything())
    expect(exchangeAccountApi.getPositions).toHaveBeenCalledWith('BINANCE', expect.anything())

    const panel = wrapper.find('[data-testid="dashboard-positions"]')
    expect(panel.exists()).toBe(true)
    expect(panel.text()).toContain('合约持仓')

    const bitgetSummary = panel.find('[data-testid="dashboard-positions-summary-bitget"]')
    const binanceSummary = panel.find('[data-testid="dashboard-positions-summary-binance"]')
    expect(bitgetSummary.text()).toContain('500.00')
    expect(bitgetSummary.text()).toContain('统一交易账户 (UTA)')
    expect(binanceSummary.text()).toContain('125.43')
    expect(binanceSummary.text()).toContain('双向持仓模式')
    expect(binanceSummary.text()).toContain('2 / 1')

    // 3 条持仓按 |unrealized_pl| 降序：NVDLUSDT(-30.01) → AAPLUSDT(0.36) → BTCUSDT(0.03)
    const rows = panel.findAll('[data-testid="dashboard-position-row"]')
    expect(rows).toHaveLength(3)
    expect(rows[0]!.text()).toContain('NVDLUSDT')
    expect(rows[0]!.text()).toContain('-30.01')
    expect(rows[0]!.text()).toContain('20x')
    expect(rows[0]!.text()).toContain('全仓 · 双向')
    expect(rows[1]!.text()).toContain('AAPLUSDT')
    expect(rows[1]!.text()).toContain('空')
    expect(rows[2]!.text()).toContain('BTCUSDT')

    await panel.find('[data-testid="dashboard-positions-filter-binance"]').trigger('click')
    const binanceRows = panel.findAll('[data-testid="dashboard-position-row"]')
    expect(binanceRows).toHaveLength(2)
    expect(binanceRows.every(row => row.text().includes('币安'))).toBe(true)

    await panel.find('[data-testid="dashboard-positions-filter-bitget"]').trigger('click')
    const bitgetRows = panel.findAll('[data-testid="dashboard-position-row"]')
    expect(bitgetRows).toHaveLength(1)
    expect(bitgetRows[0]!.text()).toContain('BTCUSDT')

    await panel.find('[data-testid="dashboard-positions-filter-all"]').trigger('click')
    expect(panel.findAll('[data-testid="dashboard-position-row"]')).toHaveLength(3)
    wrapper.unmount()
  })

  it('工作台持仓超过 8 条时仅展示前 8 条并提示前往持仓页查看全部', async () => {
    mockDashboardDefaults()
    const manyPositions = Array.from({ length: 10 }, (_, index) => ({
      ...bitgetPositionsFixture.positions[0],
      symbol: `POS${index}USDT`,
      unrealized_pl: String(index + 1),
      leverage: index === 9 ? null : '10',
    }))
    vi.mocked(exchangeAccountApi.getPositions).mockImplementation(async venue =>
      (venue === 'BITGET'
        ? { ...bitgetPositionsFixture, positions: manyPositions }
        : { ...binancePositionsFixture, positions: [] }) as never,
    )
    const wrapper = mount(DashboardPage, { global: { stubs: routerStub } })
    await flushPromises()

    const panel = wrapper.find('[data-testid="dashboard-positions"]')
    const rows = panel.findAll('[data-testid="dashboard-position-row"]')
    expect(rows).toHaveLength(8)
    // 未实现盈亏绝对值最大的 POS9USDT 排在最前，杠杆缺失显示「—」。
    expect(rows[0]!.text()).toContain('POS9USDT')
    expect(rows[0]!.findAll('td')[7]!.text()).toBe('—')
    expect(panel.find('[data-testid="dashboard-positions-more"]').text()).toContain('还有 2 条持仓未展示')
    wrapper.unmount()
  })

  it('单所持仓读取失败时展示告警且不影响另一所持仓与总览其他卡片', async () => {
    mockDashboardDefaults()
    vi.mocked(exchangeAccountApi.getPositions).mockImplementation(async venue => {
      if (venue === 'BITGET') throw new Error('network down')
      return binancePositionsFixture as never
    })
    const wrapper = mount(DashboardPage, { global: { stubs: routerStub } })
    await flushPromises()

    const panel = wrapper.find('[data-testid="dashboard-positions"]')
    const alert = panel.find('[data-testid="dashboard-positions-error"]')
    expect(alert.exists()).toBe(true)
    expect(alert.text()).toContain('Bitget')
    expect(alert.text()).not.toContain('币安')
    expect(panel.find('[data-testid="dashboard-positions-summary-binance"]').text()).toContain('125.43')
    const rows = panel.findAll('[data-testid="dashboard-position-row"]')
    expect(rows).toHaveLength(2)
    expect(rows.every(row => row.text().includes('币安'))).toBe(true)
    // 总览其余卡片仍正常渲染
    expect(wrapper.text()).toContain('工作台总览')
    expect(wrapper.find('[data-testid="empty-workspace-guide"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('两所均未配置只读凭据时在工作台展示系统设置引导', async () => {
    mockDashboardDefaults()
    vi.mocked(exchangeAccountApi.getPositions).mockImplementation(async venue =>
      ({
        ...(venue === 'BINANCE' ? binancePositionsFixture : bitgetPositionsFixture),
        venue,
        configured: false,
        account: null,
        positions: [],
        spot_balances: [],
        error: { code: 'NOT_CONFIGURED', message: '未配置只读 API 凭据' },
      }) as never,
    )
    const wrapper = mount(DashboardPage, { global: { stubs: routerStub } })
    await flushPromises()

    const panel = wrapper.find('[data-testid="dashboard-positions"]')
    expect(panel.find('[data-testid="dashboard-positions-summary-bitget"]').text()).toContain('未配置凭据')
    expect(panel.find('[data-testid="dashboard-positions-summary-binance"]').text()).toContain('未配置凭据')
    expect(panel.find('[data-testid="dashboard-positions-summary-bitget"]').text()).toContain('前往系统设置')
    expect(panel.find('[data-testid="dashboard-positions-empty"]').text()).toContain('尚未配置 Bitget / 币安只读 API 凭据')
    expect(panel.findAll('[data-testid="dashboard-position-row"]')).toHaveLength(0)
    wrapper.unmount()
  })

  it('筛选到无持仓的交易所时展示空态提示', async () => {
    mockDashboardDefaults()
    vi.mocked(exchangeAccountApi.getPositions).mockImplementation(async venue =>
      (venue === 'BITGET'
        ? bitgetPositionsFixture
        : { ...binancePositionsFixture, positions: [], spot_balances: [] }) as never,
    )
    const wrapper = mount(DashboardPage, { global: { stubs: routerStub } })
    await flushPromises()

    const panel = wrapper.find('[data-testid="dashboard-positions"]')
    expect(panel.findAll('[data-testid="dashboard-position-row"]')).toHaveLength(1)
    await panel.find('[data-testid="dashboard-positions-filter-binance"]').trigger('click')
    expect(panel.findAll('[data-testid="dashboard-position-row"]')).toHaveLength(0)
    expect(panel.find('[data-testid="dashboard-positions-empty"]').text()).toContain('当前所选交易所没有永续持仓')
    wrapper.unmount()
  })

  it('自选焦点行情正确渲染 change_percent，且刷新期间切分组不会锁死刷新按钮（P0 回归）', async () => {
    mockDashboardDefaults()
    vi.mocked(exchangeAccountApi.getPositions).mockResolvedValue(bitgetPositionsFixture as never)
    const groups = [
      { id: 'g1', name: '核心', sort_order: 1, item_count: 1, created_at: '2026-12-18T00:00:00Z' },
      { id: 'g2', name: '观察', sort_order: 2, item_count: 1, created_at: '2026-12-18T00:00:00Z' },
    ]
    vi.mocked(dashboardApi.getDashboardGroups).mockResolvedValue({ groups } as never)
    vi.mocked(dashboardApi.getDashboardGroupItems).mockResolvedValue({
      items: [
        {
          id: 'i1',
          group_id: 'g1',
          sort_order: 1,
          note: '',
          security: {
            id: 's1', symbol: 'CN:600519', name: '贵州茅台', market: 'CN',
            exchange: 'SSE', security_type: 'STOCK', currency: 'CNY', status: 'ACTIVE',
          },
        },
      ],
    } as never)
    vi.mocked(dashboardApi.getDashboardQuotes).mockResolvedValue({
      checked_at: '2026-12-18T15:30:00Z',
      quotes: [
        {
          symbol: 'CN:600519', name: '贵州茅台', market: 'CN', currency: 'CNY',
          price: '1542.00', prev_close: '1506.59', change: '35.41', change_percent: '2.35',
          source: 'futu_openapi', quality_status: 'UNKNOWN',
        },
      ],
    } as never)

    const wrapper = mount(DashboardPage, { global: { stubs: routerStub } })
    await flushPromises()
    expect(wrapper.text()).toContain('+2.35%')
    expect(wrapper.find('.tr-pill.up').exists()).toBe(true)

    // 模拟 refreshAll 在途时切换自选分组，完成后刷新按钮不得永久卡在 loading
    let resolveCal!: (v: unknown) => void
    vi.mocked(dashboardApi.getDashboardCalendar).mockImplementationOnce(
      () => new Promise(resolve => { resolveCal = resolve }) as never,
    )
    const refreshBtn = wrapper.findAll('button').find(b => b.text().includes('刷新总览'))!
    await refreshBtn.trigger('click')
    const select = wrapper.find('select.dash-select')
    await select.setValue('g2')
    resolveCal({ checked_at: '2026-12-18T15:31:00Z', statuses: [] })
    await flushPromises()
    expect(refreshBtn.attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('工作台按交易所筛选到未配置交易所时提示未配置而非没有持仓（P1 回归）', async () => {
    mockDashboardDefaults()
    vi.mocked(exchangeAccountApi.getPositions).mockImplementation(async venue =>
      (venue === 'BITGET'
        ? bitgetPositionsFixture
        : {
            ...binancePositionsFixture,
            configured: false,
            account: null,
            positions: [],
            spot_balances: [],
            error: { code: 'NOT_CONFIGURED', message: '尚未配置币安凭据' },
          }) as never,
    )
    const wrapper = mount(DashboardPage, { global: { stubs: routerStub } })
    await flushPromises()
    const panel = wrapper.find('[data-testid="dashboard-positions"]')
    await panel.find('[data-testid="dashboard-positions-filter-binance"]').trigger('click')
    expect(panel.find('[data-testid="dashboard-positions-empty"]').text()).toContain('尚未配置')
    expect(panel.find('[data-testid="dashboard-positions-empty"]').text()).not.toContain('没有永续持仓')
    wrapper.unmount()
  })
})
