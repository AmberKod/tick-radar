import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import NotificationChannelsPage from '../src/modules/notifications/views/NotificationChannelsPage.vue'
import ChannelSelector from '../src/modules/notifications/components/ChannelSelector.vue'
import * as channelsApi from '../src/modules/notifications/api/channels'
import * as notificationsApi from '../src/modules/notifications/api'
import * as settingsApi from '../src/modules/settings/api'

vi.mock('../src/modules/notifications/api/channels', async importOriginal => {
  const actual = await importOriginal<typeof import('../src/modules/notifications/api/channels')>()
  return {
    ...actual,
    listNotificationChannels: vi.fn(),
    createNotificationChannel: vi.fn(),
    updateNotificationChannel: vi.fn(),
    deleteNotificationChannel: vi.fn(),
    testNotificationChannel: vi.fn(),
  }
})

vi.mock('../src/modules/notifications/api', () => ({
  getOutboxProgress: vi.fn(),
  getDeliveries: vi.fn(),
  retryOutbox: vi.fn(),
}))

vi.mock('../src/modules/settings/api', async importOriginal => {
  const actual = await importOriginal<typeof import('../src/modules/settings/api')>()
  return {
    ...actual,
    getTrendDigests: vi.fn().mockResolvedValue({ items: [] }),
  }
})

const routerStub = { RouterLink: { props: ['to'], template: '<a :href="String(to)"><slot /></a>' } }

const channelFixtures: channelsApi.NotificationChannelItem[] = [
  {
    id: 'ch-feishu-dm',
    name: '飞书私聊-本人',
    channel_type: 'FEISHU_APP',
    enabled: true,
    is_default: true,
    summary: 'cli_abc → open_id:ou_123',
    webhook_url_configured: false,
    secret_configured: false,
    feishu_domain: 'https://open.feishu.cn',
    app_id: 'cli_abc',
    app_secret_configured: true,
    receive_id_type: 'open_id',
    receive_id: 'ou_123',
    host: '',
    port: 587,
    security: 'starttls',
    username: '',
    password_configured: false,
    from_address: '',
    to_addresses: '',
    server_url: 'https://api.day.app',
    device_key_configured: false,
    chat_id: '',
    bot_token_configured: false,
    proxy_configured: false,
    created_at: '2026-12-19T00:00:00Z',
    updated_at: '2026-12-19T00:00:00Z',
  },
  {
    id: 'ch-feishu-group',
    name: '合约急报群',
    channel_type: 'FEISHU',
    enabled: true,
    is_default: false,
    summary: '群 Webhook · 已加签',
    webhook_url_configured: true,
    secret_configured: true,
    feishu_domain: 'https://open.feishu.cn',
    app_id: '',
    app_secret_configured: false,
    receive_id_type: 'open_id',
    receive_id: '',
    host: '',
    port: 587,
    security: 'starttls',
    username: '',
    password_configured: false,
    from_address: '',
    to_addresses: '',
    server_url: 'https://api.day.app',
    device_key_configured: false,
    chat_id: '',
    bot_token_configured: false,
    proxy_configured: false,
    created_at: '2026-12-19T00:00:00Z',
    updated_at: '2026-12-19T00:00:00Z',
  },
]

const botChannelFixture: channelsApi.NotificationChannelItem = {
  id: 'ch-feishu-bot',
  name: '飞书交互机器人',
  channel_type: 'FEISHU_BOT',
  enabled: true,
  is_default: false,
  summary: 'cli_bot → 长连接交互机器人',
  webhook_url_configured: false,
  secret_configured: false,
  feishu_domain: 'https://open.feishu.cn',
  app_id: 'cli_bot',
  app_secret_configured: true,
  receive_id_type: 'open_id',
  receive_id: '',
  host: '',
  port: 587,
  security: 'starttls',
  username: '',
  password_configured: false,
  from_address: '',
  to_addresses: '',
  server_url: 'https://api.day.app',
  device_key_configured: false,
  chat_id: '',
  bot_token_configured: false,
  proxy_configured: false,
  created_at: '2026-12-19T00:00:00Z',
  updated_at: '2026-12-19T00:00:00Z',
}

