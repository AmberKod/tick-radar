export type SourceTimeStatus = 'UNKNOWN' | 'RECENT' | 'STALE' | 'FUTURE'

export interface QuoteFreshnessFields {
  market: 'CN' | 'HK' | 'US'
  market_timestamp?: string | null
  source_time_raw?: string | null
  timestamp_timezone_basis?: string | null
  source_age_seconds?: number | null
  source_time_status?: SourceTimeStatus
  cache_age_seconds?: number | null
}

function duration(seconds: number) {
  const rounded = Math.round(seconds)
  const minutes = Math.floor(rounded / 60)
  const remainingSeconds = rounded % 60
  if (minutes === 0) return `${rounded} 秒`
  return remainingSeconds === 0 ? `${minutes} 分钟` : `${minutes} 分钟 ${remainingSeconds} 秒`
}

export function sourceAgeLabel(seconds?: number | null) {
  if (seconds == null || !Number.isFinite(seconds)) return null
  const readable = duration(Math.abs(seconds))
  return seconds < 0
    ? `源端标记较检查时间超前约 ${readable}`
    : `源端标记距检查约 ${readable}`
}

export function collectionAgeLabel(seconds?: number | null) {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return null
  return `采集年龄约 ${duration(seconds)}`
}

export function sourceStatusLabel(status?: SourceTimeStatus, age?: number | null) {
  if (status === 'STALE') return '源端时间落后'
  if (status === 'FUTURE') return '源端时间超前'
  if (status === 'RECENT' && age != null && Number.isFinite(age)) return null
  return '源端时效未知'
}

export function sourceTimeText(
  market: QuoteFreshnessFields['market'],
  timestamp?: string | null,
  raw?: string | null,
  timezoneBasis?: string | null,
) {
  const marketName = market === 'HK' ? '港股' : '沪深京'
  if (market === 'US' && timestamp && timezoneBasis === 'UTC_EXPLICIT') {
    const date = new Date(timestamp)
    const rendered = Number.isNaN(date.getTime())
      ? timestamp
      : date.toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })
    return `${rendered} GMT+8（源端 UTC 时间戳）`
  }
  if (market !== 'US' && timestamp) {
    const date = new Date(timestamp)
    const rendered = Number.isNaN(date.getTime())
      ? timestamp
      : date.toLocaleString('zh-CN', {
          timeZone: market === 'HK' ? 'Asia/Hong_Kong' : 'Asia/Shanghai',
          hour12: false,
        })
    return `${rendered}（按${marketName}市场时区推定）`
  }
  if (!raw) return '源端时间未知'
  const compact = raw.match(/^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})$/)
  const rendered = compact ? `${compact[1]}/${compact[2]}/${compact[3]} ${compact[4]}:${compact[5]}:${compact[6]}` : raw
  return market === 'US'
    ? `${rendered}（源端原始时间，时区未经确认）`
    : `${rendered}（按${marketName}市场时区推定）`
}
