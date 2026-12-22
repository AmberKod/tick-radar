import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import TrendDigestPanel from '../src/modules/settings/components/TrendDigestPanel.vue'
import * as settingsApi from '../src/modules/settings/api'
import * as channelApi from '../src/modules/notifications/api/channels'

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

vi.mock('../src/modules/settings/api', async importOriginal => {
  const actual = await importOriginal<typeof import('../src/modules/settings/api')>()
  return {
    ...actual,
    getTrendDigests: vi.fn(),
    createTrendDigest: vi.fn(),
    updateTrendDigest: vi.fn(),
    deleteTrendDigest: vi.fn(),
    previewTrendDigest: vi.fn(),
    sendTrendDigestNow: vi.fn(),
  }
})

const ruleFixture: settingsApi.TrendDigestRule = {
  id: 'rule-1',
  name: '5分钟合约快报',
  enabled: true,
  interval_minutes: 5,
  channels: ['FEISHU', 'EMAIL'],
  channel_ids: ['ch-1'],
  include_in_app: false,
  scopes: ['BITGET_POSITIONS', 'BINANCE_POSITIONS'],
  min_change_pct: '1.5',
  top_n: 12,
  quiet_start: '01:00',
  quiet_end: '08:00',
  last_slot: '2026-12-19T16:45+08:00',
  last_sent_at: '2026-12-19T08:45:02Z',
  last_status: 'SENT',
}

describe('定时趋势播报面板', () => {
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
    vi.mocked(settingsApi.getTrendDigests).mockResolvedValue({ items: [ruleFixture] })
    vi.mocked(settingsApi.createTrendDigest).mockResolvedValue(ruleFixture)
    vi.mocked(settingsApi.previewTrendDigest).mockResolvedValue({
      rule_id: 'rule-1',
      rule_name: '5分钟合约快报',
      slot: '2026-12-19T16:45+08:00',
      title: '【TickRadar 5分钟趋势】5分钟合约快报',
      short_body: '简报正文',
      full_text: 'BTCUSDT +2.10%',
      feishu_card: { header: { template: 'red' } },
      item_count: 3,
      max_abs_change_pct: '+2.10%',
      triggered_threshold: true,
    })
    vi.mocked(settingsApi.sendTrendDigestNow).mockResolvedValue({
      rule_id: 'rule-1',
      event_id: 'evt-1',
      channels: ['FEISHU', 'EMAIL'],
      outbox_ids: ['o1', 'o2'],
      title: '【TickRadar 5分钟趋势】5分钟合约快报',
      item_count: 3,
    })
  })

  it('展示已有播报规则并支持实时预览与立即试发', async () => {
    const wrapper = mount(TrendDigestPanel)
    await flushPromises()
    expect(wrapper.text()).toContain('5分钟合约快报')
    expect(wrapper.text()).toContain('异动 ≥ 1.5%')
    expect(wrapper.text()).toContain('已发送')

    await wrapper.find('[data-testid="digest-preview-btn"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="digest-preview-box"]').text()).toContain('BTCUSDT +2.10%')

    await wrapper.find('[data-testid="digest-send-now-btn"]').trigger('click')
    await flushPromises()
    expect(settingsApi.sendTrendDigestNow).toHaveBeenCalledWith('rule-1')
    expect(wrapper.text()).toContain('合约急报群')
    wrapper.unmount()
  })

  it('支持新建定时趋势播报规则并提交表单参数', async () => {
    vi.mocked(settingsApi.getTrendDigests).mockResolvedValue({ items: [] })
    const wrapper = mount(TrendDigestPanel)
    await flushPromises()
    await wrapper.find('[data-testid="digest-open-create-btn"]').trigger('click')
    await wrapper.find('[data-testid="digest-name-input"]').setValue('5分钟全市场监控')
    await wrapper.find('[data-testid="digest-interval-select"]').setValue('5')
    await wrapper.find('[data-testid="digest-threshold-input"]').setValue('2')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(settingsApi.createTrendDigest).toHaveBeenCalledWith(
      expect.objectContaining({
        name: '5分钟全市场监控',
        interval_minutes: 5,
        min_change_pct: '2',
      }),
    )
    wrapper.unmount()
  })
})
