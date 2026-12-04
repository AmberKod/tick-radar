import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { NSelect } from 'naive-ui'
import BacktestPanel from '../src/modules/analytics/components/BacktestPanel.vue'
import * as analyticsApi from '../src/modules/analytics/api'
import { ApiError } from '../src/shared/api/client'

vi.mock('../src/modules/analytics/api', async importOriginal => {
  const actual = await importOriginal<typeof import('../src/modules/analytics/api')>()
  return { ...actual, runBacktest: vi.fn(), saveObservation: vi.fn() }
})

const fixture = {
  symbol: 'CN:600519',
  market: 'CN',
  currency: 'CNY',
  adjustment: 'raw',
  data_source: 'tencent_history_public',
  bars_used: 250,
  from_date: '2025-12-01',
  to_date: '2026-11-28',
  params: { fast: 5, slow: 20, fee_rate: '0.0003', slippage_rate: '0.0005', initial_cash: '100000.00000000' },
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
  open_position: false,
  trades: [
    {
      entry_date: '2026-01-05',
      exit_date: '2026-01-20',
      entry_price: '1500.00000000',
      exit_price: '1620.00000000',
      return_pct: '7.94',
      holding_bars: 11,
    },
  ],
  equity: [
    { date: '2026-01-02', equity: '100000.00000000' },
    { date: '2026-06-01', equity: '106000.00000000' },
    { date: '2026-11-28', equity: '112340.00000000' },
  ],
  observation_only: true,
  lookahead_guard: '信号取自第 t 根收盘，成交在第 t+1 根开盘，且已计入滑点与手续费',
  warnings: ['回测不构成投资建议，历史表现不代表未来收益。'],
}

beforeEach(() => vi.resetAllMocks())

