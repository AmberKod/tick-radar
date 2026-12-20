import type { AlertRule, AlertRuleCreate } from '../types'

export const ruleLabels: Record<string, string> = {
  PRICE_CROSS_UP: '价格上穿',
  PRICE_CROSS_DOWN: '价格下穿',
  DAY_CHANGE_ABOVE: '日涨跌幅高于',
  DAY_CHANGE_BELOW: '日涨跌幅低于',
  POSITION_PNL_ABOVE: '持仓盈亏率高于（止盈观察）',
  POSITION_PNL_BELOW: '持仓盈亏率低于（止损观察）',
  INDICATOR_SIGNAL: '技术指标信号（MACD/KDJ/RSI/MA/BOLL）',
  COMPOSITE: 'AND / OR 复合条件规则',
}

export const indicatorSignalLabels: Record<string, string> = {
  MACD_GOLDEN_CROSS: 'MACD 金叉（DIF 上穿 DEA）',
  MACD_DEATH_CROSS: 'MACD 死叉（DIF 下穿 DEA）',
  KDJ_OVERSOLD: 'KDJ 超卖（J ≤ 阈值，默认 20）',
  KDJ_OVERBOUGHT: 'KDJ 超买（J ≥ 阈值，默认 80）',
  RSI_OVERSOLD: 'RSI 超卖（≤ 阈值，默认 30）',
  RSI_OVERBOUGHT: 'RSI 超买（≥ 阈值，默认 70）',
  MA_BREAK_UP: '收盘上穿均线 MA',
  MA_BREAK_DOWN: '收盘跌破均线 MA',
  BOLL_BREAK_UPPER: '触及 / 突破布林上轨',
  BOLL_BREAK_LOWER: '触及 / 跌破布林下轨',
}

export const compositeConditionLabels: Record<string, string> = {
  PRICE_ABOVE: '价格 ≥',
  PRICE_BELOW: '价格 ≤',
  DAY_CHANGE_ABOVE: '日涨跌幅 ≥ (%)',
  DAY_CHANGE_BELOW: '日涨跌幅 ≤ (%)',
  ...indicatorSignalLabels,
}

export const valueRequiredConditions = new Set([
  'PRICE_ABOVE',
  'PRICE_BELOW',
  'DAY_CHANGE_ABOVE',
  'DAY_CHANGE_BELOW',
])

export const optionalLevelSignals = new Set([
  'KDJ_OVERSOLD',
  'KDJ_OVERBOUGHT',
  'RSI_OVERSOLD',
  'RSI_OVERBOUGHT',
])

export const isPositionRule = (type: string) => type.startsWith('POSITION_')
export const isSmartRule = (type: string) => type === 'INDICATOR_SIGNAL' || type === 'COMPOSITE'

export interface CompositeConditionDraft {
  kind: string
  value: string
}

export interface SmartConfigDraft {
  timeframe: 'day' | 'm15'
  signal: string
  level: string
  operator: 'AND' | 'OR'
  conditions: CompositeConditionDraft[]
  ma_period: number
  macd_fast: number
  macd_slow: number
  macd_signal: number
  kdj_lookback: number
  kdj_k: number
  kdj_d: number
  rsi_period: number
  boll_period: number
  boll_multiplier: string
}

export function defaultSmartConfig(): SmartConfigDraft {
  return {
    timeframe: 'day',
    signal: 'MACD_GOLDEN_CROSS',
    level: '',
    operator: 'AND',
    conditions: [
      { kind: 'MACD_GOLDEN_CROSS', value: '' },
      { kind: 'KDJ_OVERSOLD', value: '20' },
    ],
    ma_period: 10,
    macd_fast: 6,
    macd_slow: 13,
    macd_signal: 5,
    kdj_lookback: 13,
    kdj_k: 5,
    kdj_d: 5,
    rsi_period: 14,
    boll_period: 20,
    boll_multiplier: '2',
  }
}

