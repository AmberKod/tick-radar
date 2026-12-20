import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import NotificationProgressPanel from '../src/modules/notifications/components/NotificationProgressPanel.vue'
import * as notificationsApi from '../src/modules/notifications/api'
import type {
  NotificationOutbox,
  NotificationOutboxPage,
} from '../src/modules/notifications/types'

vi.mock('../src/modules/notifications/api', () => ({
  getOutboxProgress: vi.fn(),
  getDeliveries: vi.fn(),
  retryOutbox: vi.fn(),
}))

function outbox(overrides: Partial<NotificationOutbox> = {}): NotificationOutbox {
  return {
    id: 'outbox-12345678',
    event_id: 'event-1',
    channel: 'FEISHU_APP',
    channel_id: 'ch-feishu-dm',
    channel_name: '飞书私聊-本人',
    title: '通知投递测试',
    body: '这是一条单渠道测试消息。',
    status: 'PENDING',
    attempts: 0,
    max_attempts: 5,
    next_attempt_at: '2026-12-19T10:00:00Z',
    created_at: '2026-12-19T10:00:00Z',
    sent_at: null,
    last_error: null,
    ...overrides,
  }
}

function pageOf(items: NotificationOutbox[], total = items.length): NotificationOutboxPage {
  return { items, total, page: 1, page_size: 20 }
}

describe('消息发送进度面板', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(notificationsApi.getOutboxProgress).mockResolvedValue(
      pageOf([
        outbox(),
        outbox({
          id: 'outbox-dead',
          channel: 'EMAIL',
          channel_id: 'ch-email',
          channel_name: '复盘邮箱',
          title: '邮件告警',
          status: 'DEAD',
          attempts: 5,
          last_error: 'EMAIL_SMTP_550',
        }),
      ]),
    )
    vi.mocked(notificationsApi.getDeliveries).mockResolvedValue({
      items: [
        {
          id: 'delivery-1',
          outbox_id: 'outbox-dead',
          attempt: 1,
          status: 'FAILED',
          error_code: 'EMAIL_SMTP_550',
          created_at: '2026-12-19T10:00:05Z',
        },
      ],
    })
    vi.mocked(notificationsApi.retryOutbox).mockResolvedValue(outbox({ status: 'PENDING' }))
  })

  it('展示每条消息的状态、尝试次数与错误，并支持展开尝试记录与手动重试', async () => {
    const wrapper = mount(NotificationProgressPanel, { props: { focusId: 'outbox-12345678' } })
    await flushPromises()

    expect(notificationsApi.getOutboxProgress).toHaveBeenCalledWith(1, 20, '', '', expect.anything())
    const rows = wrapper.findAll('[data-testid="progress-row"]')
    expect(rows).toHaveLength(2)
    expect(rows[0]!.classes()).toContain('nc-progress-focus')
    expect(rows[0]!.text()).toContain('通知投递测试')
    expect(rows[0]!.text()).toContain('飞书应用机器人')
    expect(rows[0]!.text()).toContain('飞书私聊-本人')
    expect(rows[0]!.find('[data-testid="progress-status-badge"]').text()).toBe('待投递')
    expect(rows[0]!.find('[data-testid="progress-attempts"]').text()).toContain('0 / 5')
    expect(rows[1]!.find('[data-testid="progress-status-badge"]').text()).toBe('投递终止')
    expect(rows[1]!.find('[data-testid="progress-error"]').text()).toBe('EMAIL_SMTP_550')
    expect(wrapper.find('[data-testid="progress-summary"]').text()).toContain('进行中 1 条')

    // 展开投递终止记录，读取每次投递尝试
    await rows[1]!.find('[data-testid="progress-expand-btn"]').trigger('click')
    await flushPromises()
    expect(notificationsApi.getDeliveries).toHaveBeenCalledWith('outbox-dead')
    const attempts = wrapper.findAll('[data-testid="progress-delivery-item"]')
    expect(attempts).toHaveLength(1)
    expect(attempts[0]!.text()).toContain('第 1 次')
    expect(attempts[0]!.text()).toContain('EMAIL_SMTP_550')

    // 仅失败/终止状态可重试
    expect(rows[0]!.find('[data-testid="progress-retry-btn"]').exists()).toBe(false)
    await rows[1]!.find('[data-testid="progress-retry-btn"]').trigger('click')
    await flushPromises()
    expect(notificationsApi.retryOutbox).toHaveBeenCalledWith('outbox-dead')
    expect(wrapper.text()).toContain('已重新入队「邮件告警」')
    wrapper.unmount()
  })

  it('状态与渠道筛选会回到第一页并携带筛选参数重新查询', async () => {
    const wrapper = mount(NotificationProgressPanel)
    await flushPromises()

    await wrapper.find('[data-testid="progress-status-DEAD"]').trigger('click')
    await flushPromises()
    expect(notificationsApi.getOutboxProgress).toHaveBeenLastCalledWith(
      1,
      20,
      'DEAD',
      '',
      expect.anything(),
    )

    await wrapper.find('[data-testid="progress-channel-filter"]').setValue('EMAIL')
    await flushPromises()
    expect(notificationsApi.getOutboxProgress).toHaveBeenLastCalledWith(
      1,
      20,
      'DEAD',
      'EMAIL',
      expect.anything(),
    )

    vi.mocked(notificationsApi.getOutboxProgress).mockResolvedValue(pageOf([], 0))
    await wrapper.find('[data-testid="progress-refresh-btn"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="progress-empty"]').text()).toContain('当前筛选条件下没有消息记录')
    wrapper.unmount()
  })

  it('每 2 秒静默轮询最新进度，卸载后停止轮询', async () => {
    vi.useFakeTimers()
    try {
      const wrapper = mount(NotificationProgressPanel)
      await vi.advanceTimersByTimeAsync(0)
      expect(notificationsApi.getOutboxProgress).toHaveBeenCalledTimes(1)

      await vi.advanceTimersByTimeAsync(2000)
      expect(notificationsApi.getOutboxProgress).toHaveBeenCalledTimes(2)

      wrapper.unmount()
      await vi.advanceTimersByTimeAsync(4000)
      expect(notificationsApi.getOutboxProgress).toHaveBeenCalledTimes(2)
    } finally {
      vi.useRealTimers()
    }
  })
})
