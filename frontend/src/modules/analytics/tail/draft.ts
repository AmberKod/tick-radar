import type { TailPayload, TailStage } from './api'

export const TAIL_STAGES: { key: TailStage; label: string; hint: string }[] = [
  { key: 'CANDIDATES', label: '① 14:30 筛选', hint: '从自选池勾出今日候选，写明入选理由' },
  { key: 'REVIEW', label: '② 14:40 复盘', hint: '确认仓位、止损、60 日线与大盘环境' },
  { key: 'EXECUTION', label: '③ 14:50–14:57 执行', hint: '记录计划价、数量与仓位比例' },
  { key: 'POSTMORTEM', label: '④ 盘后复盘', hint: '是否按计划、情绪与改进项' },
  { key: 'DONE', label: '⑤ 归档', hint: '归档后可在历史里回看' },
]

export const stageIndex = (stage: TailStage) => TAIL_STAGES.findIndex(item => item.key === stage)

export function emptyPayload(): TailPayload {
  return {
    candidates: [],
    review: { position_plan: '', stop_loss_plan: '', above_ma60: null, no_chase: false, market_ok: false, note: '' },
    execution: { planned_price: '', quantity: null, position_percent: '', executed: false, note: '' },
    postmortem: { followed_plan: false, emotion: '', reason: '', improvements: '', score: null, note: '' },
  }
}

/** 与后端门禁保持同一口径；返回阻断原因，空数组表示可保存该阶段。 */
export function stageIssues(stage: TailStage, payload: TailPayload): string[] {
  const issues: string[] = []
  if (stage === 'CANDIDATES') return issues
  if (!payload.candidates.some(item => item.selected)) issues.push('至少勾选一只候选')
  if (!payload.review.stop_loss_plan.trim()) issues.push('必须写明止损计划')
  if (payload.review.above_ma60 === null) issues.push('必须确认是否站上 60 日线')
  if (!payload.review.no_chase) issues.push('必须确认「不追高」')
  if (!payload.review.market_ok) issues.push('必须确认「大盘环境可做」')
  if (['EXECUTION', 'POSTMORTEM', 'DONE'].includes(stage) && payload.execution.executed) {
    if (!/^\d+(?:\.\d{1,4})?$/.test(payload.execution.planned_price.trim()) || Number(payload.execution.planned_price) <= 0) {
      issues.push('已标记成交时必须填写有效买入价')
    }
    if (!payload.execution.quantity || payload.execution.quantity <= 0) issues.push('已标记成交时必须填写成交数量')
  }
  if (stage === 'DONE') {
    if (payload.postmortem.score == null) issues.push('归档前必须给出复盘评分')
    if (!payload.postmortem.improvements.trim()) issues.push('归档前必须写下改进项')
  }
  return issues
}

/** 北京时间的今天，用于默认交易日。 */
export function todayInBeijing(now = new Date()): string {
  const formatter = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  })
  return formatter.format(now)
}

export function mergeCandidates(payload: TailPayload, rows: { symbol: string; name: string | null; price: string | null; change_percent: string | null; flags: string[] }[]): TailPayload {
  const existing = new Map(payload.candidates.map(item => [item.symbol, item]))
  return {
    ...payload,
    candidates: rows.map(row => {
      const prior = existing.get(row.symbol)
      // 刷新价格与标记，但保留用户已写的勾选与理由。
      return prior
        ? { ...prior, name: row.name ?? prior.name, price: row.price, change_percent: row.change_percent, flags: row.flags }
        : { symbol: row.symbol, name: row.name, price: row.price, change_percent: row.change_percent, flags: row.flags, selected: false, reason: '' }
    }),
  }
}
