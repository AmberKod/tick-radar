import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import StressTestPanel from '../src/modules/analytics/components/StressTestPanel.vue'
import * as analyticsApi from '../src/modules/analytics/api'
import { ApiError } from '../src/shared/api/client'

vi.mock('../src/modules/analytics/api', async importOriginal => {
  const actual = await importOriginal<typeof import('../src/modules/analytics/api')>()
  return { ...actual, getStressTest: vi.fn() }
})

const fixture = {
  base_currency: 'CNY',
  checked_at: '2026-12-03T16:00:00Z',
  observation_only: true,
  status: 'ok',
  reason: null,
  window: {
    requested_bars: 250,
    samples: 250,
    from_date: '2025-11-28',
    to_date: '2026-12-02',
    min_required_samples: 30,
  },
  confidence_pct: '95.00',
  market_value: '160000.00000000',
  coverage_weight_pct: '100.00',
  var: {
    confidence_pct: '95.00',
    horizon_days: 1,
    method: 'historical_simulation',
    var_return_pct: '-2.31',
    var_loss_amount: '3696.00',
    cvar_return_pct: '-3.48',
    cvar_loss_amount: '5568.00',
    tail_days: 13,
    worst_return_pct: '-6.12',
    worst_date: '2026-04-07',
  },
  scenarios: [
    {
      key: 'market_down_5',
      label: '市场普跌 5%',
      description: '全部持仓同时下跌 5%，用于量级感知，不含相关性变化',
      shock_pct: '-5.00',
      impact_amount: '-8000.00',
      impact_pct_of_market_value: '-5.00',
    },
    {
      key: 'market_down_10',
      label: '市场普跌 10%',
      description: '全部持仓同时下跌 10%，对应一次中等幅度调整',
      shock_pct: '-10.00',
      impact_amount: '-16000.00',
      impact_pct_of_market_value: '-10.00',
    },
    {
      key: 'top_holding_down_20',
      label: '第一大持仓单独下跌 20%',
      description: '仅权重最大的持仓下跌 20%，其余不动，用于观察个股集中风险',
      shock_pct: '-20.00',
      impact_amount: '-27520.00',
      impact_pct_of_market_value: '-17.20',
    },
  ],
  warnings: ['VaR 只描述样本内分位数，不保证未来单日损失不超过该值；尾部之外的极端情形不在覆盖范围内。'],
}

beforeEach(() => vi.resetAllMocks())

describe('VaR 与压力测试面板', () => {
  it('挂载即拉取并渲染 VaR、CVaR、最差单日与三个情景', async () => {
    vi.mocked(analyticsApi.getStressTest).mockResolvedValue(fixture as never)
    const wrapper = mount(StressTestPanel, { props: { baseCurrency: 'CNY' } })
    await flushPromises()

    expect(analyticsApi.getStressTest).toHaveBeenCalledWith('CNY', '95')
    const text = wrapper.text()
    expect(text).toContain('¥3,696')
    expect(text).toContain('¥5,568')
    expect(text).toContain('-2.31%')
    expect(text).toContain('-3.48%')
    expect(text).toContain('-6.12%')
    expect(text).toContain('2026-04-07')
    expect(text).toContain('市场普跌 10%')
    expect(text).toContain('-¥16,000')
    expect(text).toContain('-17.20%')
    expect(text).toContain('250')
    expect(text).toContain('不保证未来单日损失')
    wrapper.unmount()
  })

  it('切换置信度后按 99% 重新拉取', async () => {
    vi.mocked(analyticsApi.getStressTest).mockResolvedValue(fixture as never)
    const wrapper = mount(StressTestPanel, { props: { baseCurrency: 'CNY' } })
    await flushPromises()

    const buttons = wrapper.findAll('.st-switch button')
    await buttons[1].trigger('click')
    await flushPromises()

    expect(analyticsApi.getStressTest).toHaveBeenLastCalledWith('CNY', '99')
    wrapper.unmount()
  })

  it('partial 状态照样渲染数字并提示覆盖不足', async () => {
    vi.mocked(analyticsApi.getStressTest).mockResolvedValue({
      ...fixture,
      status: 'partial',
      coverage_weight_pct: '72.00',
      warnings: [...fixture.warnings, '1 只持仓未纳入计算，覆盖权重 72.00%，未覆盖部分的损失风险未计入本次估计。'],
    } as never)
    const wrapper = mount(StressTestPanel, { props: { baseCurrency: 'CNY' } })
    await flushPromises()

    const text = wrapper.text()
    expect(text).toContain('¥3,696')
    expect(text).toContain('72.00%')
    expect(text).toContain('未纳入计算')
    wrapper.unmount()
  })

  it('unavailable 时只展示原因，不渲染指标与情景表', async () => {
    vi.mocked(analyticsApi.getStressTest).mockResolvedValue({
      ...fixture,
      status: 'unavailable',
      reason: '共同交易日仅 12 个，不足 31 个，无法估计分位数',
      var: null,
      scenarios: [],
    } as never)
    const wrapper = mount(StressTestPanel, { props: { baseCurrency: 'CNY' } })
    await flushPromises()

    expect(wrapper.text()).toContain('无法估计分位数')
    expect(wrapper.find('.st-table').exists()).toBe(false)
    expect(wrapper.find('.st-kpis').exists()).toBe(false)
    wrapper.unmount()
  })

  it('接口失败时展示可追踪错误', async () => {
    vi.mocked(analyticsApi.getStressTest).mockRejectedValue(
      new ApiError('鉴权失败', 401, 'UNAUTHORIZED', 'req-31'),
    )
    const wrapper = mount(StressTestPanel, { props: { baseCurrency: 'CNY' } })
    await flushPromises()

    expect(wrapper.text()).toContain('压力测试读取失败')
    wrapper.unmount()
  })
})
