import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import PortfolioBacktestPanel from '../src/modules/analytics/components/PortfolioBacktestPanel.vue'
import * as analyticsApi from '../src/modules/analytics/api'
import { ApiError } from '../src/shared/api/client'

vi.mock('../src/modules/analytics/api', async importOriginal => {
  const actual = await importOriginal<typeof import('../src/modules/analytics/api')>()
  return { ...actual, runPortfolioBacktest: vi.fn() }
})

const fixture = {
  strategy: 'ma_cross',
  weight_mode: 'signal',
  rebalance: 'monthly',
  adjustment: 'raw',
  currency: 'CNY',
  start_date: '2025-12-01',
  end_date: '2026-11-28',
  trading_days: 240,
  params: {
    strategy: 'ma_cross',
    fast: 5,
    slow: 20,
    rsi_period: null,
    oversold: null,
    overbought: null,
    fee_rate: '0.0003',
    slippage_rate: '0.0005',
    initial_cash: '100000.00000000',
  },
  metrics: {
    total_return_pct: '18.42',
    annualized_return_pct: '12.05',
    max_drawdown_pct: '11.30',
    volatility_pct: '16.70',
    sharpe: '0.72',
    turnover_pct: '84.10',
    cash_weight_avg_pct: '38.20',
    final_equity: '118420.00000000',
    rebalance_count: 12,
    skipped_rebalances: 1,
  },
  benchmark: {
    label: '等权买入持有（不再平衡、不计成本）',
    total_return_pct: '15.10',
    excess_pct: '3.32',
  },
  assets: [
    {
      symbol: 'CN:600519',
      market: 'CN',
      currency: 'CNY',
      target_weight_pct: '30.00',
      bars: 400,
      trade_count: 6,
      contribution_pct: '12.10',
      final_value: '42100.00000000',
      stale_days: 0,
      max_stale_streak: 0,
      blocked_entries: 0,
      blocked_exits: 0,
      lot_unaffordable: 0,
    },
    {
      symbol: 'CN:601318',
      market: 'CN',
      currency: 'CNY',
      target_weight_pct: '30.00',
      bars: 400,
      trade_count: 4,
      contribution_pct: '6.32',
      final_value: '26320.00000000',
      stale_days: 3,
      max_stale_streak: 3,
      blocked_entries: 1,
      blocked_exits: 0,
      lot_unaffordable: 0,
    },
  ],
  equity: [
    { date: '2025-12-01', nav: '100000.00000000', cash: '40000.00000000' },
    { date: '2026-06-01', nav: '109000.00000000', cash: '36000.00000000' },
    { date: '2026-11-28', nav: '118420.00000000', cash: '50000.00000000' },
  ],
  observation_only: true,
  lookahead_guard: '信号取自第 t 根收盘，成交在第 t+1 根开盘，且已计入滑点与手续费',
  warnings: ['回测不构成投资建议，历史表现不代表未来收益。'],
}

beforeEach(() => vi.resetAllMocks())

describe('组合回测面板', () => {
  it('按默认两个标的发起请求并渲染指标、基准与逐标的贡献', async () => {
    vi.mocked(analyticsApi.runPortfolioBacktest).mockResolvedValue(fixture as never)
    const wrapper = mount(PortfolioBacktestPanel)
    await wrapper.find('[data-testid="portfolio-run"]').trigger('click')
    await flushPromises()

    const body = vi.mocked(analyticsApi.runPortfolioBacktest).mock.calls[0][0]
    // 权重必须以小数发出（30% → "0.3"），否则后端会按 30 倍权重拒绝。
    expect(body.symbols).toEqual([
      { symbol: 'CN:600519', weight: '0.3' },
      { symbol: 'CN:601318', weight: '0.3' },
    ])
    expect(body.weight_mode).toBe('signal')
    expect(body.rebalance).toBe('monthly')

    const text = wrapper.text()
    expect(text).toContain('18.42%')
    expect(text).toContain('-11.30%')
    expect(text).toContain('再平衡 12 次')
    expect(text).toContain('跳过 1 个周期')
    expect(text).toContain('等权买入持有')
    expect(text).toContain('3.32%')
    expect(text).toContain('CN:601318')
    expect(text).toContain('6.32%')
    expect(wrapper.find('svg.pb-svg').exists()).toBe(true)
    expect(text).toContain('信号取自第 t 根收盘')
    wrapper.unmount()
  })

  it('权重合计超过 100% 时本地拦截，不发请求', async () => {
    const wrapper = mount(PortfolioBacktestPanel)
    await wrapper.find('[data-testid="portfolio-weight-0"] input').setValue('80')
    await wrapper.find('[data-testid="portfolio-weight-1"] input').setValue('80')
    await flushPromises()

    expect(wrapper.text()).toContain('不能超过 100%')
    await wrapper.find('[data-testid="portfolio-run"]').trigger('click')
    await flushPromises()
    expect(analyticsApi.runPortfolioBacktest).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('只剩两个标的时不允许继续删除', async () => {
    const wrapper = mount(PortfolioBacktestPanel)
    const remove = wrapper.find('[data-testid="portfolio-remove-0"]')
    expect(remove.attributes('disabled')).toBeDefined()

    await wrapper.find('[data-testid="portfolio-add"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="portfolio-symbol-2"]').exists()).toBe(true)

    await wrapper.find('[data-testid="portfolio-remove-0"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="portfolio-symbol-2"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('后端失败时清空旧结果并展示可追踪错误', async () => {
    vi.mocked(analyticsApi.runPortfolioBacktest).mockResolvedValue(fixture as never)
    const wrapper = mount(PortfolioBacktestPanel)
    await wrapper.find('[data-testid="portfolio-run"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('svg.pb-svg').exists()).toBe(true)

    vi.mocked(analyticsApi.runPortfolioBacktest).mockRejectedValue(
      new ApiError(
        '组合内标的币种不一致（CN:600519=CNY、HK:00700=HKD）',
        422,
        'PORTFOLIO_CURRENCY_MISMATCH',
        'req-7',
      ),
    )
    await wrapper.find('[data-testid="portfolio-run"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('组合回测失败')
    expect(wrapper.text()).toContain('币种不一致')
    expect(wrapper.text()).toContain('PORTFOLIO_CURRENCY_MISMATCH')
    expect(wrapper.find('svg.pb-svg').exists()).toBe(false)
    wrapper.unmount()
  })
})
