import { describe, expect, it } from 'vitest'
import {
  detectDivergence,
  limitAnchorClose,
  limitLines,
  limitPercent,
  sequentialCounts,
  volumeProfile,
} from '../src/modules/market/chart/indicators'
import { layoutVolumeProfile } from '../src/modules/market/chart/profileLayout'

describe('神奇九转', () => {
  it('连续 9 根低于 4 根前收盘时卖出计数到 9', () => {
    const closes = Array.from({ length: 13 }, (_, index) => 13 - index)
    const { sell, buy } = sequentialCounts(closes)
    expect(sell[12]).toBe(9)
    expect(buy[12]).toBe(0)
    // 第 5 根（index 4）才是第一次比较，之前没有计数。
    expect(sell.slice(0, 4)).toEqual([0, 0, 0, 0])
    expect(sell[4]).toBe(1)
  })

  it('计数封顶 9，不会无限累加', () => {
    const closes = Array.from({ length: 18 }, (_, index) => 20 - index)
    const { sell } = sequentialCounts(closes)
    expect(Math.max(...sell)).toBe(9)
    expect(sell.at(-1)).toBe(9)
  })

  it('平盘会同时清空双向计数', () => {
    const closes = [10, 10, 10, 10, 9, 10, 10, 10, 10, 9]
    const { sell, buy } = sequentialCounts(closes)
    expect(sell[4]).toBe(1)
    // index 5 与 4 根前的 index 1 相等 → 双向清零。
    expect(sell[5]).toBe(0)
    expect(buy[5]).toBe(0)
  })

  it('上涨方向累加买入计数，且不足 5 根时不产生计数', () => {
    const { buy, sell } = sequentialCounts([1, 2, 3, 4, 5, 6])
    expect(buy[5]).toBe(2)
    expect(sell[5]).toBe(0)
    expect(sequentialCounts([1, 2, 3]).sell).toEqual([0, 0, 0])
  })
})

describe('自动背离', () => {
  // pivotLen=2：索引 2/6 为价格高点，索引 4/8 为价格低点。
  const prices = [1, 2, 3, 2, 1, 2, 4, 2, 0.5, 2, 3]
  const indicator = [0, 0, 10, 0, 3, 0, 5, 0, 6, 0, 0]

  it('价格高点抬高而指标走低 → 顶背离', () => {
    const result = detectDivergence(prices, indicator, { pivotLength: 2 })
    expect(result.bearish).toHaveLength(1)
    expect(result.bearish[0]).toMatchObject({ fromIndex: 2, toIndex: 6, fromValue: 10, toValue: 5 })
  })

  it('价格低点降低而指标抬高 → 底背离', () => {
    const result = detectDivergence(prices, indicator, { pivotLength: 2 })
    expect(result.bullish).toHaveLength(1)
    expect(result.bullish[0]).toMatchObject({ fromIndex: 4, toIndex: 8, fromValue: 3, toValue: 6 })
  })

  it('间距超过 maxRange 时不配对，避免跨周期误配', () => {
    const long = Array.from({ length: 30 }, (_, index) => (index === 2 ? 3 : index === 22 ? 4 : 1))
    const values = Array.from({ length: 30 }, (_, index) => (index === 2 ? 10 : index === 22 ? 5 : 1))
    const result = detectDivergence(long, values, { pivotLength: 2, maxRange: 10 })
    expect(result.bearish).toHaveLength(0)
  })

  it('指标缺失或数据过短时返回空结果，不猜测', () => {
    expect(detectDivergence([1, 2, 1], [null, null, null], { pivotLength: 2 }).bearish).toHaveLength(0)
    expect(detectDivergence([], [], {}).bullish).toHaveLength(0)
  })
})

