/** 币股 K 线展示格式化工具（纯展示，不修改源端数值）。 */
import type { ExchangeCandleBar } from './types'

function shanghaiParts(epochSeconds: number) {
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(new Date(epochSeconds * 1000))
  const get = (key: string) => parts.find(part => part.type === key)?.value ?? '00'
  return {
    year: get('year'),
    month: get('month'),
    day: get('day'),
    hour: get('hour'),
    minute: get('minute'),
  }
}

/** 底部时间轴短刻度：日线只显示日期，分钟/小时显示月-日 时:分，避免横向挤压重叠。 */
export function formatAxisTick(epochSeconds: number, interval: string): string {
  const p = shanghaiParts(epochSeconds)
  if (interval === '1d') return `${p.year}-${p.month}-${p.day}`
  return `${p.month}-${p.day} ${p.hour}:${p.minute}`
}

/** 十字光标与读数栏完整北京时间。 */
export function formatReadoutTime(epochSeconds: number, interval: string): string {
  const p = shanghaiParts(epochSeconds)
  if (interval === '1d') return `${p.year}-${p.month}-${p.day} GMT+8`
  return `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute} GMT+8`
}

function groupDigits(value: string): string {
  return value.replace(/\B(?=(\d{3})+(?!\d))/g, ',')
}

function volumeParts(value: string | number) {
  const text =
    typeof value === 'number'
      ? value.toLocaleString('en-US', { useGrouping: false, maximumFractionDigits: 20 })
      : value.trim()
  const match = text.match(/^(-?)(\d+)(?:\.(\d+))?$/)
  if (!match) return null
  return {
    sign: match[1]!,
    whole: match[2]!.replace(/^0+(?=\d)/, ''),
    fraction: (match[3] || '').replace(/0+$/, ''),
  }
}

export function formatFullVolume(value: string | null | undefined): string {
  if (value == null) return '—'
  const parts = volumeParts(value)
  return parts
    ? `${parts.sign}${groupDigits(parts.whole)}${parts.fraction ? `.${parts.fraction}` : ''}`
    : '—'
}

/** 成交量万/亿简写（去尾零），仅用于展示，源端字符串保留。 */
export function formatCompactVolume(value: string | number | null | undefined): string {
  if (value == null) return '—'
  const parts = volumeParts(value)
  if (!parts) return '—'
  let shift = parts.whole.length >= 9 ? 8 : parts.whole.length >= 5 ? 4 : 0
  if (!shift) {
    return `${parts.sign}${groupDigits(parts.whole)}${parts.fraction ? `.${parts.fraction}` : ''}`
  }
  const digits = BigInt(parts.whole + parts.fraction)
  const rounded = (power: number) => {
    const denominator = 10n ** BigInt(parts.fraction.length + power)
    return (digits * 100n + denominator / 2n) / denominator
  }
  let result = rounded(shift)
  if (shift === 4 && result >= 1_000_000n) {
    shift = 8
    result = rounded(shift)
  }
  const decimal = String(result % 100n).padStart(2, '0').replace(/0+$/, '')
  return `${parts.sign}${groupDigits(String(result / 100n))}${decimal ? `.${decimal}` : ''} ${shift === 8 ? '亿' : '万'}`
}

/** 根据样本推断合适的纵轴价格小数位（2–4 位），避免高位长小数或低价被截断。 */
export function inferPricePrecision(bars: ExchangeCandleBar[]): { precision: number; minMove: number } {
  let maxDecimals = 2
  for (const bar of bars) {
    for (const raw of [bar.open, bar.high, bar.low, bar.close]) {
      const dot = raw.indexOf('.')
      if (dot >= 0) {
        const trimmed = raw.slice(dot + 1).replace(/0+$/, '')
        if (trimmed.length > maxDecimals) maxDecimals = trimmed.length
      }
    }
  }
  const precision = Math.min(Math.max(maxDecimals, 2), 4)
  return { precision, minMove: Number((10 ** -precision).toFixed(precision)) }
}

/** 单根 K 线区间涨跌额、涨跌幅（相对本根开盘）与振幅，仅作读数栏展示。 */
export function barMetrics(bar: ExchangeCandleBar) {
  const open = Number(bar.open)
  const high = Number(bar.high)
  const low = Number(bar.low)
  const close = Number(bar.close)
  const valid =
    Number.isFinite(open) && Number.isFinite(high) && Number.isFinite(low) && Number.isFinite(close) && open > 0
  if (!valid) return { direction: 'flat' as const, changeText: '—', pctText: '—', amplitudeText: '—' }
  const diff = close - open
  const pct = (diff / open) * 100
  const amplitude = ((high - low) / open) * 100
  const sign = diff > 0 ? '+' : ''
  const direction = diff > 0 ? ('up' as const) : diff < 0 ? ('down' as const) : ('flat' as const)
  return {
    direction,
    changeText: `${sign}${diff.toFixed(Math.abs(diff) < 1 ? 4 : 2).replace(/(\.\d*?[1-9])0+$/, '$1').replace(/\.0+$/, '')}`,
    pctText: `${sign}${pct.toFixed(2)}%`,
    amplitudeText: `${amplitude.toFixed(2)}%`,
  }
}
