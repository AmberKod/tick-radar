import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { NSelect } from 'naive-ui'
import PortfolioBacktestPanel from '../src/modules/analytics/components/PortfolioBacktestPanel.vue'
import * as analyticsApi from '../src/modules/analytics/api'
import { ApiError } from '../src/shared/api/client'

vi.mock('../src/modules/analytics/api', async importOriginal => {
  const actual = await importOriginal<typeof import('../src/modules/analytics/api')>()
  return {
    ...actual,
    runPortfolioBacktest: vi.fn(),
    runPortfolioGrid: vi.fn(),
    savePortfolioObservation: vi.fn(),
  }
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
      strategy: 'ma_cross',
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
      strategy: 'ma_cross',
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

const gridFixture = {
  strategy: 'ma_cross',
  weight_mode: 'signal',
  rebalance: 'monthly',
  adjustment: 'raw',
  currency: 'CNY',
  from_date: '2024-12-02',
  to_date: '2026-11-28',
  trading_days: 240,
  split: {
    ratio_pct: '70.00',
    in_sample_bars: 168,
    out_sample_bars: 72,
    in_sample_from: '2024-12-02',
    in_sample_to: '2026-06-01',
    out_sample_from: '2026-06-02',
    out_sample_to: '2026-11-28',
  },
  grid: {
    combinations: 12,
    rejected: 1,
    rejected_reasons: ['快线窗口必须小于慢线窗口'],
    evaluated: 11,
    rank_by: 'total_return',
    top_n: 5,
    strategies: ['ma_cross'],
  },
  benchmark: {
    in_sample_return_pct: '22.00',
    out_sample_return_pct: '4.10',
    note: '等权买入持有：区间起点等权建仓、区间末收盘卖出，不再平衡、不计成本。',
  },
  best: {
    rank: 1,
    params: { strategy: 'ma_cross', fast: 5, slow: 20, rsi_period: null, oversold: null, overbought: null },
    in_sample: fixture.metrics,
    out_sample: { ...fixture.metrics, total_return_pct: '6.20' },
    return_decay_pct: '12.22',
    out_sample_excess_pct: '2.10',
  },
  candidates: [
    {
      rank: 1,
      params: { strategy: 'ma_cross', fast: 5, slow: 20, rsi_period: null, oversold: null, overbought: null },
      in_sample: fixture.metrics,
      out_sample: { ...fixture.metrics, total_return_pct: '6.20' },
      return_decay_pct: '12.22',
      out_sample_excess_pct: '2.10',
    },
    {
      rank: 2,
      params: { strategy: 'ma_cross', fast: 10, slow: 60, rsi_period: null, oversold: null, overbought: null },
      in_sample: { ...fixture.metrics, total_return_pct: '15.00' },
      out_sample: { ...fixture.metrics, total_return_pct: '-3.40' },
      return_decay_pct: '18.40',
      out_sample_excess_pct: '-7.50',
    },
  ],
  best_out_sample_assets: fixture.assets,
  verdict: 'positive',
  observation_only: true,
  lookahead_guard: '信号取自第 t 根收盘，成交在第 t+1 根开盘',
  warnings: ['样本内共评估 11 组参数，排序只使用样本内指标；样本外段未参与选参。'],
}

// Naive UI 的下拉不是原生 select，直接改 DOM 不会触发 v-model；
// 按 data-testid 找到组件实例、发 update:value 才是它真实的受控路径。
function selectByTestId(wrapper: VueWrapper, testId: string) {
  const found = wrapper
    .findAllComponents(NSelect)
    .find(item => item.attributes('data-testid') === testId)
  if (!found) throw new Error(`未找到下拉：${testId}`)
  return found
}

describe('组合回测面板', () => {
  it('按默认两个标的发起请求并渲染指标、基准与逐标的贡献', async () => {
    vi.mocked(analyticsApi.runPortfolioBacktest).mockResolvedValue(fixture as never)
    const wrapper = mount(PortfolioBacktestPanel)
    await wrapper.find('[data-testid="portfolio-run"]').trigger('click')
    await flushPromises()

    const body = vi.mocked(analyticsApi.runPortfolioBacktest).mock.calls[0][0]
    // 权重必须以小数发出（30% → "0.3"），否则后端会按 30 倍权重拒绝。
    expect(body.symbols).toEqual([
      { symbol: 'CN:600519', weight: '0.3', strategy: null },
      { symbol: 'CN:601318', weight: '0.3', strategy: null },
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

  it('跑出结果后可保存为观察，请求复用本次运行口径并带幂等键', async () => {
    vi.mocked(analyticsApi.runPortfolioBacktest).mockResolvedValue(fixture as never)
    vi.mocked(analyticsApi.savePortfolioObservation).mockResolvedValue({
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
      params: { ...fixture.params, limit: 400, adjustment: 'raw', weight_mode: 'signal', rebalance: 'monthly' },
      metrics: fixture.metrics,
      benchmark: fixture.benchmark,
      assets: fixture.assets,
      from_date: fixture.start_date,
      to_date: fixture.end_date,
      trading_days: fixture.trading_days,
      created_at: '2026-12-10T15:20:00Z',
      observation_only: true,
    } as never)

    const wrapper = mount(PortfolioBacktestPanel)
    await wrapper.find('[data-testid="portfolio-run"]').trigger('click')
    await flushPromises()

    await wrapper.find('[data-testid="portfolio-label"] input').setValue('等权双标的')
    await wrapper.find('[data-testid="portfolio-save"]').trigger('click')
    await flushPromises()

    const body = vi.mocked(analyticsApi.savePortfolioObservation).mock.calls[0][0]
    expect(body.symbols).toEqual([
      { symbol: 'CN:600519', weight: '0.3', strategy: null },
      { symbol: 'CN:601318', weight: '0.3', strategy: null },
    ])
    expect(body.rebalance).toBe('monthly')
    expect(body.limit).toBe(400)
    expect(body.label).toBe('等权双标的')
    // 幂等键必须是合法 UUID，否则后端 422。
    expect(body.request_id).toMatch(
      /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/,
    )
    expect(wrapper.text()).toContain('已保存组合观察')
    expect(wrapper.emitted('saved')).toHaveLength(1)
    wrapper.unmount()
  })

  it('改了权重但没重跑时，保存的仍是上次运行口径并明确提示', async () => {
    vi.mocked(analyticsApi.runPortfolioBacktest).mockResolvedValue(fixture as never)
    vi.mocked(analyticsApi.savePortfolioObservation).mockResolvedValue({ id: 'pfo-2' } as never)

    const wrapper = mount(PortfolioBacktestPanel)
    await wrapper.find('[data-testid="portfolio-run"]').trigger('click')
    await flushPromises()

    await wrapper.find('[data-testid="portfolio-weight-0"] input').setValue('45')
    await flushPromises()
    expect(wrapper.text()).toContain('参数已改动')

    await wrapper.find('[data-testid="portfolio-save"]').trigger('click')
    await flushPromises()

    // 表单已改成 45%，但屏幕上的结果是 30% 跑出来的，保存必须是 30%。
    expect(vi.mocked(analyticsApi.savePortfolioObservation).mock.calls[0][0].symbols[0].weight).toBe(
      '0.3',
    )
    wrapper.unmount()
  })

  it('保存失败时展示服务端原因，不谎报成功', async () => {
    vi.mocked(analyticsApi.runPortfolioBacktest).mockResolvedValue(fixture as never)
    vi.mocked(analyticsApi.savePortfolioObservation).mockRejectedValue(
      new ApiError('历史日线不可用', 422, 'HISTORY_UNAVAILABLE', 'req-13'),
    )

    const wrapper = mount(PortfolioBacktestPanel)
    await wrapper.find('[data-testid="portfolio-run"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-testid="portfolio-save"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('保存失败')
    expect(wrapper.text()).toContain('历史日线不可用')
    expect(wrapper.text()).not.toContain('已保存组合观察')
    expect(wrapper.emitted('saved')).toBeUndefined()
    wrapper.unmount()
  })

  it('逐标的策略随请求下发，未指定时发 null 表示跟随默认', async () => {
    vi.mocked(analyticsApi.runPortfolioBacktest).mockResolvedValue(fixture as never)
    const wrapper = mount(PortfolioBacktestPanel)

    selectByTestId(wrapper, 'portfolio-leg-strategy-1').vm.$emit('update:value', 'rsi_reversal')
    await flushPromises()

    // 默认策略是均线，但组合里真的会跑 RSI：RSI 参数区必须出现，且给出异构提示。
    expect(wrapper.find('[data-testid="portfolio-rsi-period"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="portfolio-mixed-hint"]').exists()).toBe(true)

    await wrapper.find('[data-testid="portfolio-run"]').trigger('click')
    await flushPromises()

    const body = vi.mocked(analyticsApi.runPortfolioBacktest).mock.calls[0][0]
    expect(body.symbols).toEqual([
      { symbol: 'CN:600519', weight: '0.3', strategy: null },
      { symbol: 'CN:601318', weight: '0.3', strategy: 'rsi_reversal' },
    ])
    wrapper.unmount()
  })

  it('逐标的策略不同时，结果表按标的显示各自策略', async () => {
    const mixed = {
      ...fixture,
      assets: [fixture.assets[0], { ...fixture.assets[1], strategy: 'rsi_reversal' }],
    }
    vi.mocked(analyticsApi.runPortfolioBacktest).mockResolvedValue(mixed as never)

    const wrapper = mount(PortfolioBacktestPanel)
    await wrapper.find('[data-testid="portfolio-run"]').trigger('click')
    await flushPromises()

    const rows = wrapper.findAll('.pb-table tbody tr')
    expect(rows[0].text()).toContain('均线交叉')
    expect(rows[0].text()).not.toContain('单独指定')
    expect(rows[1].text()).toContain('RSI 反转')
    expect(rows[1].text()).toContain('单独指定')
    wrapper.unmount()
  })

  it('切换默认策略时参数区跟着换，未用到的策略参数不参与校验', async () => {
    vi.mocked(analyticsApi.runPortfolioBacktest).mockResolvedValue(fixture as never)
    const wrapper = mount(PortfolioBacktestPanel)

    expect(wrapper.find('[data-testid="portfolio-fast"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="portfolio-rsi-period"]').exists()).toBe(false)

    selectByTestId(wrapper, 'portfolio-strategy').vm.$emit('update:value', 'rsi_reversal')
    await flushPromises()

    expect(wrapper.find('[data-testid="portfolio-fast"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="portfolio-rsi-period"]').exists()).toBe(true)

    await wrapper.find('[data-testid="portfolio-run"]').trigger('click')
    await flushPromises()
    const body = vi.mocked(analyticsApi.runPortfolioBacktest).mock.calls[0][0]
    expect(body.strategy).toBe('rsi_reversal')
    wrapper.unmount()
  })

  it('样本外验证按当前标的与权重发起请求，并展示最优参数、判定与逐标的贡献', async () => {
    vi.mocked(analyticsApi.runPortfolioGrid).mockResolvedValue(gridFixture as never)
    const wrapper = mount(PortfolioBacktestPanel)

    await wrapper.find('[data-testid="portfolio-grid-run"]').trigger('click')
    await flushPromises()

    const body = vi.mocked(analyticsApi.runPortfolioGrid).mock.calls[0][0]
    expect(body.symbols).toEqual([
      { symbol: 'CN:600519', weight: '0.3', strategy: null },
      { symbol: 'CN:601318', weight: '0.3', strategy: null },
    ])
    expect(body.split_ratio).toBe('0.70')
    expect(body.fast_values).toEqual([3, 5, 10, 20])
    expect(body.slow_values).toEqual([20, 30, 60])
    expect(body.rank_by).toBe('total_return')
    expect(body.top_n).toBe(5)

    const text = wrapper.text()
    expect(text).toContain('样本内 2024-12-02 → 2026-06-01')
    expect(text).toContain('样本外 2026-06-02 → 2026-11-28')
    expect(text).toContain('最优参数 MA 5/20')
    expect(text).toContain('样本外为正且跑赢等权基准')
    // 样本外逐标的贡献：用来判断是不是靠某一个标的撑起来的。
    expect(wrapper.find('[data-testid="portfolio-grid-contrib"]').text()).toContain('CN:601318')
    expect(wrapper.findAll('.pb-grid .pb-table tbody tr')).toHaveLength(2)
    wrapper.unmount()
  })

  it('候选值相乘超过上限时本地拦截，不发请求', async () => {
    const wrapper = mount(PortfolioBacktestPanel)
    const fifteen = '1,2,3,4,5,6,7,8,9,10,11,12,13,14,15'
    const ten = '1,2,3,4,5,6,7,8,9,10'
    await wrapper.find('[data-testid="portfolio-grid-fast"] input').setValue(fifteen)
    await wrapper.find('[data-testid="portfolio-grid-slow"] input').setValue(ten)
    await flushPromises()

    // 15 × 10 = 150 > 120：按钮直接禁用，并说明原因。
    expect(wrapper.find('[data-testid="portfolio-grid-combos"]').text()).toContain('请减少候选值')
    expect(
      wrapper.find('[data-testid="portfolio-grid-run"]').attributes('disabled'),
    ).toBeDefined()
    expect(analyticsApi.runPortfolioGrid).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('样本外验证失败时展示服务端原因，不保留旧结果', async () => {
    vi.mocked(analyticsApi.runPortfolioGrid).mockRejectedValue(
      new ApiError(
        '样本内段只有 50 个共同可交易日，无法覆盖该网格最长的指标预热（62 根）',
        422,
        'PORTFOLIO_GRID_SAMPLE_INSUFFICIENT',
        'req-31',
      ),
    )
    const wrapper = mount(PortfolioBacktestPanel)
    await wrapper.find('[data-testid="portfolio-grid-run"]').trigger('click')
    await flushPromises()

    const text = wrapper.text()
    expect(text).toContain('样本外验证失败')
    expect(text).toContain('指标预热')
    expect(text).toContain('PORTFOLIO_GRID_SAMPLE_INSUFFICIENT')
    expect(wrapper.find('[data-testid="portfolio-grid-verdict"]').exists()).toBe(false)
    wrapper.unmount()
  })
})