describe('成交量分布（VPVR）', () => {
  const bars = [
    { open: 10, high: 11, low: 9, close: 10.5, volume: 100 },
    { open: 10.5, high: 12, low: 10, close: 11.5, volume: 300 },
    { open: 11.5, high: 11.8, low: 10.8, close: 11, volume: 50 },
    { open: 11, high: 11.4, low: 10.6, close: 10.8, volume: 80 },
  ]

  it('分档成交量与源端总量守恒', () => {
    const profile = volumeProfile(bars, 12)!
    expect(profile).not.toBeNull()
    expect(profile.totalVolume).toBeCloseTo(530, 6)
    const sum = profile.buckets.reduce((total, bucket) => total + bucket.total, 0)
    expect(sum).toBeCloseTo(profile.totalVolume, 6)
  })

  it('POC 是成交量最大档，Value Area 覆盖至少 70%', () => {
    const profile = volumeProfile(bars, 12)!
    const maximum = Math.max(...profile.buckets.map(bucket => bucket.total))
    expect(profile.buckets[profile.pocIndex]!.total).toBeCloseTo(maximum, 6)
    const valueArea = profile.buckets
      .filter(bucket => bucket.inValueArea)
      .reduce((total, bucket) => total + bucket.total, 0)
    expect(valueArea / profile.totalVolume).toBeGreaterThanOrEqual(0.7)
    expect(profile.vah).toBeGreaterThan(profile.val)
  })

  it('没有成交量或没有价格时不返回结果，不用 0 兜底', () => {
    expect(volumeProfile([], 12)).toBeNull()
    expect(volumeProfile([{ open: 1, high: 1, low: 1, close: 1, volume: 0 }], 12)).toBeNull()
    expect(volumeProfile([{ open: 1, high: Number.NaN, low: 1, close: 1, volume: 5 }], 12)).toBeNull()
  })

  it('买入/卖出按收盘与开盘比较拆分，且两者之和等于总量', () => {
    const profile = volumeProfile(bars, 12)!
    for (const bucket of profile.buckets) {
      expect(bucket.buy + bucket.sell).toBeCloseTo(bucket.total, 6)
    }
  })
})

describe('成交量分布像素布局', () => {
  const profile = volumeProfile([
    { open: 10, high: 12, low: 9, close: 11, volume: 100 },
    { open: 11, high: 13, low: 10, close: 12, volume: 200 },
  ], 8)!

  it('价格不可见的档位直接跳过，不硬塞到边缘', () => {
    const layout = layoutVolumeProfile(profile, price => (price > 11 ? 200 - price * 10 : null))
    expect(layout.blocks.length).toBeGreaterThan(0)
    expect(layout.blocks.every(block => block.top >= 0)).toBe(true)
    const full = layoutVolumeProfile(profile, price => 300 - price * 10)
    expect(full.blocks.length).toBeGreaterThan(layout.blocks.length)
  })

  it('条宽与成交量占比成正比，最大档等于 maxWidth', () => {
    const layout = layoutVolumeProfile(profile, price => 300 - price * 10, { maxWidth: 80 })
    const maximum = Math.max(...layout.blocks.map(block => block.width))
    expect(maximum).toBe(80)
  })

  it('POC/VAH/VAL 三条参考线都落在可视范围内时全部输出', () => {
    const layout = layoutVolumeProfile(profile, price => 300 - price * 10)
    expect(layout.guides.map(guide => guide.label)).toEqual(['POC', 'VAH', 'VAL'])
  })
})

describe('A 股涨跌停', () => {
  it('按板块给出涨跌幅限制，非沪深京返回 null', () => {
    expect(limitPercent('CN:600519')).toBe(10)
    expect(limitPercent('CN:000001')).toBe(10)
    expect(limitPercent('CN:300750')).toBe(20)
    expect(limitPercent('CN:688981')).toBe(20)
    expect(limitPercent('CN:830001')).toBe(30)
    expect(limitPercent('CN:920001')).toBe(30)
    expect(limitPercent('HK:00700')).toBeNull()
    expect(limitPercent('US:AAPL')).toBeNull()
  })

  it('日线锚定前一根收盘，分钟线锚定前一交易日最后一根', () => {
    const daily = [
      { date: '2026-11-26', close: '100.00' },
      { date: '2026-11-27', close: '105.00' },
    ]
    expect(limitAnchorClose(daily, 'day')).toBe(100)

    const minute = [
      { timestamp: '2026-11-26T06:00:00Z', close: '100' },
      { timestamp: '2026-11-27T02:00:00Z', close: '110' },
      { timestamp: '2026-11-27T02:15:00Z', close: '111' },
    ]
    expect(limitAnchorClose(minute, 'm15')).toBe(100)
    // 只有单一交易日的分钟数据无法锚定，必须返回 null 而不是拿第一根凑数。
    expect(limitAnchorClose(minute.slice(1), 'm15')).toBeNull()
  })

  it('涨跌停价按 0.01 元四舍五入，且不连乘', () => {
    const bars = [
      { date: '2026-11-25', close: '12.34' },
      { date: '2026-11-26', close: '12.80' },
    ]
    const lines = limitLines('CN:600519', bars, 'day')!
    expect(lines.percent).toBe(10)
    expect(lines.up).toBe(13.57)
    expect(lines.down).toBe(11.11)
    expect(lines.prevClose).toBe(12.34)
    // 单根日线无法锚定昨收，必须整体返回 null，不能拿当根收盘凑数。
    expect(limitLines('CN:600519', [bars[0]!], 'day')).toBeNull()
    expect(limitLines('US:AAPL', bars, 'day')).toBeNull()
  })
})
