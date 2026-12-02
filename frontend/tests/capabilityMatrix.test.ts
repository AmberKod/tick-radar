import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import CapabilityMatrix from '../src/modules/settings/components/CapabilityMatrix.vue'
import type { CapabilitiesResponse } from '../src/modules/market/types'

const fixture: CapabilitiesResponse = {
  checked_at: '2026-12-02T00:30:00Z',
  providers: [
    {
      name: 'tencent_public',
      label: '腾讯公开行情',
      transport: 'REST',
      enabled: true,
      configured: true,
      proxy_configured: false,
      status: 'ok',
      circuit_status: 'closed',
      consecutive_failures: 0,
      cooldown_remaining_seconds: 0,
      last_error_code: null,
      last_success_seconds_ago: 12.5,
      datasets: ['kline.daily', 'kline.minute', 'quote.realtime', 'sparkline.daily'],
      // 分钟线只覆盖沪深：不能由 markets × datasets 推断出美股也有分钟线。
      dataset_markets: {
        'quote.realtime': ['CN', 'HK', 'US'],
        'kline.minute': ['CN'],
        'kline.daily': ['CN', 'HK', 'US'],
        'sparkline.daily': ['CN', 'HK', 'US'],
      },
      warnings: [],
    },
    {
      name: 'finnhub',
      label: 'Finnhub 美股',
      transport: 'REST+WS',
      enabled: true,
      configured: true,
      proxy_configured: true,
      status: 'degraded',
      circuit_status: 'open',
      consecutive_failures: 3,
      cooldown_remaining_seconds: 240.0,
      last_error_code: 'PROVIDER_RATE_LIMIT',
      last_success_seconds_ago: 900,
      datasets: ['quote.realtime'],
      dataset_markets: { 'quote.realtime': ['US'] },
      warnings: ['熔断冷却中，剩余 240.0 秒'],
    },
    {
      name: 'tdx_mac_ex',
      label: '通达信扩展行情',
      transport: 'REST',
      enabled: true,
      configured: true,
      proxy_configured: false,
      status: 'unknown',
      circuit_status: 'n/a',
      consecutive_failures: 0,
      cooldown_remaining_seconds: 0,
      last_error_code: null,
      last_success_seconds_ago: null,
      datasets: ['kline.minute'],
      dataset_markets: { 'kline.minute': ['HK', 'US'] },
      warnings: ['无运行态熔断证据'],
    },
  ],
  datasets: [
    {
      name: 'quote.realtime',
      label: '实时报价',
      status: 'degraded',
      markets: [
        { market: 'CN', status: 'ok', source: 'tencent_public', fallback_from: [], note: '' },
        { market: 'US', status: 'degraded', source: 'tencent_public', fallback_from: ['finnhub'], note: '已跳过熔断源 finnhub' },
      ],
      warnings: ['US: 已降级到 tencent_public'],
    },
    {
      name: 'kline.minute',
      label: '15 分钟 K 线',
      status: 'unknown',
      markets: [
        { market: 'CN', status: 'ok', source: 'tencent_public', fallback_from: [], note: '' },
        { market: 'HK', status: 'unknown', source: 'tdx_mac_ex', fallback_from: [], note: '尚无成功调用证据' },
      ],
      warnings: [],
    },
  ],
  priorities: [
    { name: 'us.realtime', order: ['tencent_public'] },
    { name: 'hk.minute', order: ['tdx_mac_ex'] },
    { name: 'cx.quote', order: [] },
  ],
}

describe('数据能力矩阵', () => {
  it('按数据集 × 市场展示来源与状态，不推断未声明的组合', () => {
    const wrapper = mount(CapabilityMatrix, { props: { capabilities: fixture } })
    const minute = wrapper.find('[data-testid="cap-dataset-kline.minute"]')
    expect(minute.exists()).toBe(true)
    expect(minute.text()).toContain('15 分钟 K 线')
    expect(minute.text()).toContain('沪深京')
    expect(minute.text()).toContain('港股')
    // 腾讯没有声明美股分钟线，矩阵里就不应出现「美股 + 腾讯公开行情」。
    expect(minute.text()).not.toContain('美股')

    const realtime = wrapper.find('[data-testid="cap-dataset-quote.realtime"]')
    expect(realtime.text()).toContain('已跳过熔断源 finnhub')
    expect(realtime.text()).toContain('降级')
    wrapper.unmount()
  })

  it('未知与未配置不被渲染成可用', () => {
    const wrapper = mount(CapabilityMatrix, { props: { capabilities: fixture } })
    const hkMinute = wrapper.find('[data-testid="cap-market-kline.minute-HK"]')
    expect(hkMinute.text()).toContain('未知')
    expect(hkMinute.text()).toContain('尚无成功调用证据')
    expect(hkMinute.text()).not.toContain('可用')
    // 同一数据集内沪深京确实可用，不能因为一个市场未知就把整行标成不可用。
    const cnMinute = wrapper.find('[data-testid="cap-market-kline.minute-CN"]')
    expect(cnMinute.text()).toContain('可用')
    wrapper.unmount()
  })

  it('优先级只列实际会尝试的源，空顺序明确写无可尝试源', () => {
    const wrapper = mount(CapabilityMatrix, { props: { capabilities: fixture } })
    const text = wrapper.text()
    expect(text).toContain('美股实时报价')
    expect(text).toContain('腾讯公开行情')
    expect(text).toContain('无可尝试源')
    // 熔断中的 finnhub 不应出现在生效顺序里。
    expect(text).not.toContain('Finnhub 美股 →')
    wrapper.unmount()
  })

  it('未加载时给出占位而不是伪造数据', () => {
    const wrapper = mount(CapabilityMatrix, { props: { capabilities: null } })
    expect(wrapper.text()).toContain('正在读取数据能力矩阵')
    expect(wrapper.find('[data-testid="cap-dataset-quote.realtime"]').exists()).toBe(false)
    wrapper.unmount()
  })
})
