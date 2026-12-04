import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { NSelect } from 'naive-ui'
import GridPanel from '../src/modules/analytics/components/GridPanel.vue'
import * as analyticsApi from '../src/modules/analytics/api'
import { ApiError } from '../src/shared/api/client'

vi.mock('../src/modules/analytics/api', async importOriginal => {
  const actual = await importOriginal<typeof import('../src/modules/analytics/api')>()
  return { ...actual, runBacktestGrid: vi.fn() }
})

const metrics = (total: string, sharpe: string, trades: number) => ({
  total_return_pct: total,
  annualized_return_pct: '8.10',
  max_drawdown_pct: '9.87',
  sharpe,
  win_rate_pct: '55.56',
  exposure_pct: '61.20',
  trade_count: trades,
  final_equity: '112340.00000000',
})

const fixture = {
  strategy: 'ma_cross',
  symbol: 'CN:600519',
  market: 'CN',
  currency: 'CNY',
  adjustment: 'raw',
  data_source: 'tencent_history_public',
  bars_used: 400,
  from_date: '2025-04-01',
  to_date: '2026-11-28',
  split: {
    ratio_pct: '70.00',
    in_sample_bars: 280,
    out_sample_bars: 120,
    in_sample_from: '2025-04-01',
    in_sample_to: '2026-06-10',
    out_sample_from: '2026-06-11',
    out_sample_to: '2026-11-28',
  },
  grid: {
    combinations: 12,
    rejected: 0,
    rejected_reasons: [],
    evaluated: 12,
    rank_by: 'total_return',
    top_n: 10,
  },
  benchmark: {
    in_sample_return_pct: '18.40',
    out_sample_return_pct: '-6.20',
    note: '买入持有基准：区间起点开盘买入、区间末收盘卖出，不计手续费与滑点。',
  },
  best: {
    rank: 1,
    params: { strategy: 'ma_cross', fast: 10, slow: 20, rsi_period: null, oversold: null, overbought: null },
    in_sample: metrics('42.10', '1.42', 8),
    out_sample: metrics('-3.50', '-0.31', 3),
    return_decay_pct: '45.60',
    out_sample_excess_pct: '2.70',
  },
  candidates: [
    {
      rank: 1,
      params: { strategy: 'ma_cross', fast: 10, slow: 20, rsi_period: null, oversold: null, overbought: null },
      in_sample: metrics('42.10', '1.42', 8),
      out_sample: metrics('-3.50', '-0.31', 3),
      return_decay_pct: '45.60',
      out_sample_excess_pct: '2.70',
    },
    {
      rank: 2,
      params: { strategy: 'ma_cross', fast: 5, slow: 20, rsi_period: null, oversold: null, overbought: null },
      in_sample: metrics('31.00', '1.10', 12),
      out_sample: metrics('4.20', '0.40', 5),
      return_decay_pct: '26.80',
      out_sample_excess_pct: '10.40',
    },
  ],
  verdict: 'negative',
  observation_only: true,
  lookahead_guard: '信号取自第 t 根收盘，成交在第 t+1 根开盘，且已计入滑点与手续费',
  warnings: ['网格寻优不落库；需要留档请把选定参数另存为策略观察记录。'],
}

beforeEach(() => vi.resetAllMocks())

