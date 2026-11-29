/**
 * K 线增强算法：神奇九转、自动背离、成交量分布（VPVR）与 A 股涨跌停锚定。
 *
 * 全部为纯函数：不触碰 DOM、不依赖图表实例，输入输出都是普通数组，
 * 便于单测，也便于以后在 Worker 或回测里复用同一套判定口径。
 * 算法思路参考 go-stock 的图表增强实现，参数与边界按 TickRadar 观察口径重新定义：
 * - 只做「提示」，不产生买卖结论；
 * - 任何输入异常一律降级为「无结果」，不使用默认价格或补零。
 */

const MAX_SEQUENCE = 9
const VALUE_AREA_RATIO = 0.7

export interface SequentialCounts {
  /** 卖出计数（收盘低于 4 根前收盘），0 表示无，1–9 表示当前连续计数 */
  sell: number[]
  /** 买入计数（收盘高于 4 根前收盘），0 表示无，1–9 表示当前连续计数 */
  buy: number[]
}

/**
 * 神奇九转（DeMark Setup 简化版）。
 *
 * 逐根比较收盘价与 4 根前收盘：更低累加卖出计数、更高累加买入计数，平盘双向清零。
 * 计数封顶 9（`MAX_SEQUENCE`），被打断即从 1 重新开始，
 * 所以返回值是该索引位置上的「当前连续计数」，不是历史峰值。
 */
export function sequentialCounts(closes: number[]): SequentialCounts {
  const sell = new Array<number>(closes.length).fill(0)
  const buy = new Array<number>(closes.length).fill(0)
  if (closes.length < 5) return { sell, buy }
  let sellCount = 0
  let buyCount = 0
  for (let i = 4; i < closes.length; i += 1) {
    const current = closes[i]!
    const base = closes[i - 4]!
    if (!Number.isFinite(current) || !Number.isFinite(base)) {
      // 任一价格不可用都视为序列中断，避免用脏数据继续累加。
      sellCount = 0
      buyCount = 0
      continue
    }
    if (current < base) {
      sellCount = Math.min(sellCount + 1, MAX_SEQUENCE)
      buyCount = 0
    } else if (current > base) {
      buyCount = Math.min(buyCount + 1, MAX_SEQUENCE)
      sellCount = 0
    } else {
      sellCount = 0
      buyCount = 0
    }
    sell[i] = sellCount
    buy[i] = buyCount
  }
  return { sell, buy }
}

export interface Divergence {
  fromIndex: number
  toIndex: number
  fromPrice: number
  toPrice: number
  fromValue: number
  toValue: number
}

export interface DivergenceResult {
  /** 顶背离：价格高点抬高、指标值走低 */
  bearish: Divergence[]
  /** 底背离：价格低点降低、指标值抬高 */
  bullish: Divergence[]
}

export interface DivergenceOptions {
  /** 摆动点确认所需的左右各多少根，默认 5 */
  pivotLength?: number
  /** 同一方向两个摆动点之间允许的最大间距（根），默认 60 */
  maxRange?: number
}

/**
 * 自动背离检测（Regular Divergence）。
 *
 * 先用「左右各 pivotLength 根都更低/更高」找出价格摆动低点与高点，
 * 再比较相邻两个同类摆动点：价格新高但指标未新高 = 顶背离，价格新低但指标未新低 = 底背离。
 * 每个摆动点最多只配对一个后续点，避免连锁连线把图面画满。
 */
export function detectDivergence(
  prices: number[],
  indicator: Array<number | null>,
  options: DivergenceOptions = {},
): DivergenceResult {
  const pivotLength = Math.max(2, Math.trunc(options.pivotLength ?? 5))
  const maxRange = Math.max(pivotLength + 1, Math.trunc(options.maxRange ?? 60))
  const bearish: Divergence[] = []
  const bullish: Divergence[] = []
  const length = Math.min(prices.length, indicator.length)
  if (length < pivotLength * 2 + 2) return { bearish, bullish }

  const highs: number[] = []
  const lows: number[] = []
  for (let i = pivotLength; i < length - pivotLength; i += 1) {
    const value = indicator[i]
    if (value == null || !Number.isFinite(value)) continue
    const price = prices[i]
    if (!Number.isFinite(price)) continue
    let isHigh = true
    let isLow = true
    for (let step = 1; step <= pivotLength; step += 1) {
      const left = prices[i - step]!
      const right = prices[i + step]!
      if (!(price > left && price > right)) isHigh = false
      if (!(price < left && price < right)) isLow = false
      if (!isHigh && !isLow) break
    }
    if (isHigh) highs.push(i)
    if (isLow) lows.push(i)
  }

  const pair = (points: number[], bearishSide: boolean, out: Divergence[]) => {
    for (let a = 0; a < points.length; a += 1) {
      const fromIndex = points[a]!
      for (let b = a + 1; b < points.length; b += 1) {
        const toIndex = points[b]!
        if (toIndex - fromIndex > maxRange) break
        const fromPrice = prices[fromIndex]!
        const toPrice = prices[toIndex]!
        const fromValue = indicator[fromIndex]!
        const toValue = indicator[toIndex]!
        const matched = bearishSide
          ? toPrice > fromPrice && toValue < fromValue
          : toPrice < fromPrice && toValue > fromValue
        if (!matched) continue
        out.push({ fromIndex, toIndex, fromPrice, toPrice, fromValue, toValue })
        break
      }
    }
  }

  pair(highs, true, bearish)
  pair(lows, false, bullish)
  return { bearish, bullish }
}

