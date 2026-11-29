import { describe, expect, it } from 'vitest'
import type { TailPayload } from '../src/modules/analytics/tail/api'
import { emptyPayload, mergeCandidates, stageIssues, todayInBeijing, TAIL_STAGES } from '../src/modules/analytics/tail/draft'

function ready(): TailPayload {
  const payload = emptyPayload()
  payload.candidates = [{ symbol: 'CN:600519', name: '贵州茅台', price: '1500', change_percent: '3.2', flags: ['强势'], selected: true, reason: '突破平台' }]
  payload.review = { position_plan: '半仓', stop_loss_plan: '跌破 5%', above_ma60: true, no_chase: true, market_ok: true, note: '' }
  return payload
}

describe('V2.45 尾盘工作流草稿', () => {
  it('候选阶段允许保存，后续阶段要求复核信息齐全', () => {
    const empty = emptyPayload()
    expect(stageIssues('CANDIDATES', empty)).toEqual([])
    expect(stageIssues('REVIEW', empty)).toEqual(
      expect.arrayContaining(['至少勾选一只候选', '必须写明止损计划', '必须确认是否站上 60 日线', '必须确认「不追高」', '必须确认「大盘环境可做」']),
    )
    expect(stageIssues('REVIEW', ready())).toEqual([])
  })

  it('已成交必须有价格与数量，归档必须有评分与改进项', () => {
    const payload = ready()
    payload.execution = { planned_price: '', quantity: null, position_percent: '30%', executed: true, note: '' }
    expect(stageIssues('EXECUTION', payload)).toEqual(
      expect.arrayContaining(['已标记成交时必须填写有效买入价', '已标记成交时必须填写成交数量']),
    )
    payload.execution = { planned_price: '12.34', quantity: 300, position_percent: '30%', executed: true, note: '' }
    expect(stageIssues('EXECUTION', payload)).toEqual([])
    expect(stageIssues('DONE', payload)).toEqual(
      expect.arrayContaining(['归档前必须给出复盘评分', '归档前必须写下改进项']),
    )
    payload.postmortem = { followed_plan: true, emotion: '平静', reason: '按计划', improvements: '减少临盘改价', score: 4, note: '' }
    expect(stageIssues('DONE', payload)).toEqual([])
  })

  it('合并候选时保留已选与理由，新标的默认未选', () => {
    const payload = ready()
    const merged = mergeCandidates(payload, [
      { symbol: 'CN:600519', name: '贵州茅台', price: '1510', change_percent: '4.0', flags: ['强势'] },
      { symbol: 'CN:000001', name: '平安银行', price: '11', change_percent: '-1.0', flags: ['弱势'] },
    ])
    expect(merged.candidates[0]).toMatchObject({ symbol: 'CN:600519', selected: true, reason: '突破平台' })
    expect(merged.candidates[1]).toMatchObject({ symbol: 'CN:000001', selected: false, reason: '' })
  })

  it('阶段顺序完整且默认交易日为北京时间', () => {
    expect(TAIL_STAGES.map(item => item.key)).toEqual(['CANDIDATES', 'REVIEW', 'EXECUTION', 'POSTMORTEM', 'DONE'])
    expect(todayInBeijing(new Date('2026-11-29T15:30:00Z'))).toBe('2026-11-29')
    expect(todayInBeijing(new Date('2026-11-29T16:30:00Z'))).toBe('2026-11-30')
  })
})
