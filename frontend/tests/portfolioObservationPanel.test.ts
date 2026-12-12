import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import PortfolioObservationPanel from '../src/modules/analytics/components/PortfolioObservationPanel.vue'
import * as analyticsApi from '../src/modules/analytics/api'
import { ApiError } from '../src/shared/api/client'

vi.mock('../src/modules/analytics/api', async importOriginal => {
  const actual = await importOriginal<typeof import('../src/modules/analytics/api')>()
  return {
    ...actual,
    listPortfolioObservations: vi.fn(),
    deletePortfolioObservation: vi.fn(),
  }
})

const baseMetrics = {
  total_return_pct: '18.42',
  annualized_return_pct: '12.05',
  max_drawdown_pct: '11.30',
  volatility_pct: '16.70',
  sharpe: '0.72',
  turnover_pct: '84.10',
  cash_weight_avg_pct: '38.20',
  final_equity: '118420.00000000',
  rebalance_count: 12,
  skipped_rebalances: 0,
}

function row(overrides: Record<string, unknown> = {}) {
  return {
    id: 'pfo-1',
    request_id: '00000000-0000-4000-8000-000000000001',
    label: '等权双标的',
    note: '',
    strategy: 'ma_cross',
    weight_mode: 'signal',
    rebalance: 'monthly',
    adjustment: 'raw',
    currency: 'CNY',
    legs: [
      { symbol: 'CN:600519', weight: '0.3', strategy: 'ma_cross' },
      { symbol: 'CN:601318', weight: '0.3', strategy: 'ma_cross' },
    ],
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
      limit: 400,
      adjustment: 'raw',
      weight_mode: 'signal',
      rebalance: 'monthly',
    },
    metrics: baseMetrics,
    benchmark: {
      label: '等权买入持有（不再平衡、不计成本）',
      total_return_pct: '15.10',
      excess_pct: '3.32',
    },
    assets: [
      { symbol: 'CN:600519', strategy: 'ma_cross' },
      { symbol: 'CN:601318', strategy: 'ma_cross' },
    ],
    from_date: '2025-12-01',
    to_date: '2026-11-28',
    trading_days: 240,
    created_at: '2026-12-10T15:20:00Z',
    observation_only: true,
    ...overrides,
  }
}

beforeEach(() => vi.resetAllMocks())

describe('组合观察台账', () => {
  it('渲染配置、权重、口径与指标，可直接并排对照', async () => {
    vi.mocked(analyticsApi.listPortfolioObservations).mockResolvedValue({
      items: [
        row(),
        row({
          id: 'pfo-2',
          label: '',
          rebalance: 'quarterly',
          weight_mode: 'static',
          metrics: { ...baseMetrics, total_return_pct: '-4.20', turnover_pct: '12.00' },
          benchmark: { label: '等权买入持有', total_return_pct: '-1.18', excess_pct: '-3.02' },
        }),
      ],
      total: 2,
    } as never)

    const wrapper = mount(PortfolioObservationPanel)
    await flushPromises()

    const text = wrapper.text()
    expect(text).toContain('2 条记录')
    expect(text).toContain('等权双标的')
    // 无观察名时用策略 + 配置兜底，不能让两行看起来一模一样。
    expect(text).toContain('均线交叉')
    expect(text).toContain('CN:600519 30% / CN:601318 30%')
    expect(text).toContain('18.42%')
    expect(text).toContain('3.32%')
    expect(text).toContain('-4.20%')
    expect(text).toContain('每月')
    expect(text).toContain('每季度')
    expect(wrapper.find('[data-testid="portfolio-observation-row-pfo-2"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('异构组合按标的标出各自的策略，口径栏不冒充单一策略', async () => {
    vi.mocked(analyticsApi.listPortfolioObservations).mockResolvedValue({
      items: [
        row({
          id: 'pfo-3',
          label: '',
          legs: [
            { symbol: 'CN:600519', weight: '0.3', strategy: 'ma_cross' },
            { symbol: 'CN:601318', weight: '0.3', strategy: 'rsi_reversal' },
          ],
          assets: [
            { symbol: 'CN:600519', strategy: 'ma_cross' },
            { symbol: 'CN:601318', strategy: 'rsi_reversal' },
          ],
        }),
      ],
      total: 1,
    } as never)

    const wrapper = mount(PortfolioObservationPanel)
    await flushPromises()

    const text = wrapper.text()
    // 口径栏列出实际用到的两种策略，而不是只显示记录级默认策略。
    expect(text).toContain('均线交叉 + RSI 反转')
    // 单独指定策略的标的必须被标出来，否则看不出这是异构组合。
    expect(text).toContain('CN:601318 30%（RSI 反转）')
    wrapper.unmount()
  })

  it('空台账给出明确引导而不是空白表格', async () => {
    vi.mocked(analyticsApi.listPortfolioObservations).mockResolvedValue({
      items: [],
      total: 0,
    } as never)
    const wrapper = mount(PortfolioObservationPanel)
    await flushPromises()

    expect(wrapper.text()).toContain('暂无组合观察记录')
    expect(wrapper.text()).toContain('保存为观察')
    expect(wrapper.find('table').exists()).toBe(false)
    wrapper.unmount()
  })

  it('加载失败时清空列表并展示可追踪错误', async () => {
    vi.mocked(analyticsApi.listPortfolioObservations).mockRejectedValue(
      new ApiError('数据库不可用', 503, 'DB_UNAVAILABLE', 'req-21'),
    )
    const wrapper = mount(PortfolioObservationPanel)
    await flushPromises()

    expect(wrapper.text()).toContain('台账加载失败')
    expect(wrapper.text()).toContain('DB_UNAVAILABLE')
    expect(wrapper.text()).toContain('暂无组合观察记录')
    wrapper.unmount()
  })

  it('删除需要二次确认，确认后重新拉取列表', async () => {
    vi.mocked(analyticsApi.listPortfolioObservations).mockResolvedValue({
      items: [row()],
      total: 1,
    } as never)
    vi.mocked(analyticsApi.deletePortfolioObservation).mockResolvedValue(undefined as never)

    const wrapper = mount(PortfolioObservationPanel)
    await flushPromises()

    await wrapper.find('[data-testid="portfolio-observation-delete-pfo-1"]').trigger('click')
    await flushPromises()
    // 第一次点击只是进入确认态，不能直接删。
    expect(analyticsApi.deletePortfolioObservation).not.toHaveBeenCalled()

    await wrapper.find('[data-testid="portfolio-observation-confirm-pfo-1"]').trigger('click')
    await flushPromises()

    expect(analyticsApi.deletePortfolioObservation).toHaveBeenCalledWith('pfo-1')
    expect(vi.mocked(analyticsApi.listPortfolioObservations).mock.calls.length).toBeGreaterThan(1)
    wrapper.unmount()
  })
})