export interface VolumeBar {
  open: number
  high: number
  low: number
  close: number
  volume: number
}

export interface VolumeBucket {
  low: number
  high: number
  buy: number
  sell: number
  total: number
  /** 是否落在 70% 成交集中区（Value Area）内 */
  inValueArea: boolean
}

export interface VolumeProfile {
  buckets: VolumeBucket[]
  bucketHeight: number
  minLow: number
  maxHigh: number
  /** 分档累计成交量；与各档 total 之和一致，便于核对守恒 */
  totalVolume: number
  maxBucketVolume: number
  /** 成交量最大档下标（POC） */
  pocIndex: number
  /** Value Area 上沿价格 */
  vah: number
  /** Value Area 下沿价格 */
  val: number
}

/**
 * 成交量分布（Volume Profile）。
 *
 * 把每根 K 的成交量按 [low, high] 均匀摊入所跨价格档（标准 VP 算法），
 * 再从 POC 向两侧按「相邻档更大者优先」扩展，直到累计覆盖 70% 成交量，得到 VAH/VAL。
 * 返回 null 表示区间内没有可用成交量，调用方应直接不渲染，不要用 0 兜底。
 */
export function volumeProfile(bars: VolumeBar[], rowCount = 24): VolumeProfile | null {
  const requested = Math.trunc(rowCount)
  const rows = Math.min(56, Math.max(8, Number.isFinite(requested) && requested > 0 ? requested : 24))
  if (!bars.length) return null

  let minLow = Number.POSITIVE_INFINITY
  let maxHigh = Number.NEGATIVE_INFINITY
  for (const bar of bars) {
    if (!Number.isFinite(bar.high) || !Number.isFinite(bar.low)) continue
    if (bar.low < minLow) minLow = bar.low
    if (bar.high > maxHigh) maxHigh = bar.high
  }
  if (!Number.isFinite(minLow) || !Number.isFinite(maxHigh)) return null
  if (maxHigh <= minLow) {
    // 一字板等极端情况：撑开一个极小跨度，避免除零。
    maxHigh = minLow + Math.max(minLow * 1e-4, 1e-6)
  }

  const bucketHeight = (maxHigh - minLow) / rows
  const buy = new Float64Array(rows)
  const sell = new Float64Array(rows)
  const total = new Float64Array(rows)
  for (const bar of bars) {
    if (!Number.isFinite(bar.low) || !Number.isFinite(bar.high)) continue
    if (!Number.isFinite(bar.volume) || bar.volume <= 0) continue
    let first = Math.floor((bar.low - minLow) / bucketHeight)
    let last = Math.floor((bar.high - minLow) / bucketHeight)
    if (first < 0) first = 0
    if (last > rows - 1) last = rows - 1
    if (last < first) last = first
    const share = bar.volume / (last - first + 1)
    const isBuy = Number.isFinite(bar.close) && Number.isFinite(bar.open) ? bar.close >= bar.open : true
    for (let index = first; index <= last; index += 1) {
      total[index] = total[index]! + share
      if (isBuy) buy[index] = buy[index]! + share
      else sell[index] = sell[index]! + share
    }
  }

  let totalVolume = 0
  let maxBucketVolume = 0
  let pocIndex = -1
  for (let index = 0; index < rows; index += 1) {
    const value = total[index]!
    totalVolume += value
    if (value > maxBucketVolume) {
      maxBucketVolume = value
      pocIndex = index
    }
  }
  if (pocIndex < 0 || maxBucketVolume <= 0) return null

  const target = totalVolume * VALUE_AREA_RATIO
  let valueAreaVolume = total[pocIndex]!
  let lowIndex = pocIndex
  let highIndex = pocIndex
  while (valueAreaVolume < target) {
    const upperVolume = lowIndex > 0 ? total[lowIndex - 1]! : -1
    const lowerVolume = highIndex < rows - 1 ? total[highIndex + 1]! : -1
    if (upperVolume < 0 && lowerVolume < 0) break
    if (lowerVolume >= upperVolume) {
      highIndex += 1
      valueAreaVolume += lowerVolume
    } else {
      lowIndex -= 1
      valueAreaVolume += upperVolume
    }
  }

  const buckets: VolumeBucket[] = []
  for (let index = 0; index < rows; index += 1) {
    buckets.push({
      low: minLow + index * bucketHeight,
      high: minLow + (index + 1) * bucketHeight,
      buy: buy[index]!,
      sell: sell[index]!,
      total: total[index]!,
      inValueArea: index >= lowIndex && index <= highIndex,
    })
  }

  return {
    buckets,
    bucketHeight,
    minLow,
    maxHigh,
    totalVolume,
    maxBucketVolume,
    pocIndex,
    vah: minLow + (highIndex + 1) * bucketHeight,
    val: minLow + lowIndex * bucketHeight,
  }
}

