import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import SymbolPoolsPage from '../src/modules/symbol_pools/views/SymbolPoolsPage.vue'
import * as poolApi from '../src/modules/symbol_pools/api'
import * as channelApi from '../src/modules/notifications/api/channels'
import * as trendsApi from '../src/modules/exchange_trends/api'
import type {
  PoolDTO,
  PoolEventDTO,
  PoolMemberDTO,
  PoolPreviewResponse,
  PoolRuleDTO,
} from '../src/modules/symbol_pools/types'

vi.mock('../src/modules/notifications/api/channels', () => ({
  channelTypeLabels: {
    FEISHU: '飞书群机器人',
    FEISHU_APP: '飞书应用机器人',
    EMAIL: '邮件（SMTP）',
    TELEGRAM: 'Telegram Bot',
    BARK: 'Bark 推送',
  },
  isPushChannel: (item: { channel_type: string }) => item.channel_type !== 'FEISHU_BOT',
  listNotificationChannels: vi.fn(),
}))

vi.mock('../src/modules/exchange_trends/api', () => ({
  getExchangeTrends: vi.fn(),
}))

vi.mock('../src/modules/symbol_pools/api', () => ({
  listPools: vi.fn(),
  createPool: vi.fn(),
  updatePool: vi.fn(),
  deletePool: vi.fn(),
  listPoolMembers: vi.fn(),
  addPoolMember: vi.fn(),
  removePoolMember: vi.fn(),
  listPoolRules: vi.fn(),
  createPoolRule: vi.fn(),
  updatePoolRule: vi.fn(),
  deletePoolRule: vi.fn(),
  previewPoolRule: vi.fn(),
  listPoolEvents: vi.fn(),
}))

const poolFixture: PoolDTO = {
  id: 'pool-1',
  name: '核心池',
  description: '混合观察池',
  member_count: 1,
  rule_count: 1,
  created_at: '2026-12-20T04:00:00Z',
  updated_at: '2026-12-20T04:00:00Z',
}

const memberFixture: PoolMemberDTO = {
  id: 'member-1',
  pool_id: 'pool-1',
  kind: 'EXCHANGE_CONTRACT',
  venue: 'BITGET',
  symbol: 'BTCUSDT',
  item_key: 'EXCHANGE_CONTRACT:BITGET:BTCUSDT',
  display_name: '比特币 BTCUSDT',
  quote: {
    price: '100000',
    change_5m: '0.5',
    change_1h: '2.4',
    change_24h: '-1.2',
    change_7d: '10',
    funding_rate: '0.01',
    volume_24h: '500000000',
    quality_status: 'OK',
  },
  created_at: '2026-12-20T04:00:00Z',
}

const ruleFixture: PoolRuleDTO = {
  id: 'rule-1',
  pool_id: 'pool-1',
  pool_name: '核心池',
  name: '1小时异动',
  enabled: true,
  match_mode: 'ANY',
  conditions: [{ type: 'CHANGE_ABOVE', window: '1h', threshold: '2' }],
  cooldown_seconds: 1800,
  quiet_start: '01:00',
  quiet_end: '08:00',
  channel_ids: ['ch-1'],
  include_in_app: true,
  last_triggered_at: '2026-12-20T04:05:00Z',
  last_status: 'TRIGGERED',
  created_at: '2026-12-20T04:00:00Z',
  updated_at: '2026-12-20T04:00:00Z',
}

const eventFixture: PoolEventDTO = {
  id: 'evt-1',
  pool_id: 'pool-1',
  pool_name: '核心池',
  rule_id: 'rule-1',
  rule_name: '旧规则名',
  item_count: 1,
  symbols_summary: '比特币 BTCUSDT',
  title: '【TickRadar 标的池触发】1小时异动（比特币 BTCUSDT）',
  body: '标的池触发：1小时异动',
  items: [
    {
      item_key: 'EXCHANGE_CONTRACT:BITGET:BTCUSDT',
      kind: 'EXCHANGE_CONTRACT',
      venue: 'BITGET',
      symbol: 'BTCUSDT',
      display_name: '比特币 BTCUSDT',
      price: '100000',
      change_5m: '+0.50%',
      change_1h: '+2.40%',
      change_24h: '-1.20%',
      change_7d: '+10.00%',
      funding_rate: '+0.01%',
      volume_24h: '5.00 亿 U',
      matched: [
        {
          type: 'CHANGE_ABOVE',
          window: '1h',
          threshold: '2',
          value: '1小时涨跌幅 +2.40%',
          text: '1小时涨跌幅 +2.40%（1小时涨跌幅高于 2%）',
        },
      ],
    },
  ],
  created_at: '2026-12-20T04:05:00Z',
}

const previewFixture: PoolPreviewResponse = {
  rule_id: 'rule-1',
  checked_at: '2026-12-20T04:06:00Z',
  member_count: 1,
  matched_count: 1,
  items: eventFixture.items,
}