describe('历史回测面板', () => {
  it('按默认参数发起回测并渲染指标、净值曲线与逐笔交易', async () => {
    vi.mocked(analyticsApi.runBacktest).mockResolvedValue(fixture as never)
    const wrapper = mount(BacktestPanel)
    await wrapper.find('[data-testid="backtest-run"]').trigger('click')
    await flushPromises()

    expect(analyticsApi.runBacktest).toHaveBeenCalledWith(
      expect.objectContaining({ symbol: 'CN:600519', fast: 5, slow: 20, adjustment: 'raw' }),
    )
    const text = wrapper.text()
    expect(text).toContain('12.34%')
    expect(text).toContain('-9.87%')
    expect(text).toContain('交易 9 次')
    expect(text).toContain('胜率 55.56%')
    expect(wrapper.find('svg.bt-svg').exists()).toBe(true)
    expect(text).toContain('2026-01-20')
    expect(text).toContain('信号取自第 t 根收盘')
    wrapper.unmount()
  })

  it('参数非法时本地拦截，不发请求', async () => {
    const wrapper = mount(BacktestPanel)
    await wrapper.find('[data-testid="backtest-fast"] input').setValue('20')
    await wrapper.find('[data-testid="backtest-slow"] input').setValue('5')
    await flushPromises()

    expect(wrapper.text()).toContain('快线窗口必须小于慢线窗口')
    await wrapper.find('[data-testid="backtest-run"]').trigger('click')
    await flushPromises()
    expect(analyticsApi.runBacktest).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('后端失败时清空旧结果并展示可追踪错误', async () => {
    vi.mocked(analyticsApi.runBacktest).mockRejectedValue(
      new ApiError('样本不足：至少需要 22 根日线', 422, 'BACKTEST_PARAMS_INVALID', 'req-9'),
    )
    const wrapper = mount(BacktestPanel)
    await wrapper.find('[data-testid="backtest-run"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('回测失败')
    expect(wrapper.text()).toContain('样本不足')
    expect(wrapper.find('svg.bt-svg').exists()).toBe(false)
    wrapper.unmount()
  })

  it('跑出结果后可保存为观察，请求带上幂等键与参数快照', async () => {
    vi.mocked(analyticsApi.runBacktest).mockResolvedValue(fixture as never)
    vi.mocked(analyticsApi.saveObservation).mockResolvedValue({
      id: 'obs-1',
      request_id: '00000000-0000-4000-8000-000000000001',
      symbol: 'CN:600519',
      market: 'CN',
      currency: 'CNY',
      strategy: 'ma_cross',
      label: '茅台快慢线',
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
      metrics: fixture.metrics,
      data_source: 'tencent_history_public',
      bars_used: 250,
      from_date: '2025-12-01',
      to_date: '2026-11-28',
      open_position: false,
      created_at: '2026-12-04T06:30:00Z',
      observation_only: true,
    } as never)

    const wrapper = mount(BacktestPanel)
    await wrapper.find('[data-testid="backtest-run"]').trigger('click')
    await flushPromises()

    await wrapper.find('[data-testid="backtest-label"] input').setValue('茅台快慢线')
    await wrapper.find('[data-testid="backtest-save"]').trigger('click')
    await flushPromises()

    const body = vi.mocked(analyticsApi.saveObservation).mock.calls[0][0]
    expect(body.symbol).toBe('CN:600519')
    expect(body.limit).toBe(250)
    expect(body.label).toBe('茅台快慢线')
    // 幂等键必须是合法 UUID，否则后端 422。
    expect(body.request_id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/)
    expect(wrapper.text()).toContain('已保存观察')
    expect(wrapper.emitted('saved')).toHaveLength(1)
    wrapper.unmount()
  })

  it('保存失败时展示服务端原因，不谎报成功', async () => {
    vi.mocked(analyticsApi.runBacktest).mockResolvedValue(fixture as never)
    vi.mocked(analyticsApi.saveObservation).mockRejectedValue(
      new ApiError('历史日线不可用', 422, 'HISTORY_UNAVAILABLE', 'req-12'),
    )

    const wrapper = mount(BacktestPanel)
    await wrapper.find('[data-testid="backtest-run"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-testid="backtest-save"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('保存失败')
    expect(wrapper.text()).toContain('历史日线不可用')
    expect(wrapper.text()).not.toContain('已保存观察')
    expect(wrapper.emitted('saved')).toBeUndefined()
    wrapper.unmount()
  })

  it('改了参数但没重跑时，保存的仍是上次运行口径并明确提示', async () => {
    vi.mocked(analyticsApi.runBacktest).mockResolvedValue(fixture as never)
    vi.mocked(analyticsApi.saveObservation).mockResolvedValue({
      ...fixture,
      id: 'obs-2',
      request_id: '00000000-0000-4000-8000-000000000002',
      strategy: 'ma_cross',
      label: '',
      note: '',
      created_at: '2026-12-04T06:40:00Z',
    } as never)

    const wrapper = mount(BacktestPanel)
    await wrapper.find('[data-testid="backtest-run"]').trigger('click')
    await flushPromises()

    await wrapper.find('[data-testid="backtest-fast"] input').setValue('10')
    await flushPromises()
    expect(wrapper.text()).toContain('参数已改动')

    await wrapper.find('[data-testid="backtest-save"]').trigger('click')
    await flushPromises()

    // 表单已改成 10，但屏幕上的结果是 5 跑出来的，保存必须是 5。
    expect(vi.mocked(analyticsApi.saveObservation).mock.calls[0][0].fast).toBe(5)
    wrapper.unmount()
  })

  it('切到 RSI 策略后表单换成 RSI 参数，并按其发起回测', async () => {
    vi.mocked(analyticsApi.runBacktest).mockResolvedValue({
      ...fixture,
      strategy: 'rsi_reversal',
      params: {
        ...fixture.params,
        strategy: 'rsi_reversal',
        rsi_period: 14,
        oversold: '30.00',
        overbought: '70.00',
      },
    } as never)

    const wrapper = mount(BacktestPanel)
    // 均线参数在 RSI 下不应出现，避免用户以为它们还生效。
    expect(wrapper.find('[data-testid="backtest-fast"]').exists()).toBe(true)

    // 直接驱动 v-model，避免依赖下拉层的 DOM 结构（naive-ui 走 teleport）。
    wrapper.findComponent(NSelect).vm.$emit('update:value', 'rsi_reversal')
    await flushPromises()

    expect(wrapper.find('[data-testid="backtest-fast"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="backtest-rsi-period"]').exists()).toBe(true)

    await wrapper.find('[data-testid="backtest-run"]').trigger('click')
    await flushPromises()

    const body = vi.mocked(analyticsApi.runBacktest).mock.calls.at(-1)?.[0]
    expect(body?.strategy).toBe('rsi_reversal')
    expect(body?.rsi_period).toBe(14)
    expect(body?.oversold).toBe('30')
    expect(body?.overbought).toBe('70')
    expect(wrapper.text()).toContain('RSI 超卖反转')
    wrapper.unmount()
  })

  it('RSI 阈值填反时本地拦截，不发请求', async () => {
    const wrapper = mount(BacktestPanel)
    wrapper.findComponent(NSelect).vm.$emit('update:value', 'rsi_reversal')
    await flushPromises()

    await wrapper.find('[data-testid="backtest-oversold"] input').setValue('80')
    await wrapper.find('[data-testid="backtest-overbought"] input').setValue('20')
    await flushPromises()

    expect(wrapper.text()).toContain('超卖阈值必须小于超买阈值')
    await wrapper.find('[data-testid="backtest-run"]').trigger('click')
    await flushPromises()
    expect(analyticsApi.runBacktest).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