export type ChartPeriod = 'day' | 'm15'

export interface LimitAnchorBar {
  close: number | string
  date?: string
  timestamp?: string
}

export interface LimitLines {
  /** 涨跌幅限制百分比（10 / 20 / 30） */
  percent: number
  /** 锚定昨收 */
  prevClose: number
  up: number
  down: number
}

/**
 * A 股涨跌幅限制百分比。非沪深京代码返回 null，调用方不应画线。
 *
 * 创业板/科创板 ±20%，北交所 ±30%，其余主板 ±10%。
 * ST 股为 ±5%，但仅凭代码无法判断，这里不做猜测，界面需提示「ST 需人工核对」。
 */
export function limitPercent(symbol: string): number | null {
  if (!symbol.startsWith('CN:')) return null
  const code = symbol.slice(3)
  if (/^(300|301|302|688|689)/.test(code)) return 20
  if (/^(4|8|92)/.test(code)) return 30
  if (!/^\d{6}$/.test(code)) return null
  return 10
}

function beijingDayKey(timestamp?: string): string {
  if (!timestamp) return ''
  const milliseconds = Date.parse(timestamp)
  if (!Number.isFinite(milliseconds)) return ''
  // 北京时间无夏令时，直接平移 8 小时后取 UTC 日期即得北京日历日。
  return new Date(milliseconds + 8 * 3_600_000).toISOString().slice(0, 10)
}

/**
 * 涨跌停的锚定昨收。
 *
 * 日线取最后一根之前那一根的收盘（接口已排除当日未完成 Bar）；
 * 分钟线必须取「前一交易日最后一根」的收盘，不能用上一分钟，否则涨跌停价会算错。
 * 数据不足一个完整前交易日时返回 null，不估算。
 */
export function limitAnchorClose(bars: LimitAnchorBar[], period: ChartPeriod): number | null {
  if (!bars.length) return null
  const keyOf = (bar: LimitAnchorBar) => (period === 'day' ? (bar.date ?? '') : beijingDayKey(bar.timestamp))
  const lastKey = keyOf(bars[bars.length - 1]!)
  for (let index = bars.length - 1; index >= 0; index -= 1) {
    if (keyOf(bars[index]!) !== lastKey) {
      const value = Number(bars[index]!.close)
      return Number.isFinite(value) && value > 0 ? value : null
    }
  }
  return null
}

/** 按 A 股最小变动单位 0.01 元四舍五入。 */
function roundPrice(value: number): number {
  return Math.round(value * 100) / 100
}

/**
 * 涨跌停价线。返回 null 表示「该标的或该数据不足以计算」，界面应整体隐藏而不是画 0。
 */
export function limitLines(
  symbol: string,
  bars: LimitAnchorBar[],
  period: ChartPeriod,
): LimitLines | null {
  const percent = limitPercent(symbol)
  if (percent == null) return null
  const prevClose = limitAnchorClose(bars, period)
  if (prevClose == null) return null
  return {
    percent,
    prevClose,
    up: roundPrice(prevClose * (1 + percent / 100)),
    down: roundPrice(prevClose * (1 - percent / 100)),
  }
}