describe('标的池监控页面', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(channelApi.listNotificationChannels).mockResolvedValue({
      items: [
        {
          id: 'ch-1',
          name: '合约急报群',
          channel_type: 'FEISHU',
          enabled: true,
          is_default: true,
          summary: '群 Webhook',
        } as never,
      ],
    })
    vi.mocked(trendsApi.getExchangeTrends).mockResolvedValue({
      venue: 'BITGET',
      contracts: [
        { symbol: 'BTCUSDT' },
        { symbol: 'AAPLUSDT' },
        { symbol: 'MUUSDT' },
      ],
    } as never)
    vi.mocked(poolApi.listPools).mockResolvedValue({ items: [poolFixture] })
    vi.mocked(poolApi.listPoolMembers).mockResolvedValue({
      pool_id: 'pool-1',
      items: [memberFixture],
    })
    vi.mocked(poolApi.listPoolRules).mockResolvedValue({ items: [ruleFixture] })
    vi.mocked(poolApi.listPoolEvents).mockResolvedValue({ items: [eventFixture], total: 1 })
    vi.mocked(poolApi.previewPoolRule).mockResolvedValue(previewFixture)
    vi.mocked(poolApi.createPool).mockResolvedValue({ ...poolFixture, id: 'pool-2', name: '新池' })
    vi.mocked(poolApi.addPoolMember).mockResolvedValue({
      ...memberFixture,
      id: 'member-2',
      symbol: 'ETHUSDT',
      display_name: '以太坊 ETHUSDT',
    })
    vi.mocked(poolApi.createPoolRule).mockResolvedValue(ruleFixture)
    vi.mocked(poolApi.updatePoolRule).mockResolvedValue({ ...ruleFixture, enabled: false })
    vi.mocked(poolApi.deletePoolRule).mockResolvedValue(undefined)
  })

  it('展示标的池成员行情、规则与触发历史，并支持即时检查', async () => {
    const wrapper = mount(SymbolPoolsPage)
    await flushPromises()

    expect(wrapper.text()).toContain('核心池')
    const memberRow = wrapper.find('[data-testid="member-row"]')
    expect(memberRow.text()).toContain('比特币')
    expect(memberRow.text()).toContain('BTCUSDT')
    expect(memberRow.text()).toContain('Bitget')
    expect(wrapper.text()).toContain('+2.40%')
    expect(wrapper.text()).toContain('1小时异动')
    // 触发历史中的规则名优先展示当前规则名，避免改名后历史记录显示旧名称
    expect(wrapper.text()).not.toContain('旧规则名')
    expect(wrapper.findAll('[data-testid="rule-conditions"] .pools-condition-chip')).toHaveLength(1)
    expect(wrapper.text()).toContain('1h 涨跌幅 > 2%')
    expect(wrapper.text()).toContain('合约急报群 / 站内通知')
    expect(wrapper.text()).toContain('已触发')

    await wrapper.find('[data-testid="rule-preview-btn"]').trigger('click')
    await flushPromises()
    expect(poolApi.previewPoolRule).toHaveBeenCalledWith('rule-1')
    expect(wrapper.find('[data-testid="preview-box"]').text()).toContain('命中 1 / 1')

    await wrapper.find('[data-testid="event-row"]').trigger('click')
    expect(wrapper.text()).toContain('【TickRadar 标的池触发】')
    wrapper.unmount()
  })

  it('支持新建标的池、添加成员与新建监控规则', async () => {
    const wrapper = mount(SymbolPoolsPage)
    await flushPromises()

    await wrapper.find('[data-testid="pool-open-create-btn"]').trigger('click')
    await wrapper.find('[data-testid="pool-name-input"]').setValue('新池')
    await wrapper.find('[data-testid="pool-desc-input"]').setValue('美股 RWA')
    vi.mocked(poolApi.listPools).mockResolvedValue({
      items: [poolFixture, { ...poolFixture, id: 'pool-2', name: '新池' }],
    })
    await wrapper.find('[data-testid="pool-editor-modal"] form').trigger('submit')
    await flushPromises()
    expect(poolApi.createPool).toHaveBeenCalledWith({ name: '新池', description: '美股 RWA' })

    expect(wrapper.find('[data-testid="member-contract-hint"]').text()).toContain(
      '已加载 3 个 Bitget 合约',
    )
    await wrapper.find('[data-testid="member-symbol-input"]').setValue('ethusdt')
    await wrapper.find('.pools-member-form').trigger('submit')
    await flushPromises()
    expect(poolApi.addPoolMember).toHaveBeenCalledWith('pool-2', {
      kind: 'EXCHANGE_CONTRACT',
      venue: 'BITGET',
      symbol: 'ETHUSDT',
    })

    await wrapper.find('[data-testid="rule-open-create-btn"]').trigger('click')
    await wrapper.find('[data-testid="rule-name-input"]').setValue('1小时异动')
    await wrapper.find('[data-testid="rule-condition-threshold"]').setValue('2')
    await wrapper.find('[data-testid="rule-editor-modal"] form').trigger('submit')
    await flushPromises()
    expect(poolApi.createPoolRule).toHaveBeenCalledWith(
      expect.objectContaining({
        pool_id: 'pool-2',
        name: '1小时异动',
        enabled: true,
        match_mode: 'ANY',
        conditions: [{ type: 'CHANGE_ABOVE', window: '1h', threshold: '2' }],
        channel_ids: [],
        include_in_app: true,
      }),
    )
    wrapper.unmount()
  })

  it('规则弹窗可切换条件类型、增删条件并校验渠道', async () => {
    const wrapper = mount(SymbolPoolsPage)
    await flushPromises()
    await wrapper.find('[data-testid="rule-open-create-btn"]').trigger('click')

    await wrapper.find('[data-testid="rule-name-input"]').setValue('价格突破')
    const typeSelect = wrapper.find('[data-testid="rule-condition-type"]')
    await typeSelect.setValue('PRICE_ABOVE')
    expect(wrapper.find('[data-testid="rule-condition-window"]').exists()).toBe(false)
    await wrapper.find('[data-testid="rule-add-condition-btn"]').trigger('click')
    expect(wrapper.findAll('[data-testid="rule-condition-row"]')).toHaveLength(2)
    await wrapper.findAll('[data-testid="rule-condition-threshold"]')[0].setValue('100')

    // 取消站内通知且未选渠道时应提示
    await wrapper.find('[data-testid="rule-include-in-app"]').setValue(false)
    await wrapper.find('[data-testid="rule-editor-modal"] form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain('请至少选择一个推送渠道或勾选站内通知')
    expect(poolApi.createPoolRule).not.toHaveBeenCalled()

    // 勾选已有渠道后保存成功
    const channelCheckbox = wrapper.find('[data-testid="rule-editor-modal"] input[type="checkbox"]')
    await channelCheckbox.setValue(true)
    await wrapper.find('[data-testid="rule-editor-modal"] form').trigger('submit')
    await flushPromises()
    expect(poolApi.createPoolRule).toHaveBeenCalledWith(
      expect.objectContaining({
        conditions: [
          { type: 'PRICE_ABOVE', window: null, threshold: '100' },
          { type: 'CHANGE_ABOVE', window: '1h', threshold: '2' },
        ],
        channel_ids: ['ch-1'],
        include_in_app: false,
      }),
    )
    wrapper.unmount()
  })

  it('支持启停与删除规则，删除前需二次确认', async () => {
    const wrapper = mount(SymbolPoolsPage)
    await flushPromises()
    const buttons = wrapper.findAll('[data-testid="rule-row"] button')
    const toggleButton = buttons.find(button => button.text().includes('停用'))
    expect(toggleButton).toBeTruthy()
    await toggleButton!.trigger('click')
    await flushPromises()
    expect(poolApi.updatePoolRule).toHaveBeenCalledWith(
      'rule-1',
      expect.objectContaining({ enabled: false, pool_id: 'pool-1', name: '1小时异动' }),
    )

    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
    await wrapper.find('[data-testid="rule-delete-btn"]').trigger('click')
    await flushPromises()
    expect(poolApi.deletePoolRule).not.toHaveBeenCalled()

    confirmSpy.mockReturnValue(true)
    await wrapper.find('[data-testid="rule-delete-btn"]').trigger('click')
    await flushPromises()
    expect(poolApi.deletePoolRule).toHaveBeenCalledWith('rule-1')
    confirmSpy.mockRestore()
    wrapper.unmount()
  })

  it('切换交易所时会独立加载对应合约列表', async () => {
    let resolveBitget: (value: unknown) => void = () => {}
    vi.mocked(trendsApi.getExchangeTrends).mockImplementation((venue) => {
      if (venue === 'BITGET') {
        return new Promise(resolve => {
          resolveBitget = resolve
        }) as never
      }
      return Promise.resolve({
        venue: 'BINANCE',
        contracts: [{ symbol: 'BTCUSDT' }, { symbol: 'ETHUSDT' }],
      }) as never
    })
    const wrapper = mount(SymbolPoolsPage)
    await flushPromises()
    // Bitget 合约列表仍在加载时切换到币安，币安列表仍应正常加载
    await wrapper.find('[data-testid="member-venue-select"]').setValue('BINANCE')
    await flushPromises()
    expect(trendsApi.getExchangeTrends).toHaveBeenCalledWith('BINANCE')
    expect(wrapper.find('[data-testid="member-contract-hint"]').text()).toContain(
      '已加载 2 个 币安 合约',
    )
    resolveBitget({ venue: 'BITGET', contracts: [] })
    await flushPromises()
    wrapper.unmount()
  })
})