describe('参数网格寻优面板', () => {
  it('按默认网格发起请求，并把样本内与样本外并列展示', async () => {
    vi.mocked(analyticsApi.runBacktestGrid).mockResolvedValue(fixture as never)
    const wrapper = mount(GridPanel)
    await wrapper.find('[data-testid="grid-run"]').trigger('click')
    await flushPromises()

    const body = vi.mocked(analyticsApi.runBacktestGrid).mock.calls[0][0]
    expect(body.symbol).toBe('CN:600519')
    expect(body.fast_values).toEqual([3, 5, 10, 20])
    expect(body.slow_values).toEqual([20, 30, 60])
    expect(body.split_ratio).toBe('0.7')
    expect(body.rank_by).toBe('total_return')

    const text = wrapper.text()
    expect(text).toContain('10/20 均线')
    expect(text).toContain('42.10%')
    expect(text).toContain('-3.50%')
    expect(text).toContain('45.60%')
    expect(text).toContain('样本内 280 根')
    expect(text).toContain('样本外 120 根')
    expect(text).toContain('样本外亏损')
    // 基准与衰减必须同时出现，不能只贴样本内那一半。
    expect(text).toContain('-6.20%')
    expect(text).toContain('买入持有')
    expect(wrapper.findAll('tbody tr')).toHaveLength(2)
    wrapper.unmount()
  })

  it('组合数超过上限时本地拦截，不发请求', async () => {
    const wrapper = mount(GridPanel)
    await wrapper.find('[data-testid="grid-fast"] input').setValue('2,3,4,5,6,7,8,9,10,11,12,13')
    await wrapper.find('[data-testid="grid-slow"] input').setValue('20,30,40,50,60,70,80,90,100,110,120,130')
    await flushPromises()

    expect(wrapper.text()).toContain('超过上限 120')
    await wrapper.find('[data-testid="grid-run"]').trigger('click')
    await flushPromises()
    expect(analyticsApi.runBacktestGrid).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('取值无法解析或没有合法组合时提示，不发请求', async () => {
    const wrapper = mount(GridPanel)
    await wrapper.find('[data-testid="grid-fast"] input').setValue('abc')
    await flushPromises()
    expect(wrapper.text()).toContain('必须是逗号分隔的数字')

    await wrapper.find('[data-testid="grid-fast"] input').setValue('30')
    await wrapper.find('[data-testid="grid-slow"] input').setValue('20')
    await flushPromises()
    expect(wrapper.text()).toContain('没有任何「快线 < 慢线」的组合')

    await wrapper.find('[data-testid="grid-run"]').trigger('click')
    await flushPromises()
    expect(analyticsApi.runBacktestGrid).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('切到 RSI 策略后表单换成 RSI 参数，并按 RSI 网格发起请求', async () => {
    vi.mocked(analyticsApi.runBacktestGrid).mockResolvedValue({
      ...fixture,
      strategy: 'rsi_reversal',
      best: {
        ...fixture.best,
        params: {
          strategy: 'rsi_reversal',
          fast: null,
          slow: null,
          rsi_period: 14,
          oversold: '30.00',
          overbought: '70.00',
        },
      },
      candidates: [],
    } as never)

    const wrapper = mount(GridPanel)
    expect(wrapper.find('[data-testid="grid-fast"]').exists()).toBe(true)

    // 直接驱动 v-model，避免依赖下拉层 teleport 后的 DOM 结构。
    wrapper.findComponent(NSelect).vm.$emit('update:value', 'rsi_reversal')
    await flushPromises()

    expect(wrapper.find('[data-testid="grid-fast"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="grid-period"]').exists()).toBe(true)

    await wrapper.find('[data-testid="grid-run"]').trigger('click')
    await flushPromises()

    const body = vi.mocked(analyticsApi.runBacktestGrid).mock.calls.at(-1)?.[0]
    expect(body?.strategy).toBe('rsi_reversal')
    expect(body?.rsi_period_values).toEqual([7, 14, 21])
    expect(body?.oversold_values).toEqual(['20', '30'])
    expect(body?.overbought_values).toEqual(['70', '80'])
    expect(wrapper.text()).toContain('RSI(14) 30.00/70.00')
    wrapper.unmount()
  })

  it('后端拒绝时清空旧结果并展示可追踪原因', async () => {
    vi.mocked(analyticsApi.runBacktestGrid).mockRejectedValue(
      new ApiError('样本内段只有 60 根，无法覆盖该网格最长的指标预热（62 根）', 422, 'BACKTEST_GRID_SAMPLE_INSUFFICIENT', 'req-7'),
    )
    const wrapper = mount(GridPanel)
    await wrapper.find('[data-testid="grid-run"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('网格寻优失败')
    expect(wrapper.text()).toContain('指标预热')
    expect(wrapper.text()).toContain('BACKTEST_GRID_SAMPLE_INSUFFICIENT')
    expect(wrapper.find('[data-testid="grid-verdict"]').exists()).toBe(false)
    wrapper.unmount()
  })
})
