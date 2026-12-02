import { describe, expect, it } from 'vitest'
import type { QuoteDTO } from '../src/modules/market/types'
import { nextActionFor, CHANGE_ALERT_PCT } from '../src/modules/watchlist/nextAction'

function quote(overrides: Partial<QuoteDTO> = {}): QuoteDTO {
  return {
    symbol: 'CN:600519',
    name: '贵州茅台',
    market: 'CN',
    currency: 'CNY',
    price: '1500.00',
    change: '10.00',
    change_percent: '0.67',
    quality_status: 'UNKNOWN',
    market_state: 'REGULAR_SESSION',
    ...overrides,
  } as QuoteDTO
}

describe('自选股「下一步」映射', () => {
  it('缺价或报价不可用时先要求补数据，不输出涨跌判断', () => {
    const missing = nextActionFor(quote({ price: null, change_percent: null, quality_status: 'UNAVAILABLE' }))
    expect(missing.text).toBe('先补数据')
    expect(missing.tone).toBe('blocked')
    expect(missing.hint).toContain('数据能力矩阵')

    const invalid = nextActionFor(quote({ quality_status: 'INVALID' }))
    expect(invalid.text).toBe('先补数据')
  })

  it('滞后不冒充正常；延迟未知只作口径说明，不当成故障', () => {
    const stale = nextActionFor(quote({ quality_status: 'STALE' }))
    expect(stale.text).toBe('刷新报价')
    expect(stale.tone).toBe('blocked')

    // UNKNOWN 是公开行情源的常态（枚举里没有 OK）：照常给动作，但明示延迟未知。
    const unknown = nextActionFor(quote({ quality_status: 'UNKNOWN', change_percent: '0.42' }), 0)
    expect(unknown.text).toBe('波动正常 · 未设预警')
    expect(unknown.hint).toContain('延迟未知')
    expect(unknown.hint).not.toContain('实时报价')
  })

  it('休市按是否已有预警规则给出不同下一步', () => {
    const closed = nextActionFor(quote({ quality_status: 'MARKET_CLOSED', market_state: 'CLOSED' }), 0)
    expect(closed.text).toBe('休市 · 可设预警')
    expect(closed.tone).toBe('wait')

    const covered = nextActionFor(quote({ quality_status: 'MARKET_CLOSED', market_state: 'CLOSED' }), 2)
    expect(covered.text).toBe('休市 · 预警待触发')
    expect(covered.hint).toContain('已有 2 条预警规则覆盖')
  })

  it('涨跌幅超过观察阈值时提示复核，并区分是否已有规则覆盖', () => {
    const pct = (CHANGE_ALERT_PCT + 1.5).toFixed(2)
    const bare = nextActionFor(quote({ change_percent: `-${pct}` }), 0)
    expect(bare.text).toContain(`异动 -${pct}%`)
    expect(bare.text).toContain('建议设预警')
    expect(bare.tone).toBe('action')

    const covered = nextActionFor(quote({ change_percent: pct }), 1)
    expect(covered.text).toContain('已有预警')
    expect(covered.hint).toContain('观察阈值')
  })

  it('阈值内的正常波动不制造告警', () => {
    const normal = nextActionFor(quote({ change_percent: '0.42' }), 0)
    expect(normal.text).toBe('波动正常 · 未设预警')
    expect(normal.tone).toBe('wait')
    expect(nextActionFor(quote({ change_percent: '0.42' }), 3).text).toBe('波动正常 · 已设预警')
  })

  it('阈值边界按绝对值比较，正负对称', () => {
    expect(nextActionFor(quote({ change_percent: `${CHANGE_ALERT_PCT}` }), 0).text).toContain('异动')
    expect(nextActionFor(quote({ change_percent: `-${CHANGE_ALERT_PCT}` }), 0).text).toContain('异动')
  })
})
