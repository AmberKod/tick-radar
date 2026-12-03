import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import RiskContributionPanel from '../src/modules/analytics/components/RiskContributionPanel.vue'
import * as analyticsApi from '../src/modules/analytics/api'
import { ApiError } from '../src/shared/api/client'

vi.mock('../src/modules/analytics/api', async importOriginal => {
  const actual = await importOriginal<typeof import('../src/modules/analytics/api')>()
  return { ...actual, getRiskContribution: vi.fn() }
})

const fixture = {
  base_currency: 'CNY',
  checked_at: '2026-12-03T12:00:00Z',
  observation_only: true,
  status: 'ok',
  reason: null,
  window: {
    requested_bars: 120,
    samples: 118,
    from_date: '2026-06-10',
    to_date: '2026-11-27',
    min_required_samples: 30,
  },
  fx_included: false,
  portfolio: {
    annualized_volatility_pct: '21.43',
    weighted_average_volatility_pct: '27.65',
    diversification_ratio: '1.2903',
    coverage_weight_pct: '100.00',
    holdings_total: 2,
    holdings_included: 2,
  },
  holdings: [
    {
      symbol: 'CN:600519',
      name: '贵州茅台',
      currency: 'CNY',
      weight_pct: '72.00',
      annualized_volatility_pct: '26.10',
      beta: '1.0412',
      risk_contribution_pct: '82.35',
      samples: 118,
      data_source: 'tencent_history_public',
      adjustment: 'qfq',
      included: true,
      excluded_reason: null,
    },
    {
      symbol: 'CN:000001',
      name: '平安银行',
      currency: 'CNY',
      weight_pct: '28.00',
      annualized_volatility_pct: '31.72',
      beta: '0.7415',
      risk_contribution_pct: '17.65',
      samples: 118,
      data_source: 'tencent_history_public',
      adjustment: 'qfq',
      included: true,
      excluded_reason: null,
    },
  ],
  warnings: ['波动率与风险贡献是历史收盘价的统计估计，不构成风险预测、择时信号或仓位建议。'],
}

beforeEach(() => vi.resetAllMocks())

describe('波动率与风险贡献面板', () => {
  it('挂载即拉取并渲染组合指标与逐标的贡献', async () => {
    vi.mocked(analyticsApi.getRiskContribution).mockResolvedValue(fixture as never)
    const wrapper = mount(RiskContributionPanel, { props: { baseCurrency: 'CNY' } })
    await flushPromises()

    expect(analyticsApi.getRiskContribution).toHaveBeenCalledWith('CNY', 120)
    const text = wrapper.text()
    expect(text).toContain('21.43%')
    expect(text).toContain('27.65%')
    expect(text).toContain('1.2903')
    expect(text).toContain('118')
    expect(text).toContain('2026-06-10 → 2026-11-27')
    expect(text).toContain('CN:600519')
    expect(text).toContain('82.35%')
    expect(text).toContain('1.0412')
    expect(text).toContain('2/2 只纳入')
    expect(text).toContain('不构成风险预测')
    wrapper.unmount()
  })

  it('切换样本窗口后按新窗口重新拉取', async () => {
    vi.mocked(analyticsApi.getRiskContribution).mockResolvedValue(fixture as never)
    const wrapper = mount(RiskContributionPanel, { props: { baseCurrency: 'CNY' } })
    await flushPromises()

    const buttons = wrapper.findAll('.rc-switch button')
    await buttons[2].trigger('click')
    await flushPromises()

    expect(analyticsApi.getRiskContribution).toHaveBeenLastCalledWith('CNY', 250)
    wrapper.unmount()
  })

  it('partial 状态下把未纳入标的与原因一并展示', async () => {
    vi.mocked(analyticsApi.getRiskContribution).mockResolvedValue({
      ...fixture,
      status: 'partial',
      portfolio: { ...fixture.portfolio, coverage_weight_pct: '72.00', holdings_included: 1 },
      holdings: [
        fixture.holdings[0],
        {
          ...fixture.holdings[1],
          weight_pct: '28.00',
          annualized_volatility_pct: null,
          beta: null,
          risk_contribution_pct: null,
          samples: 0,
          data_source: null,
          adjustment: null,
          included: false,
          excluded_reason: '历史日线不可用：CN:000001 行情源不可用',
        },
      ],
    } as never)
    const wrapper = mount(RiskContributionPanel, { props: { baseCurrency: 'CNY' } })
    await flushPromises()

    const text = wrapper.text()
    expect(text).toContain('1/2 只纳入')
    expect(text).toContain('72.00%')
    expect(text).toContain('历史日线不可用')
    expect(text).toContain('未纳入')
    wrapper.unmount()
  })

  it('unavailable 时只展示原因，不渲染表格', async () => {
    vi.mocked(analyticsApi.getRiskContribution).mockResolvedValue({
      ...fixture,
      status: 'unavailable',
      reason: '共同交易日仅 12 个，不足 31 个，无法可靠估计协方差',
      portfolio: { ...fixture.portfolio, annualized_volatility_pct: null, holdings_included: 0 },
      holdings: [],
    } as never)
    const wrapper = mount(RiskContributionPanel, { props: { baseCurrency: 'CNY' } })
    await flushPromises()

    expect(wrapper.text()).toContain('无法可靠估计协方差')
    expect(wrapper.find('.rc-table').exists()).toBe(false)
    wrapper.unmount()
  })

  it('接口失败时展示可追踪错误', async () => {
    vi.mocked(analyticsApi.getRiskContribution).mockRejectedValue(
      new ApiError('鉴权失败', 401, 'UNAUTHORIZED', 'req-21'),
    )
    const wrapper = mount(RiskContributionPanel, { props: { baseCurrency: 'CNY' } })
    await flushPromises()

    expect(wrapper.text()).toContain('波动率读取失败')
    wrapper.unmount()
  })
})
