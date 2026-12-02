import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import BacktestPanel from '../src/modules/analytics/components/BacktestPanel.vue'
import * as analyticsApi from '../src/modules/analytics/api'
import { ApiError } from '../src/shared/api/client'

vi.mock('../src/modules/analytics/api', async importOriginal => {
  const actual = await importOriginal<typeof import('../src/modules/analytics/api')>()
  return { ...actual, runBacktest: vi.fn() }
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
})