export function smartConfigFromRule(rule: AlertRule | null): SmartConfigDraft {
  const base = defaultSmartConfig()
  const cfg = rule?.rule_config as Record<string, unknown> | null | undefined
  if (!cfg || typeof cfg !== 'object') return base
  if (cfg.timeframe === 'day' || cfg.timeframe === 'm15') base.timeframe = cfg.timeframe
  if (typeof cfg.signal === 'string') base.signal = cfg.signal
  if (typeof cfg.level === 'string') base.level = cfg.level
  if (cfg.operator === 'AND' || cfg.operator === 'OR') base.operator = cfg.operator
  if (Array.isArray(cfg.conditions) && cfg.conditions.length >= 2) {
    base.conditions = cfg.conditions.map(item => {
      const row = item as Record<string, unknown>
      return {
        kind: typeof row.kind === 'string' ? row.kind : 'MACD_GOLDEN_CROSS',
        value: typeof row.value === 'string' ? row.value : '',
      }
    })
  }
  const params = cfg.indicator_params as Record<string, unknown> | undefined
  if (params && typeof params === 'object') {
    const numKeys = [
      'ma_period',
      'macd_fast',
      'macd_slow',
      'macd_signal',
      'kdj_lookback',
      'kdj_k',
      'kdj_d',
      'rsi_period',
      'boll_period',
    ] as const
    for (const k of numKeys) {
      if (typeof params[k] === 'number' && Number.isInteger(params[k])) base[k] = params[k] as number
    }
    if (typeof params.boll_multiplier === 'string') base.boll_multiplier = params.boll_multiplier
  }
  return base
}

export function buildRuleConfig(ruleType: string, smart: SmartConfigDraft): Record<string, unknown> | null {
  if (!isSmartRule(ruleType)) return null
  const indicator_params: Record<string, unknown> = {
    ma_period: smart.ma_period,
    macd_fast: smart.macd_fast,
    macd_slow: smart.macd_slow,
    macd_signal: smart.macd_signal,
    kdj_lookback: smart.kdj_lookback,
    kdj_k: smart.kdj_k,
    kdj_d: smart.kdj_d,
    rsi_period: smart.rsi_period,
    boll_period: smart.boll_period,
    boll_multiplier: smart.boll_multiplier.trim() || '2',
  }
  if (ruleType === 'INDICATOR_SIGNAL') {
    const level = smart.level.trim()
    return {
      timeframe: smart.timeframe,
      signal: smart.signal,
      ...(optionalLevelSignals.has(smart.signal) && level ? { level } : {}),
      indicator_params,
    }
  }
  return {
    timeframe: smart.timeframe,
    operator: smart.operator,
    conditions: smart.conditions.map(item => {
      const val = item.value.trim()
      return {
        kind: item.kind,
        ...(val ? { value: val } : {}),
      }
    }),
    indicator_params,
  }
}

export function fixed8(value: string): bigint {
  if (!/^-?\d{1,16}(?:\.\d{1,8})?$/.test(value)) throw new Error('阈值必须为最多 8 位小数的十进制数字，不能使用科学计数法')
  const negative = value.startsWith('-'), [integer = '', fraction = ''] = value.replace(/^-/, '').split('.')
  return (negative ? -1n : 1n) * BigInt(integer + fraction.padEnd(8, '0'))
}

export function newRuleDraft(): AlertRuleCreate {
  return {
    name: '',
    security_id: '',
    account_id: null,
    rule_type: 'PRICE_CROSS_UP',
    mode: 'OBSERVATION',
    threshold: '',
    reset_threshold: '',
    cooldown_seconds: 300,
    max_triggers_per_day: 0,
    once: false,
    quiet_start: null,
    quiet_end: null,
    rule_config: null,
    channel_ids: null,
    enabled: false,
  }
}