describe('独立通知渠道管理页与渠道多选器', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(channelsApi.listNotificationChannels).mockResolvedValue({ items: channelFixtures })
    vi.mocked(channelsApi.createNotificationChannel).mockResolvedValue(channelFixtures[0]!)
    vi.mocked(channelsApi.testNotificationChannel).mockResolvedValue({
      channel_id: 'ch-feishu-dm',
      channel_name: '飞书私聊-本人',
      channel_type: 'FEISHU_APP',
      event_id: 'evt-1',
      outbox_id: 'outbox-12345678',
    })
    vi.mocked(settingsApi.getTrendDigests).mockResolvedValue({ items: [] })
    vi.mocked(notificationsApi.getOutboxProgress).mockResolvedValue({
      items: [
        {
          id: 'outbox-12345678',
          event_id: 'evt-1',
          channel: 'FEISHU_APP',
          channel_id: 'ch-feishu-dm',
          channel_name: '飞书私聊-本人',
          title: '通知渠道测试',
          body: '这是一条单渠道测试消息。',
          status: 'PENDING',
          attempts: 0,
          max_attempts: 5,
          next_attempt_at: '2026-12-19T00:00:00Z',
          created_at: '2026-12-19T00:00:00Z',
          sent_at: null,
          last_error: null,
        },
      ],
      total: 1,
      page: 1,
      page_size: 20,
    })
  })

  it('展示多实例渠道列表并支持新建飞书应用机器人与单渠道测试', async () => {
    const wrapper = mount(NotificationChannelsPage, { global: { stubs: routerStub } })
    await flushPromises()

    const rows = wrapper.findAll('[data-testid="channel-instance-row"]')
    expect(rows).toHaveLength(2)
    expect(wrapper.text()).toContain('飞书私聊-本人')
    expect(wrapper.text()).toContain('合约急报群')

    await rows[0]!.find('[data-testid="channel-test-btn"]').trigger('click')
    await flushPromises()
    expect(channelsApi.testNotificationChannel).toHaveBeenCalledWith('ch-feishu-dm')
    expect(wrapper.text()).toContain('已向「飞书私聊-本人」发送单渠道测试')

    // 列表页默认不展开表单，点击「新建通知渠道」弹窗填写
    expect(wrapper.find('[data-testid="channel-editor-modal"]').exists()).toBe(false)
    await wrapper.find('[data-testid="channel-open-create-btn"]').trigger('click')
    await wrapper.find('[data-testid="channel-name-input"]').setValue('美股私聊机器人')
    await wrapper.find('[data-testid="channel-type-select"]').setValue('FEISHU_APP')
    await wrapper.find('[data-testid="channel-appid-input"]').setValue('cli_us_bot')
    await wrapper.find('[data-testid="channel-appsecret-input"]').setValue('secret_12345678')
    await wrapper.find('[data-testid="channel-receiveid-input"]').setValue('ou_me')
    await wrapper.find('[data-testid="channel-editor-modal"] form').trigger('submit')
    await flushPromises()
    expect(channelsApi.createNotificationChannel).toHaveBeenCalledWith(
      expect.objectContaining({
        name: '美股私聊机器人',
        channel_type: 'FEISHU_APP',
        app_id: 'cli_us_bot',
        receive_id: 'ou_me',
      }),
    )
    wrapper.unmount()
  })

  it('测试发送后可在「发送进度」页签查看该消息的实时状态', async () => {
    const wrapper = mount(NotificationChannelsPage, { global: { stubs: routerStub } })
    await flushPromises()

    const rows = wrapper.findAll('[data-testid="channel-instance-row"]')
    await rows[0]!.find('[data-testid="channel-test-btn"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('请在「发送进度」页签查看实时送达状态')

    await wrapper.find('[data-testid="tab-send-progress"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="notification-progress-panel"]').exists()).toBe(true)
    expect(notificationsApi.getOutboxProgress).toHaveBeenCalledWith(1, 20, '', '', expect.anything())
    const progressRow = wrapper.find('[data-testid="progress-row"]')
    expect(progressRow.exists()).toBe(true)
    expect(progressRow.classes()).toContain('nc-progress-focus')
    expect(progressRow.text()).toContain('待投递')
    wrapper.unmount()
  })

  it('规则表单渠道多选器支持在默认、仅站内、多选指定渠道间切换', async () => {
    const wrapper = mount(ChannelSelector, {
      props: { modelValue: ['ch-feishu-dm'], mode: 'rule' },
      global: { stubs: routerStub },
    })
    await flushPromises()
    await wrapper.find('[data-testid="channel-opt-ch-feishu-group"]').trigger('change')
    const emitted = wrapper.emitted('update:modelValue')
    expect(emitted?.at(-1)?.[0]).toEqual(['ch-feishu-dm', 'ch-feishu-group'])
    wrapper.unmount()
  })

  it('飞书交互机器人只用于对话：不显示测试发送且不出现在推送渠道多选器', async () => {
    vi.mocked(channelsApi.listNotificationChannels).mockResolvedValue({
      items: [...channelFixtures, botChannelFixture],
    })
    const wrapper = mount(NotificationChannelsPage, { global: { stubs: routerStub } })
    await flushPromises()
    const rows = wrapper.findAll('[data-testid="channel-instance-row"]')
    const botRow = rows.find(row => row.text().includes('飞书交互机器人'))
    expect(botRow).toBeTruthy()
    expect(botRow!.text()).toContain('交互专用')
    expect(botRow!.find('[data-testid="channel-test-btn"]').exists()).toBe(false)

    await wrapper.find('[data-testid="channel-open-create-btn"]').trigger('click')
    await wrapper.find('[data-testid="channel-name-input"]').setValue('交互助手')
    await wrapper.find('[data-testid="channel-type-select"]').setValue('FEISHU_BOT')
    await wrapper.find('[data-testid="channel-bot-appid-input"]').setValue('cli_interactive')
    await wrapper.find('[data-testid="channel-bot-appsecret-input"]').setValue('secret_12345678')
    await wrapper.find('[data-testid="channel-editor-modal"] form').trigger('submit')
    await flushPromises()
    expect(channelsApi.createNotificationChannel).toHaveBeenCalledWith(
      expect.objectContaining({
        name: '交互助手',
        channel_type: 'FEISHU_BOT',
        app_id: 'cli_interactive',
        is_default: false,
      }),
    )
    wrapper.unmount()

    const selector = mount(ChannelSelector, {
      props: { modelValue: [], mode: 'direct' },
      global: { stubs: routerStub },
    })
    await flushPromises()
    expect(selector.find('[data-testid="channel-opt-ch-feishu-bot"]').exists()).toBe(false)
    expect(selector.find('[data-testid="channel-opt-ch-feishu-dm"]').exists()).toBe(true)
    selector.unmount()
  })
})
