import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ObservationPanel from '../src/modules/analytics/components/ObservationPanel.vue'
import * as analyticsApi from '../src/modules/analytics/api'
import { ApiError } from '../src/shared/api/client'

vi.mock('../src/modules/analytics/api', async importOriginal => {
  const actual = await importOriginal<typeof import('../src/modules/analytics/api')>()
  return { ...actual, listObservations: vi.fn(), deleteObservation: vi.fn() }
})

const row = (overrides: Record<string, unknown> = {}) => ({
  id: 'obs-1',
  request_id: '00000000-0000-4000-8000-000000000001',
  symbol: 'CN:600519',
  market: 'CN',
  currency: 'CNY',
  strategy: 'ma_cross',
  label: '',
  note: '',
  params: {
    fast: 5,
    slow: 20,
    limit: 250,
    adjustment: 'raw',
    fee_rate: '0.0003',
    slippage_rate: '0.0005',
    initial_cash: '100000.00000000',
  },
  metrics: {
    total_return_pct: '12.34',
    annualized_return_pct: '8.10',
    max_drawdown_pct: '9.87',
    sharpe: '0.91',
    win_rate_pct: '55.56',
    exposure_pct: '61.20',
    trade_count: 9,
    final_equity: '112340.00000000',
  },
  data_source: 'tencent_history_public',
  bars_used: 250,
  from_date: '2025-12-01',
  to_date: '2026-11-28',
  open_position: false,
  created_at: '2026-12-04T06:30:00Z',
  observation_only: true,
  ...overrides,
})

beforeEach(() => vi.resetAllMocks())

describe('策略观察台账面板', () => {
  it('挂载即拉取并渲染参数、区间、收益与数据源', async () => {
    vi.mocked(analyticsApi.listObservations).mockResolvedValue({
      items: [row() as never],
      total: 1,
    })
    const wrapper = mount(ObservationPanel)
    await flushPromises()

    expect(analyticsApi.listObservations).toHaveBeenCalledWith({ symbol: undefined, limit: 100 })
    const text = wrapper.text()
    expect(text).toContain('CN:600519')
    // 没填观察名时用「标的 · 均线窗口」兜底，不留空白行。
    expect(text).toContain('5/20 均线')
    expect(text).toContain('250 根')
    expect(text).toContain('12.34%')
    expect(text).toContain('-9.87%')
    expect(text).toContain('tencent_history_public')
    expect(text).toContain('1 条记录')
    wrapper.unmount()
  })

  it('refreshKey 变化后重新拉取，保存成功无需手动刷新', async () => {
    vi.mocked(analyticsApi.listObservations).mockResolvedValue({ items: [], total: 0 })
    const wrapper = mount(ObservationPanel, { props: { refreshKey: 0 } })
    await flushPromises()
    expect(analyticsApi.listObservations).toHaveBeenCalledTimes(1)

    await wrapper.setProps({ refreshKey: 1 })
    await flushPromises()
    expect(analyticsApi.listObservations).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('删除必须二次确认，确认后才调接口并重新拉取', async () => {
    vi.mocked(analyticsApi.listObservations).mockResolvedValue({
      items: [row() as never],
      total: 1,
    })
    vi.mocked(analyticsApi.deleteObservation).mockResolvedValue(undefined as never)
    const wrapper = mount(ObservationPanel)
    await flushPromises()

    await wrapper.find('[data-testid="observation-delete-obs-1"]').trigger('click')
    await flushPromises()
    expect(analyticsApi.deleteObservation).not.toHaveBeenCalled()

    await wrapper.find('[data-testid="observation-confirm-obs-1"]').trigger('click')
    await flushPromises()
    expect(analyticsApi.deleteObservation).toHaveBeenCalledWith('obs-1')
    expect(analyticsApi.listObservations).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('没有记录时给出空态说明而不是空表', async () => {
    vi.mocked(analyticsApi.listObservations).mockResolvedValue({ items: [], total: 0 })
    const wrapper = mount(ObservationPanel)
    await flushPromises()

    expect(wrapper.text()).toContain('还没有观察记录')
    expect(wrapper.find('table').exists()).toBe(false)
    wrapper.unmount()
  })

  it('接口失败时展示可追踪错误，不显示旧数据', async () => {
    vi.mocked(analyticsApi.listObservations).mockRejectedValue(
      new ApiError('鉴权失败', 401, 'UNAUTHORIZED', 'req-77'),
    )
    const wrapper = mount(ObservationPanel)
    await flushPromises()

    expect(wrapper.text()).toContain('台账加载失败')
    expect(wrapper.text()).toContain('req-77')
    expect(wrapper.find('table').exists()).toBe(false)
    wrapper.unmount()
  })

  it('不同策略的记录按各自参数展示，能并排对照', async () => {
    vi.mocked(analyticsApi.listObservations).mockResolvedValue({
      items: [
        row({ id: 'obs-rsi', strategy: 'rsi_reversal', label: 'RSI 观察', params: {
          strategy: 'rsi_reversal',
          fast: 5,
          slow: 20,
          rsi_period: 14,
          oversold: '30.00',
          overbought: '70.00',
          limit: 250,
          adjustment: 'raw',
          fee_rate: '0.0003',
          slippage_rate: '0.0005',
          initial_cash: '100000.00000000',
        } }) as never,
        row() as never,
      ],
      total: 2,
    })
    const wrapper = mount(ObservationPanel)
    await flushPromises()

    const text = wrapper.text()
    expect(text).toContain('RSI 反转')
    expect(text).toContain('RSI(14) 30.00/70.00')
    expect(text).toContain('均线交叉')
    expect(text).toContain('5/20 均线')
    wrapper.unmount()
  })
})