export function ruleDraft(rule: AlertRule): AlertRuleCreate {
  return {
    name: rule.name,
    security_id: rule.security_id,
    account_id: rule.account_id,
    rule_type: rule.rule_type,
    mode: rule.mode,
    threshold: rule.threshold,
    reset_threshold: rule.reset_threshold,
    cooldown_seconds: rule.cooldown_seconds,
    max_triggers_per_day: rule.max_triggers_per_day ?? 0,
    once: rule.once ?? false,
    quiet_start: rule.quiet_start ?? null,
    quiet_end: rule.quiet_end ?? null,
    rule_config: rule.rule_config ?? null,
    channel_ids: rule.channel_ids ? [...rule.channel_ids] : null,
    enabled: rule.enabled,
  }
}

export function rulePayload(draft: AlertRuleCreate): AlertRuleCreate {
  const quietStart = (draft.quiet_start || '').trim() || null
  const quietEnd = (draft.quiet_end || '').trim() || null
  if (Boolean(quietStart) !== Boolean(quietEnd)) {
    throw new Error('静默开始与结束时间必须同时填写或同时留空')
  }
  const hhmm = /^(?:[01]\d|2[0-3]):[0-5]\d$/
  if (quietStart && quietEnd) {
    if (!hhmm.test(quietStart) || !hhmm.test(quietEnd)) throw new Error('静默时间须为 HH:MM 格式（如 23:00）')
    if (quietStart === quietEnd) throw new Error('静默开始与结束时间不能相同')
  }

  const smart = isSmartRule(draft.rule_type)
  const body: AlertRuleCreate = {
    ...draft,
    account_id: isPositionRule(draft.rule_type) ? draft.account_id || null : null,
    name: draft.name.trim(),
    threshold: smart ? '1' : (draft.threshold || '').trim(),
    reset_threshold: smart ? '0' : (draft.reset_threshold || '').trim(),
    quiet_start: quietStart,
    quiet_end: quietEnd,
    rule_config: smart ? draft.rule_config ?? null : null,
    ...(draft.channel_ids !== null && draft.channel_ids !== undefined ? { channel_ids: [...draft.channel_ids] } : {}),
  }
  if (!body.name || body.name.length > 80) throw new Error('规则名称须为 1–80 个字符')
  if (!body.security_id) throw new Error('请先选择证券')
  if (isPositionRule(body.rule_type) && !body.account_id) throw new Error('持仓盈亏规则须选择账户')
  if (!Number.isInteger(body.cooldown_seconds) || body.cooldown_seconds! < 0 || body.cooldown_seconds! > 86400) {
    throw new Error('冷却时间须为 0–86400 的整数秒')
  }
  const dailyCap = body.max_triggers_per_day ?? 0
  if (!Number.isInteger(dailyCap) || dailyCap < 0 || dailyCap > 100) {
    throw new Error('每日触发上限须为 0–100 的整数（0 表示不限）')
  }
  body.max_triggers_per_day = dailyCap
  body.once = body.once === true
  if (body.mode === 'REALTIME' && body.enabled) {
    throw new Error('源延迟未知，实时风控尚未验收；实时规则只能保存为停用')
  }
  if (smart) {
    if (!body.rule_config) throw new Error('请完善技术指标或复合条件配置')
    return body
  }
  const threshold = fixed8(body.threshold!), reset = fixed8(body.reset_threshold!)
  if (body.rule_type.startsWith('PRICE_') && (threshold <= 0n || reset <= 0n)) {
    throw new Error('价格阈值和重置阈值必须大于 0')
  }
  const up = body.rule_type === 'PRICE_CROSS_UP' || body.rule_type === 'DAY_CHANGE_ABOVE' || body.rule_type === 'POSITION_PNL_ABOVE'
  if (up ? reset >= threshold : reset <= threshold) {
    throw new Error(up ? '重置阈值必须小于触发阈值' : '重置阈值必须大于触发阈值')
  }
  return body
}

export function decimalLabel(value: string | null | undefined): string {
  if (value == null) return '未覆盖'
  const [integer = '', fraction = ''] = value.split('.')
  const tail = fraction.replace(/0+$/, '')
  return integer.replace(/\B(?=(\d{3})+(?!\d))/g, ',') + (tail ? `.${tail}` : '')
}

export function beijingTime(value: string | null | undefined): string {
  return value ? new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false }) : '—'
}
