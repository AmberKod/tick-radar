import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import AttributionPanel from '../src/modules/analytics/components/AttributionPanel.vue'
import * as analyticsApi from '../src/modules/analytics/api'
import { ApiError } from '../src/shared/api/client'

vi.mock('../src/modules/analytics/api', async importOriginal => {
  const actual = await importOriginal<typeof import('../src/modules/analytics/api')>()
  return { ...actual, getAttribution: vi.fn() }
})

const fixture = {
  base_currency: 'CNY',
  checked_at: '2026-12-02T12:00:00Z',
  observation_only: true,
  status: 'ok',
  reason: null,
  window: {
    start_snapshot_id: 's1',
    start_generated_at: '2026-10-08T02:00:00Z',
    end_snapshot_id: 's2',
    end_generated_at: '2026-12-01T02:00:00Z',
    start_nav: '300000.00000000',
    end_nav: '312000.00000000',
    nav_change: '12000.00000000',
    external_net_flow: '2000.00000000',
    observed_return: '10000.00000000',
    observed_return_pct: '3.33',
  },
  breakdown: {
    price_effect: '9000.00000000',
    trade_effect: '4000.00000000',
    cash_effect: '-2000.00000000',
    fx_effect: '1000.00000000',
    residual: '0.00000000',
  },
  contributions: [
    {
      symbol: 'CN:600519',
      name: '贵州茅台',
      market: 'CN',
      currency: 'CNY',
      base_change: '9000.00000000',
      price_effect: '9000.00000000',
      trade_effect: '0.00000000',
      weight_pct: '3.00',
      price_change_pct: '7.50',
      start_quantity: '100.00000000',
      end_quantity: '100.00000000',
      still_held: true,
      note: null,
    },
    {
      symbol: 'US:AAPL',
      name: 'Apple',
      market: 'US',
      currency: 'USD',
      base_change: '3000.00000000',
      price_effect: '0.00000000',
      trade_effect: '3000.00000000',
      weight_pct: '1.00',
      price_change_pct: null,
      start_quantity: '0.00000000',
      end_quantity: '20.00000000',
      still_held: true,
      note: '期间新建仓，无期初价格，差额计入换手项',
    },
  ],
  coverage: {
    accounts_total: 2,
    accounts_attributed: 2,
    symbols_total: 2,
    symbols_attributed: 2,
    missing_price_symbols: 0,
  },
  warnings: ['归因基于两个冻结观察快照的估值差，不是日终正式收益归因。'],
}

beforeEach(() => vi.resetAllMocks())

describe('收益归因面板', () => {
  it('挂载即拉取归因并渲染窗口、四类贡献与逐标的明细', async () => {
    vi.mocked(analyticsApi.getAttribution).mockResolvedValue(fixture as never)
    const wrapper = mount(AttributionPanel, { props: { baseCurrency: 'CNY' } })
    await flushPromises()

    expect(analyticsApi.getAttribution).toHaveBeenCalledWith('CNY', 60)
    const text = wrapper.text()
    expect(text).toContain('2026-10-08 → 2026-12-01')
    expect(text).toContain('观察收益')
    expect(text).toContain('3.33%')
    expect(wrapper.find('[data-testid="attribution-bucket-price"]').text()).toContain('价格贡献')
    expect(wrapper.find('[data-testid="attribution-bucket-fx"]').text()).toContain('汇率影响')
    expect(wrapper.find('[data-testid="attribution-bucket-residual"]').text()).toContain('未解释残差')
    expect(text).toContain('CN:600519')
    expect(text).toContain('7.50%')
    expect(text).toContain('期间新建仓')
    expect(text).toContain('归因覆盖账户 2/2')
    wrapper.unmount()
  })

  it('切换基准币种后重新拉取', async () => {
    vi.mocked(analyticsApi.getAttribution).mockResolvedValue(fixture as never)
    const wrapper = mount(AttributionPanel, { props: { baseCurrency: 'CNY' } })
    await flushPromises()
    await wrapper.setProps({ baseCurrency: 'USD' })
    await flushPromises()

    expect(analyticsApi.getAttribution).toHaveBeenLastCalledWith('USD', 60)
    wrapper.unmount()
  })

  it('status=unavailable 时只展示原因，不渲染任何数字', async () => {
    vi.mocked(analyticsApi.getAttribution).mockResolvedValue({
      ...fixture,
      status: 'unavailable',
      reason: '最近 3 个冻结快照中没有「可比较」的一对，无法做区间归因',
      window: null,
      breakdown: null,
      contributions: [],
      coverage: null,
    } as never)
    const wrapper = mount(AttributionPanel, { props: { baseCurrency: 'CNY' } })
    await flushPromises()

    expect(wrapper.text()).toContain('没有「可比较」的一对')
    expect(wrapper.find('[data-testid="attribution-bucket-price"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('接口失败时展示可追踪错误', async () => {
    vi.mocked(analyticsApi.getAttribution).mockRejectedValue(
      new ApiError('鉴权失败', 401, 'UNAUTHORIZED', 'req-11'),
    )
    const wrapper = mount(AttributionPanel, { props: { baseCurrency: 'CNY' } })
    await flushPromises()

    expect(wrapper.text()).toContain('收益归因读取失败')
    wrapper.unmount()
  })
})
