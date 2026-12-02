import type { QuoteDTO } from '../market/types'

/** 当日涨跌幅观察阈值（%）：仅用于提示「值得复核」，不构成任何买卖建议。 */
export const CHANGE_ALERT_PCT = 3

export type NextActionTone = 'action' | 'wait' | 'blocked'

export interface NextAction {
  key: string
  /** 短标签，展示在「下一步」列。 */
  text: string
  /** 一句话说明为什么给出这个下一步。 */
  hint: string
  tone: NextActionTone
}

/**
 * 把「报价事实 + 预警规则覆盖情况」翻译成产品内的下一步动作。
 *
 * 只做状态映射，不做预测：缺证据时先要求补数据，绝不把「未知」当成「正常」，
 * 也不输出买入/卖出类建议。
 *
 * 注意 `quality_status === 'UNKNOWN'` 是公开行情源的**常态**（延迟状态本身未知，
 * 枚举里没有 OK），因此不能当成故障；此时照常给出动作，但在说明里明示「延迟未知」，
 * 不暗示这是实时报价。
 */
export function nextActionFor(quote: QuoteDTO, ruleCount = 0): NextAction {
  const quality = quote.quality_status
  const covered = ruleCount > 0
  const coverText = covered ? `已有 ${ruleCount} 条预警规则覆盖` : '尚未设置预警规则'

  if (quality === 'UNAVAILABLE' || quality === 'INVALID' || quote.price == null) {
    return {
      key: 'missing-price',
      text: '先补数据',
      hint: '报价不可用，涨跌幅不可信；请先到「系统设置 → 数据能力矩阵」确认数据源与熔断状态。',
      tone: 'blocked',
    }
  }
  if (quality === 'STALE') {
    return {
      key: 'stale-price',
      text: '刷新报价',
      hint: '报价已过期，不能据此判断当日强弱；可手动刷新或等待下一轮采集。',
      tone: 'blocked',
    }
  }
  if (quality === 'MARKET_CLOSED' || quote.market_state === 'CLOSED') {
    return {
      key: covered ? 'closed-covered' : 'closed',
      text: covered ? '休市 · 预警待触发' : '休市 · 可设预警',
      hint: covered
        ? `休市期间无实时报价；${coverText}，开盘后由 Worker 自动评估。`
        : '休市期间无实时报价；可先设置价格或涨跌幅预警，开盘后自动评估。',
      tone: 'wait',
    }
  }

  // 公开行情源的延迟状态恒为未知，只作为口径说明，不当作故障。
  const caveat = quality === 'UNKNOWN' ? '（源端延迟未知，非实时行情）' : ''
  const pct = Number(quote.change_percent)
  if (Number.isFinite(pct) && Math.abs(pct) >= CHANGE_ALERT_PCT) {
    const signed = `${pct > 0 ? '+' : ''}${pct.toFixed(2)}%`
    return {
      key: covered ? 'moved-covered' : 'moved',
      text: covered ? `异动 ${signed} · 已有预警` : `异动 ${signed} · 建议设预警`,
      hint: covered
        ? `当日振幅超过 ${CHANGE_ALERT_PCT}% 观察阈值；${coverText}${caveat}。`
        : `当日振幅超过 ${CHANGE_ALERT_PCT}% 观察阈值；${coverText}，如需盯盘可补一条涨跌幅预警${caveat}。`,
      tone: 'action',
    }
  }

  return {
    key: covered ? 'normal-covered' : 'normal',
    text: covered ? '波动正常 · 已设预警' : '波动正常 · 未设预警',
    hint: `当日振幅在 ${CHANGE_ALERT_PCT}% 观察阈值内；${coverText}${caveat}。`,
    tone: 'wait',
  }
}
