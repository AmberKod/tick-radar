<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { CandlestickSeries, ColorType, HistogramSeries, LineSeries, createChart, createSeriesMarkers, type IChartApi, type IPriceLine, type ISeriesApi, type ISeriesMarkersPluginApi, type SeriesMarker, type Time } from 'lightweight-charts'
import type { HistoryBar, IndicatorExtraParameters, IndicatorExtraPoint, IndicatorParameters, IndicatorPoint, MinuteBar, MinuteIndicatorExtraPoint, MinuteIndicatorPoint } from '../types'
import { detectDivergence, limitLines, sequentialCounts, volumeProfile, type Divergence, type LimitAnchorBar } from '../chart/indicators'
import { layoutVolumeProfile, type VolumeBlock, type VolumeGuide } from '../chart/profileLayout'
import { drawingAnchorCount, drawingStorageKey, readDrawings, writeDrawings, type ChartDrawing, type DrawingAnchor, type DrawingTime, type DrawingTool } from '../chart/drawings'
import ChartVolumeProfile from './ChartVolumeProfile.vue'
type Bar = HistoryBar | MinuteBar
type Point = IndicatorPoint | MinuteIndicatorPoint
type ExtraPoint = IndicatorExtraPoint | MinuteIndicatorExtraPoint
const props = withDefaults(defineProps<{ bars: Bar[]; points?: Point[]; parameters?: IndicatorParameters; extraPoints?: ExtraPoint[]; extraParameters?: IndicatorExtraParameters; period?: 'day' | 'm15'; symbol?: string }>(), { period: 'day', points: undefined, parameters: undefined, extraPoints: undefined, extraParameters: undefined, symbol: '' })
const emit = defineEmits<{ (e: 'quick-alert', price: string): void }>()
function chartKey(value: Bar | Point | ExtraPoint): Time { return 'timestamp' in value ? Math.floor(Date.parse(value.timestamp) / 1000) as Time : value.date as Time }
function shanghaiTime(value: number) {
  const parts = new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(new Date(value * 1000))
  const get = (key: string) => parts.find(part => part.type === key)?.value
  return `${get('year')}/${get('month')}/${get('day')} ${get('hour')}:${get('minute')} GMT+8`
}
// 15分钟轴标签只保留「月-日 时:分」：完整年月日会在密集刻度处互相覆盖。
function shanghaiShortTime(value: number) {
  const parts = new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(new Date(value * 1000))
  const get = (key: string) => parts.find(part => part.type === key)?.value
  return `${get('month')}-${get('day')} ${get('hour')}:${get('minute')}`
}
function displayTime(value: Bar) { return 'timestamp' in value ? shanghaiTime(Number(chartKey(value))) : value.date }
const container = ref<HTMLDivElement>()
const selected = ref<Bar | null>(props.bars.at(-1) || null)
const drawingTool = ref<DrawingTool | null>(null)
const drawingDraft = ref<DrawingAnchor[]>([])
const drawings = ref<ChartDrawing[]>([])
const selectedDrawingId = ref<string | null>(null)
const measurementNote = ref('')
const overlayRevision = ref(0)
let drawingDrag: { id: string; pointerId: number; startX: number; startY: number; anchors: DrawingAnchor[]; anchorIndex: number | null } | null = null
const overlayWidth = ref(0)
const drawingKey = computed(() => drawingStorageKey(props.symbol, props.period))
const DRAWING_COLORS: Record<DrawingTool, string> = { horizontal: '#2563eb', trendline: '#d97706', rectangle: '#7c3aed', measure: '#0891b2', fibonacci: '#be185d' }
const FIB_LEVELS = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1] as const
function sumVolume(values: string[]): string {
  const scale = 8
  const factor = 10n ** BigInt(scale)
  let total = 0n
  for (const value of values) {
    const match = String(value).trim().match(/^(\d+)(?:\.(\d+))?$/)
    if (!match) continue
    const fraction = (match[2] || '').slice(0, scale).padEnd(scale, '0')
    total += BigInt(match[1]!) * factor + BigInt(fraction || '0')
  }
  const whole = total / factor
  const fraction = String(total % factor).padStart(scale, '0').replace(/0+$/, '')
  return fraction ? `${whole}.${fraction}` : String(whole)
}

function measurementStats(drawing: ChartDrawing) {
  const [from, to] = drawing.anchors
  if (!from || !to || from.price <= 0) return null
  const fromIndex = props.bars.findIndex(bar => String(chartKey(bar)) === String(from.time))
  const toIndex = props.bars.findIndex(bar => String(chartKey(bar)) === String(to.time))
  if (fromIndex < 0 || toIndex < 0) return null
  const start = Math.min(fromIndex, toIndex)
  const end = Math.max(fromIndex, toIndex)
  const difference = to.price - from.price
  const percent = difference / from.price * 100
  return {
    difference: `${difference > 0 ? '+' : ''}${difference.toFixed(4).replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '')}`,
    percent: `${percent > 0 ? '+' : ''}${percent.toFixed(2)}%`,
    barCount: end - start + 1,
    volume: sumVolume(props.bars.slice(start, end + 1).map(bar => bar.volume)),
    direction: (difference > 0 ? 'up' : difference < 0 ? 'down' : 'flat') as 'up' | 'down' | 'flat',
  }
}

const renderedDraft = computed(() => {
  const revision = overlayRevision.value
  if (!chart || !candlesSeries) return []
  return drawingDraft.value.flatMap(anchor => {
    const x = chart!.timeScale().timeToCoordinate(anchor.time as Time)
    const y = candlesSeries!.priceToCoordinate(anchor.price)
    return x == null || y == null ? [] : [{ x, y, revision }]
  })
})
const renderedDrawings = computed(() => {
  const revision = overlayRevision.value
  if (!chart || !candlesSeries || !container.value) return []
  return drawings.value.flatMap(drawing => {
    const points = drawing.anchors.map(anchor => {
      const x = chart!.timeScale().timeToCoordinate(anchor.time as Time)
      const y = candlesSeries!.priceToCoordinate(anchor.price)
      return x == null || y == null || !Number.isFinite(x) || !Number.isFinite(y) ? null : { x, y }
    })
    if (points.some(point => point == null)) return []
    const validPoints = points as { x: number; y: number }[]
    return [{
      ...drawing,
      revision,
      anchorPoints: validPoints,
      fibLevels: drawing.tool === 'fibonacci' ? FIB_LEVELS.map(ratio => ({
        ratio,
        price: drawing.anchors[0]!.price + (drawing.anchors[1]!.price - drawing.anchors[0]!.price) * ratio,
        y: candlesSeries!.priceToCoordinate(drawing.anchors[0]!.price + (drawing.anchors[1]!.price - drawing.anchors[0]!.price) * ratio),
      })).filter(level => level.y != null) : [],
      measure: drawing.tool === 'measure' ? (drawing.frozenStats || measurementStats(drawing)) : null,
      color: DRAWING_COLORS[drawing.tool],
      selected: drawing.id === selectedDrawingId.value,
      x1: drawing.tool === 'horizontal' ? 0 : validPoints[0]!.x,
      x2: drawing.tool === 'horizontal' ? container.value!.clientWidth : validPoints[1]?.x ?? validPoints[0]!.x,
      y1: validPoints[0]!.y,
      y2: validPoints[1]?.y ?? validPoints[0]!.y,
      left: Math.min(validPoints[0]!.x, validPoints[1]?.x ?? validPoints[0]!.x),
      top: Math.min(validPoints[0]!.y, validPoints[1]?.y ?? validPoints[0]!.y),
      width: Math.abs((validPoints[1]?.x ?? validPoints[0]!.x) - validPoints[0]!.x),
      height: Math.abs((validPoints[1]?.y ?? validPoints[0]!.y) - validPoints[0]!.y),
      labelX: Math.max(8, Math.min((validPoints[1]?.x ?? validPoints[0]!.x) + 10, container.value!.clientWidth - 205)),
      labelY: Math.max(18, Math.min(validPoints[1]?.y ?? validPoints[0]!.y, height - 48)),
    }]
  })
})
const selectedPoint = computed(() => props.points?.find(point => selected.value && chartKey(point) === chartKey(selected.value)))
const selectedExtra = computed(() => props.extraPoints?.find(point => selected.value && chartKey(point) === chartKey(selected.value)))
const showMa = ref(true), showBoll = ref(true), showRawVolume = ref(false), active = ref<'macd' | 'kdj' | 'atr' | 'rsi'>('macd')
const tabs = computed(() => props.extraPoints ? ['macd', 'kdj', 'atr', 'rsi'] as const : ['macd', 'kdj', 'atr'] as const)
const indicatorKeys = computed(() => active.value === 'macd' ? ['dif', 'dea', 'macd'] as const : active.value === 'kdj' ? ['k', 'd', 'j'] as const : active.value === 'atr' ? ['atr'] as const : [] as const)

// ---- K 线增强图层：九转、背离、成交量分布、A股涨跌停 ----
// 全部基于当前已加载的 K 线在本地计算，不额外请求行情，也不改写任何原始 OHLCV。
const showNine = ref(true)
const showDivergence = ref(false)
const showVolumeProfile = ref(false)
const showLimit = ref(true)
const closes = computed(() => props.bars.map(bar => Number(bar.close)))
const nineCounts = computed(() => sequentialCounts(closes.value))
const divergencePoints = computed(() => {
  const points = props.points
  if (!points?.length) return { bearish: [] as Divergence[], bullish: [] as Divergence[] }
  // 用 DIF 判定：MACD 柱状正负切换过频，容易画出大量无效连线。
  return detectDivergence(closes.value, points.map(point => (point.dif == null ? null : Number(point.dif))))
})
const divergenceCount = computed(() => divergencePoints.value.bearish.length + divergencePoints.value.bullish.length)
const limitInfo = computed(() => (props.symbol ? limitLines(props.symbol, props.bars as LimitAnchorBar[], props.period) : null))
const volumeBlocks = ref<VolumeBlock[]>([])
const volumeGuides = ref<VolumeGuide[]>([])
const priceAxisWidth = ref(60)

// 本根涨跌幅与振幅（优先相对前一根收盘，无前一根时相对本根开盘），仅作读数辅助不改原值。
const barMetrics = computed(() => {
  const bar = selected.value
  if (!bar) return null
  const idx = props.bars.findIndex(item => chartKey(item) === chartKey(bar))
  const prev = idx > 0 ? props.bars[idx - 1] : null
  const open = Number(bar.open), high = Number(bar.high), low = Number(bar.low), close = Number(bar.close)
  const refPrice = prev ? Number(prev.close) : open
  if (!Number.isFinite(refPrice) || refPrice <= 0 || !Number.isFinite(close)) return null
  const delta = close - refPrice
  const pct = (delta / refPrice) * 100
  const amp = Number.isFinite(high) && Number.isFinite(low) ? ((high - low) / refPrice) * 100 : null
  const sign = delta > 0 ? '+' : ''
  const cls = delta > 0 ? 'up' : delta < 0 ? 'down' : 'neutral'
  return {
    changeText: `${sign}${delta.toFixed(2)} (${sign}${pct.toFixed(2)}%)`,
    ampText: amp !== null ? `${amp.toFixed(2)}%` : '—',
    cls,
  }
})

let chart: IChartApi | undefined
let observer: ResizeObserver | undefined
let candlesSeries: ISeriesApi<'Candlestick'> | undefined
let ma: ISeriesApi<'Line'> | undefined
let indicatorSeries: ISeriesApi<'Line' | 'Histogram'>[] = []
let bollSeries: ISeriesApi<'Line'>[] = []
let nineMarkers: ISeriesMarkersPluginApi<Time> | undefined
let divergenceSeries: ISeriesApi<'Line'>[] = []
let limitPriceLines: IPriceLine[] = []
let profileFrame = 0
const height = props.points ? 580 : 480
function groupDigits(value: string) { return value.replace(/\B(?=(\d{3})+(?!\d))/g, ',') }
function volumeParts(value: string | number) {
  const text = typeof value === 'number' ? value.toLocaleString('en-US', { useGrouping: false, maximumFractionDigits: 20 }) : value
  const match = text.match(/^(-?)(\d+)(?:\.(\d+))?$/)
  if (!match) return null
  return { sign: match[1]!, whole: match[2]!.replace(/^0+(?=\d)/, ''), fraction: (match[3] || '').replace(/0+$/, '') }
}
function fullVolume(value: string) {
  const parts = volumeParts(value)
  return parts ? `${parts.sign}${groupDigits(parts.whole)}${parts.fraction ? `.${parts.fraction}` : ''}` : '—'
}
function compactVolume(value: string | number) {
  const parts = volumeParts(value)
  if (!parts) return '—'
  let shift = parts.whole.length >= 9 ? 8 : parts.whole.length >= 5 ? 4 : 0
  if (!shift) return `${parts.sign}${groupDigits(parts.whole)}${parts.fraction ? `.${parts.fraction}` : ''}`
  // 从源端十进制字符串精确缩放，显示舍入不影响原始成交量。
  const digits = BigInt(parts.whole + parts.fraction)
  const rounded = (power: number) => { const denominator = 10n ** BigInt(parts.fraction.length + power); return (digits * 100n + denominator / 2n) / denominator }
  let result = rounded(shift)
  if (shift === 4 && result >= 1_000_000n) { shift = 8; result = rounded(shift) }
  const decimal = String(result % 100n).padStart(2, '0').replace(/0+$/, '')
  return `${parts.sign}${groupDigits(String(result / 100n))}${decimal ? `.${decimal}` : ''} ${shift === 8 ? '亿' : '万'}`
}
function sizePanes() {
  const factors = props.points ? [6, 2, 3] : [4, 1]
  chart?.panes().forEach((pane, index) => pane.setStretchFactor(factors[index] || 1))
}
function renderIndicator() {
  if (!chart || !props.points) return
  for (const series of indicatorSeries) chart.removeSeries(series)
  indicatorSeries = []
  const add = (key: keyof Omit<IndicatorPoint, 'date'>, color: string, histogram = false) => {
    const series = histogram ? chart!.addSeries(HistogramSeries, {}, 2) : chart!.addSeries(LineSeries, { color, lineWidth: 2 }, 2)
    series.setData(props.points!.map(point => point[key] === null ? { time: chartKey(point) } : { time: chartKey(point), value: Number(point[key]), ...(histogram ? { color: Number(point[key]) >= 0 ? '#d03050' : '#16804a' } : {}) }))
    indicatorSeries.push(series)
  }
  if (active.value === 'macd') { add('macd', '#dc2626', true); add('dif', '#2563eb'); add('dea', '#d97706') }
  else if (active.value === 'kdj') { add('k', '#2563eb'); add('d', '#d97706'); add('j', '#9333ea') }
  else if (active.value === 'atr') add('atr', '#9333ea')
  else if (props.extraPoints) {
    const series = chart.addSeries(LineSeries, { color: '#0f766e', lineWidth: 2 }, 2)
    series.setData(props.extraPoints.map(point => point.rsi === null ? { time: chartKey(point) } : { time: chartKey(point), value: Number(point.rsi) }))
    // 30/70 仅为常见参考线，不是买卖信号。
    for (const price of [30, 70]) series.createPriceLine({ price, color: '#94a3b8', lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: '' })
    indicatorSeries.push(series)
  }
  sizePanes()
}

function renderNine() {
  if (!nineMarkers) return
  if (!showNine.value) { nineMarkers.setMarkers([]); return }
  const { sell, buy } = nineCounts.value
  const markers: SeriesMarker<Time>[] = []
  props.bars.forEach((bar, index) => {
    // 只标完成 9 根的计数：1–8 属于过程，全标会让图面变成数字墙。
    if (sell[index] === 9) markers.push({ time: chartKey(bar), position: 'aboveBar', color: '#dc2626', shape: 'circle', text: '9' })
    else if (buy[index] === 9) markers.push({ time: chartKey(bar), position: 'belowBar', color: '#15803d', shape: 'circle', text: '9' })
  })
  nineMarkers.setMarkers(markers)
}

function renderDivergence() {
  if (!chart) return
  for (const series of divergenceSeries) chart.removeSeries(series)
  divergenceSeries = []
  if (!showDivergence.value) return
  const result = divergencePoints.value
  const draw = (items: Divergence[], color: string) => {
    for (const item of items) {
      const from = props.bars[item.fromIndex]
      const to = props.bars[item.toIndex]
      if (!from || !to) continue
      const series = chart!.addSeries(LineSeries, { color, lineWidth: 1, lineStyle: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false }, 0)
      series.setData([{ time: chartKey(from), value: item.fromPrice }, { time: chartKey(to), value: item.toPrice }])
      divergenceSeries.push(series)
    }
  }
  draw(result.bearish, '#dc2626')
  draw(result.bullish, '#15803d')
}

function renderLimits() {
  if (!candlesSeries) return
  for (const line of limitPriceLines) candlesSeries.removePriceLine(line)
  limitPriceLines = []
  const info = limitInfo.value
  if (!showLimit.value || !info) return
  limitPriceLines.push(
    candlesSeries.createPriceLine({ price: info.up, color: '#dc2626', lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: `涨停 ${info.percent}%` }),
    candlesSeries.createPriceLine({ price: info.prevClose, color: '#94a3b8', lineWidth: 1, lineStyle: 3, axisLabelVisible: true, title: '昨收' }),
    candlesSeries.createPriceLine({ price: info.down, color: '#15803d', lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: `跌停 ${info.percent}%` }),
  )
}

function refreshVolumeProfile() {
  if (!showVolumeProfile.value || !chart || !candlesSeries) {
    volumeBlocks.value = []
    volumeGuides.value = []
    return
  }
  const lastIndex = props.bars.length - 1
  const range = chart.timeScale().getVisibleLogicalRange()
  let from = range ? Math.max(0, Math.floor(range.from)) : 0
  let to = range ? Math.min(lastIndex, Math.ceil(range.to)) : lastIndex
  if (to < from) { from = 0; to = lastIndex }
  // 极端缩放时限制样本量，保证拖动仍然流畅。
  if (to - from > 400) from = to - 400
  const slice = props.bars.slice(from, to + 1).map(bar => ({
    open: Number(bar.open), high: Number(bar.high), low: Number(bar.low), close: Number(bar.close), volume: Number(bar.volume),
  }))
  const profile = volumeProfile(slice, 24)
  if (!profile) {
    volumeBlocks.value = []
    volumeGuides.value = []
    return
  }
  const layout = layoutVolumeProfile(profile, price => {
    const coordinate = candlesSeries!.priceToCoordinate(price)
    return coordinate == null || !Number.isFinite(coordinate) ? null : coordinate
  }, { maxWidth: (container.value?.clientWidth ?? 0) < 520 ? 48 : 88 })
  volumeBlocks.value = layout.blocks
  volumeGuides.value = layout.guides
  priceAxisWidth.value = chart.priceScale('right').width()
}

function scheduleVolumeProfile() {
  if (profileFrame) cancelAnimationFrame(profileFrame)
  profileFrame = requestAnimationFrame(() => {
    profileFrame = 0
    refreshVolumeProfile()
  })
}

watch(active, renderIndicator)
watch(showMa, value => ma?.applyOptions({ visible: value }))
watch(showBoll, value => bollSeries.forEach(series => series.applyOptions({ visible: value })))
watch(showNine, renderNine)
watch(showDivergence, renderDivergence)
watch(showLimit, renderLimits)
watch(showVolumeProfile, () => {
  if (showVolumeProfile.value) scheduleVolumeProfile()
  else {
    volumeBlocks.value = []
    volumeGuides.value = []
  }
})
watch(drawingKey, key => {
  drawings.value = readDrawings(key)
  drawingDraft.value = []
  drawingTool.value = null
  selectedDrawingId.value = null
  overlayRevision.value += 1
}, { immediate: true })
function persistDrawings() {
  return writeDrawings(drawingKey.value, drawings.value)
}
function activateDrawingTool(tool: DrawingTool) {
  if (!drawingKey.value) return
  selectedDrawingId.value = null
  drawingDraft.value = []
  drawingTool.value = drawingTool.value === tool ? null : tool
}
function cancelDrawing() {
  drawingTool.value = null
  drawingDraft.value = []
}
function serializedTime(time: Time): DrawingTime | null {
  if (typeof time === 'string' || typeof time === 'number') return time
  if (time && typeof time === 'object' && 'year' in time && 'month' in time && 'day' in time) {
    return `${time.year}-${String(time.month).padStart(2, '0')}-${String(time.day).padStart(2, '0')}`
  }
  return null
}
function handleDrawingClick(param: Parameters<NonNullable<Parameters<IChartApi['subscribeClick']>[0]>>[0]) {
  const tool = drawingTool.value
  if (!tool || param.point == null || param.time == null || !candlesSeries) return
  const time = serializedTime(param.time)
  const price = candlesSeries.coordinateToPrice(param.point.y)
  if (time == null || price == null || !Number.isFinite(price) || price <= 0) return
  drawingDraft.value = [...drawingDraft.value, { time, price: Number(price) }]
  if (drawingDraft.value.length < drawingAnchorCount(tool)) return
  const item: ChartDrawing = {
    id: globalThis.crypto?.randomUUID?.() ?? `drawing-${Date.now()}-${Math.random().toString(36).slice(2)}`,
    tool,
    anchors: drawingDraft.value,
    createdAt: Date.now(),
  }
  drawings.value = [...drawings.value, item].slice(-500)
  selectedDrawingId.value = item.id
  drawingTool.value = null
  drawingDraft.value = []
  persistDrawings()
  overlayRevision.value += 1
}
function beginDrawingDrag(id: string, event: PointerEvent, anchorIndex: number | null) {
  if (drawingTool.value || !chart || !candlesSeries) return
  event.stopPropagation()
  selectedDrawingId.value = id
  const item = drawings.value.find(drawing => drawing.id === id)
  const svg = container.value?.parentElement?.querySelector<SVGSVGElement>('.manual-drawing-overlay')
  if (!item || !svg || (anchorIndex != null && (anchorIndex < 0 || anchorIndex >= item.anchors.length))) return
  const bounds = svg.getBoundingClientRect()
  const anchors = item.anchors.map(anchor => ({ ...anchor }))
  if (anchors.some(anchor => chart!.timeScale().timeToCoordinate(anchor.time as Time) == null
    || candlesSeries!.priceToCoordinate(anchor.price) == null)) return
  drawingDrag = {
    id,
    pointerId: event.pointerId,
    startX: event.clientX - bounds.left,
    startY: event.clientY - bounds.top,
    anchors,
    anchorIndex,
  }
  try { svg.setPointerCapture(event.pointerId) } catch { /* DOM test doubles may not implement pointer capture */ }
}
function selectDrawing(id: string, event: PointerEvent) {
  beginDrawingDrag(id, event, null)
  measurementNote.value = drawings.value.find(item => item.id === id)?.note || ''
}
function selectDrawingFromList(id: string) {
  selectedDrawingId.value = id
  measurementNote.value = drawings.value.find(item => item.id === id)?.note || ''
  overlayRevision.value += 1
}
function saveMeasurementSnapshot() {
  if (!selectedDrawingId.value) return
  const item = drawings.value.find(drawing => drawing.id === selectedDrawingId.value && drawing.tool === 'measure')
  const stats = item ? measurementStats(item) : null
  if (!item || !stats) return
  drawings.value = drawings.value.map(drawing => drawing.id === item.id
    ? { ...drawing, note: measurementNote.value.trim().slice(0, 200), frozenStats: stats }
    : drawing)
  persistDrawings()
  overlayRevision.value += 1
}
function selectDrawingAnchor(id: string, anchorIndex: number, event: PointerEvent) {
  beginDrawingDrag(id, event, anchorIndex)
}
function moveDrawing(event: PointerEvent) {
  if (!drawingDrag || event.pointerId !== drawingDrag.pointerId || !chart || !candlesSeries || !container.value) return
  const svg = container.value.parentElement?.querySelector<SVGSVGElement>('.manual-drawing-overlay')
  if (!svg) return
  const bounds = svg.getBoundingClientRect()
  const dx = event.clientX - bounds.left - drawingDrag.startX
  const dy = event.clientY - bounds.top - drawingDrag.startY
  const moving = drawings.value.find(item => item.id === drawingDrag!.id)
  if (!moving) return
  const anchors = drawingDrag.anchors.map((anchor, index) => {
    if (drawingDrag!.anchorIndex != null && drawingDrag!.anchorIndex !== index) return anchor
    const originalX = chart!.timeScale().timeToCoordinate(anchor.time as Time)
    const originalY = candlesSeries!.priceToCoordinate(anchor.price)
    if (originalX == null || originalY == null) return null
    const price = candlesSeries!.coordinateToPrice(originalY + dy)
    const time = moving.tool === 'horizontal' ? anchor.time : serializedTime(chart!.timeScale().coordinateToTime(originalX + dx) as Time)
    return time == null || price == null || !Number.isFinite(price) || price <= 0
      ? null
      : { time, price: Number(price) }
  })
  if (anchors.some(anchor => anchor == null)) return
  drawings.value = drawings.value.map(item => item.id === drawingDrag!.id
    ? { ...item, anchors: anchors as DrawingAnchor[], frozenStats: undefined }
    : item)
  overlayRevision.value += 1
}
function finishDrawingDrag(event: PointerEvent) {
  if (!drawingDrag || event.pointerId !== drawingDrag.pointerId) return
  const svg = container.value?.parentElement?.querySelector<SVGSVGElement>('.manual-drawing-overlay')
  try { svg?.releasePointerCapture(event.pointerId) } catch { /* DOM test doubles may not implement pointer capture */ }
  drawingDrag = null
  persistDrawings()
}
function deleteSelectedDrawing() {
  if (!selectedDrawingId.value) return
  drawings.value = drawings.value.filter(item => item.id !== selectedDrawingId.value)
  selectedDrawingId.value = null
  persistDrawings()
  overlayRevision.value += 1
}
function undoDrawing() {
  if (drawingDraft.value.length) {
    drawingDraft.value = drawingDraft.value.slice(0, -1)
    return
  }
  if (!drawings.value.length) return
  const last = drawings.value.at(-1)!
  drawings.value = drawings.value.slice(0, -1)
  if (selectedDrawingId.value === last.id) selectedDrawingId.value = null
  persistDrawings()
  overlayRevision.value += 1
}
function clearDrawings() {
  if (!drawings.value.length || !window.confirm('删除当前证券与周期下保存的全部手绘标注？')) return
  drawings.value = []
  selectedDrawingId.value = null
  persistDrawings()
  overlayRevision.value += 1
}
onMounted(() => {
  if (!container.value) return
  chart = createChart(container.value, {
    height, width: container.value.clientWidth,
    layout: { background: { type: ColorType.Solid, color: '#ffffff' }, textColor: '#334155', attributionLogo: true },
    grid: { vertLines: { color: '#f1f5f9' }, horzLines: { color: '#f1f5f9' } },
    crosshair: {
      vertLine: { color: '#94a3b8', width: 1, style: 2, labelBackgroundColor: '#1e293b' },
      horzLine: { color: '#94a3b8', width: 1, style: 2, labelBackgroundColor: '#1e293b' },
    },
    rightPriceScale: { borderColor: '#e2e8f0' },
    timeScale: { timeVisible: props.period === 'm15', borderColor: '#e2e8f0', ...(props.period === 'm15' ? { tickMarkFormatter: (time: Time) => typeof time === 'number' ? shanghaiShortTime(time) : String(time) } : {}) },
    ...(props.period === 'm15' ? { localization: { timeFormatter: (time: Time) => typeof time === 'number' ? shanghaiTime(time) : String(time) } } : {}),
  })
  const candles = chart.addSeries(CandlestickSeries, { upColor: '#dc2626', downColor: '#15803d', wickUpColor: '#dc2626', wickDownColor: '#15803d', borderVisible: false })
  candlesSeries = candles
  nineMarkers = createSeriesMarkers(candles, [])
  const volume = chart.addSeries(HistogramSeries, { priceFormat: { type: 'custom', minMove: 1, formatter: compactVolume } }, 1)
  candles.setData(props.bars.map(bar => ({ time: chartKey(bar), open: Number(bar.open), high: Number(bar.high), low: Number(bar.low), close: Number(bar.close) })))
  volume.setData(props.bars.map(bar => ({ time: chartKey(bar), value: Number(bar.volume), color: Number(bar.close) >= Number(bar.open) ? 'rgba(220, 38, 38, 0.36)' : 'rgba(21, 128, 61, 0.36)' })))
  chart.panes()[1]?.setHeight(100)
  if (props.points) {
    ma = chart.addSeries(LineSeries, { color: '#d97706', lineWidth: 2 }, 0)
    ma.setData(props.points.map(point => point.ma === null ? { time: chartKey(point) } : { time: chartKey(point), value: Number(point.ma) }))
    if (props.extraPoints) {
      for (const [key, color] of [['boll_upper', '#64748b'], ['boll_mid', '#0f766e'], ['boll_lower', '#64748b']] as const) {
        const series = chart.addSeries(LineSeries, { color, lineWidth: 1, lastValueVisible: false, priceLineVisible: false }, 0)
        series.setData(props.extraPoints.map(point => point[key] === null ? { time: chartKey(point) } : { time: chartKey(point), value: Number(point[key]) }))
        bollSeries.push(series)
      }
    }
    renderIndicator()
  }
  renderNine()
  renderDivergence()
  renderLimits()
  overlayWidth.value = container.value.clientWidth
  chart.subscribeClick(handleDrawingClick)
  const byDate = new Map(props.bars.map(bar => [chartKey(bar), bar]))
  chart.subscribeCrosshairMove(event => {
    const time = event.time
    const date = typeof time === 'string' || typeof time === 'number' ? time : typeof time === 'object' ? `${time.year}-${String(time.month).padStart(2, '0')}-${String(time.day).padStart(2, '0')}` : ''
    selected.value = byDate.get(date) || props.bars.at(-1) || null
  })
  sizePanes()
  chart.timeScale().fitContent()
  overlayRevision.value += 1
  observer = new ResizeObserver(() => {
    if (!container.value) return
    overlayWidth.value = container.value.clientWidth
    chart?.resize(container.value.clientWidth, height)
    scheduleVolumeProfile()
    overlayRevision.value += 1
  })
  observer.observe(container.value)
  chart.timeScale().subscribeVisibleLogicalRangeChange(() => {
    scheduleVolumeProfile()
    overlayRevision.value += 1
  })
  refreshVolumeProfile()
})
onBeforeUnmount(() => {
  if (profileFrame) cancelAnimationFrame(profileFrame)
  profileFrame = 0
  observer?.disconnect()
  chart?.remove()
  chart = undefined
  candlesSeries = undefined
  nineMarkers = undefined
})
function fit() { chart?.timeScale().fitContent() }
function triggerQuickAlert(price?: number | string | null) {
  const num = Number(price)
  if (!Number.isFinite(num) || num <= 0) return
  emit('quick-alert', num.toFixed(4).replace(/\.?0+$/, ''))
}
function handleCanvasDblClick(event: MouseEvent) {
  if (drawingTool.value) return
  if (!container.value) return
  const rect = container.value.getBoundingClientRect()
  const y = event.clientY - rect.top
  const converted = candlesSeries?.coordinateToPrice(y)
  if (converted != null && Number.isFinite(Number(converted)) && Number(converted) > 0) {
    triggerQuickAlert(Number(converted))
    return
  }
  if (selected.value?.close) triggerQuickAlert(selected.value.close)
}
</script>
<template>
  <div class="history-chart">
    <div v-if="bars.length" class="hc-top-bar">
      <p class="indicator-legend">
        <template v-if="points">主图：MA {{ parameters?.ma_period }}<template v-if="extraPoints"> · BOLL {{ extraParameters?.boll_period }}/{{ extraParameters?.boll_multiplier }}</template> · 成交量 · 副图：{{ active.toUpperCase() }}</template>
        <template v-else>仅 K 线与增强图层（未加载指标）</template>
      </p>
      <div class="indicator-layers">
        <template v-if="points">
          <label class="hc-check"><input v-model="showMa" type="checkbox" /> MA {{ parameters?.ma_period }}</label>
          <label v-if="extraPoints" class="hc-check"><input v-model="showBoll" type="checkbox" aria-label="显示 BOLL" /> BOLL {{ extraParameters?.boll_period }}</label>
          <span class="hc-divider" aria-hidden="true" />
        </template>
        <label class="hc-check" title="收盘价与 4 根前收盘连续比较，完成 9 根时标记"><input v-model="showNine" type="checkbox" data-testid="layer-nine" /> 九转</label>
        <label v-if="divergenceCount" class="hc-check" :title="`价格与 DIF 背离：顶 ${divergencePoints.bearish.length} 处 / 底 ${divergencePoints.bullish.length} 处`"><input v-model="showDivergence" type="checkbox" data-testid="layer-divergence" /> 背离 {{ divergenceCount }}</label>
        <label class="hc-check" title="当前可见区间的成交量分布（70% 成交集中区）"><input v-model="showVolumeProfile" type="checkbox" data-testid="layer-vpvr" /> 量分布</label>
        <label v-if="limitInfo" class="hc-check" :title="`以昨收 ${limitInfo.prevClose} 为锚，涨跌停 ±${limitInfo.percent}%；ST 股需人工核对`"><input v-model="showLimit" type="checkbox" data-testid="layer-limit" /> 涨跌停 {{ limitInfo.percent }}%</label>
        <span class="hc-divider" aria-hidden="true" />
        <div class="drawing-tools" role="group" aria-label="K线手绘工具">
          <button type="button" data-testid="draw-horizontal" :disabled="!symbol" :aria-pressed="drawingTool === 'horizontal'" @click="activateDrawingTool('horizontal')">水平线</button>
          <button type="button" data-testid="draw-trendline" :disabled="!symbol" :aria-pressed="drawingTool === 'trendline'" @click="activateDrawingTool('trendline')">趋势线</button>
          <button type="button" data-testid="draw-rectangle" :disabled="!symbol" :aria-pressed="drawingTool === 'rectangle'" @click="activateDrawingTool('rectangle')">区间框</button>
          <button type="button" data-testid="draw-measure" :disabled="!symbol" :aria-pressed="drawingTool === 'measure'" @click="activateDrawingTool('measure')">区间测量</button>
          <button type="button" data-testid="draw-fibonacci" :disabled="!symbol" :aria-pressed="drawingTool === 'fibonacci'" @click="activateDrawingTool('fibonacci')">Fib回撤</button>
          <button type="button" data-testid="draw-undo" :disabled="!drawings.length && !drawingDraft.length" @click="undoDrawing">撤销</button>
          <button type="button" data-testid="draw-delete" :disabled="!selectedDrawingId" @click="deleteSelectedDrawing">删除选中</button>
          <button type="button" data-testid="draw-clear" :disabled="!drawings.length" @click="clearDrawings">清空</button>
          <button v-if="drawingTool" type="button" data-testid="draw-cancel" @click="cancelDrawing">取消{{ drawingDraft.length ? `（已点 ${drawingDraft.length}/${drawingAnchorCount(drawingTool)}）` : '' }}</button>
          <span v-if="drawingTool" class="drawing-hint">{{ drawingTool === 'horizontal' ? '单击图表设置价位' : drawingTool === 'trendline' ? '依次单击起点和终点' : drawingTool === 'measure' ? '依次单击起点和终点' : drawingTool === 'fibonacci' ? '依次单击回撤区间两端' : '依次单击区间两角' }}</span>
          <div v-if="drawings.some(item => item.tool === 'measure')" class="measurement-snapshots" role="group" aria-label="保存的区间测量">
            <span class="drawing-hint">测量：</span>
            <button v-for="(item, index) in drawings.filter(drawing => drawing.tool === 'measure')" :key="item.id" type="button" :data-testid="`measurement-snapshot-${index}`" :aria-pressed="selectedDrawingId === item.id" @click="selectDrawingFromList(item.id)">
              {{ item.frozenStats ? item.frozenStats.percent : measurementStats(item)?.percent || '区间' }}{{ item.note ? ` · ${item.note}` : '' }}
            </button>
          </div>
          <div v-if="drawings.find(item => item.id === selectedDrawingId && item.tool === 'measure')" class="measurement-save">
            <input v-model="measurementNote" maxlength="200" aria-label="测量备注" placeholder="给区间测量添加备注（可选）" />
            <button type="button" data-testid="save-measurement" @click="saveMeasurementSnapshot">保存测量快照</button>
          </div>
        </div>
        <div v-if="points" class="hc-tabs" role="tablist" :aria-label="period === 'm15' ? '15分钟指标图层' : '日线指标图层'">
          <button v-for="tab in tabs" :key="tab" type="button" role="tab" :aria-selected="active === tab" @click="active = tab">{{ tab.toUpperCase() }}</button>
        </div>
      </div>
    </div>

    <div v-if="selected" class="history-readout" aria-live="polite" data-testid="history-ohlcv-readout">
      <strong class="hc-time">{{ displayTime(selected) }}</strong>
      <span class="hc-kv">开 <b>{{ selected.open }}</b></span>
      <span class="hc-kv">高 <b class="up-txt">{{ selected.high }}</b></span>
      <span class="hc-kv">低 <b class="down-txt">{{ selected.low }}</b></span>
      <span class="hc-kv">收 <b :class="barMetrics ? `${barMetrics.cls}-txt` : ''">{{ selected.close }}</b></span>
      <span v-if="barMetrics" class="tr-pill" :class="barMetrics.cls" data-testid="history-bar-change">{{ barMetrics.changeText }}</span>
      <span v-if="barMetrics" class="hc-kv">振幅 <b>{{ barMetrics.ampText }}</b></span>
      <span class="volume-readout" :title="`完整数值：${fullVolume(selected.volume)}；源端原值：${selected.volume}`">成交量 {{ showRawVolume ? fullVolume(selected.volume) : compactVolume(selected.volume) }}</span>
      <button type="button" class="volume-format" :aria-pressed="showRawVolume" @click="showRawVolume = !showRawVolume">{{ showRawVolume ? '简写显示' : '完整数值' }}</button>
      <button type="button" class="quick-alert-btn" data-testid="chart-quick-alert-btn" title="以当前收盘价快速创建价格穿越观察预警（也可直接双击K线图价格位置）" @click="triggerQuickAlert(selected.close)">设价格预警</button>
    </div>

    <div v-if="selectedPoint" class="indicator-readout" aria-live="polite">
      <span v-if="showMa" class="hc-ind-tag ma">MA {{ selectedPoint.ma ?? '预热不足' }}</span>
      <span v-for="key in indicatorKeys" :key="key" class="hc-ind-tag">{{ key.toUpperCase() }} {{ selectedPoint[key] ?? '预热不足' }}</span>
      <template v-if="selectedExtra">
        <span v-if="active === 'rsi'" class="hc-ind-tag rsi">RSI {{ selectedExtra.rsi ?? '预热不足' }}</span>
        <template v-if="showBoll">
          <span class="hc-ind-tag boll">BOLL上 {{ selectedExtra.boll_upper ?? '预热不足' }}</span>
          <span class="hc-ind-tag boll">中 {{ selectedExtra.boll_mid ?? '预热不足' }}</span>
          <span class="hc-ind-tag boll">下 {{ selectedExtra.boll_lower ?? '预热不足' }}</span>
        </template>
      </template>
    </div>

    <div class="hc-canvas-frame">
      <div ref="container" class="chart-canvas" :style="{ height: `${height}px` }" :aria-label="period === 'm15' ? '历史15分钟与原始成交量图' : '历史日线与原始成交量图'" @dblclick="handleCanvasDblClick" />
      <svg v-if="drawings.length || drawingDraft.length" class="manual-drawing-overlay" :width="overlayWidth" :height="height" :viewBox="`0 0 ${overlayWidth} ${height}`" aria-label="K线个人手绘标注" @pointermove="moveDrawing" @pointerup="finishDrawingDrag" @pointercancel="finishDrawingDrag">
        <g v-for="item in renderedDrawings" :key="item.id" class="manual-drawing" @pointerdown.stop="selectDrawing(item.id, $event)">
          <line v-if="item.tool === 'horizontal' || item.tool === 'trendline' || item.tool === 'measure'" :x1="item.x1" :y1="item.y1" :x2="item.x2" :y2="item.tool === 'horizontal' ? item.y1 : item.y2" :stroke="item.color" :stroke-width="item.selected ? 3 : 2" stroke-dasharray="6 3" vector-effect="non-scaling-stroke" />
          <rect v-else :x="item.left" :y="item.top" :width="item.width" :height="item.height" :stroke="item.color" :fill="item.color" :fill-opacity="item.selected ? 0.18 : 0.08" :stroke-width="item.selected ? 3 : 2" stroke-dasharray="6 3" vector-effect="non-scaling-stroke" />
          <g v-if="item.tool === 'fibonacci'" class="fib-levels" aria-label="Fib回撤参考位">
            <g v-for="level in item.fibLevels" :key="`${item.id}-fib-${level.ratio}`">
              <line :x1="Math.min(item.x1, item.x2)" :y1="Number(level.y)" :x2="Math.max(item.x1, item.x2)" :y2="Number(level.y)" :stroke="item.color" :stroke-opacity="item.selected ? 0.85 : 0.55" stroke-width="1" stroke-dasharray="4 3" vector-effect="non-scaling-stroke" />
              <text :x="Math.min(Math.max(item.x1, item.x2) + 5, overlayWidth - 64)" :y="Number(level.y) - 3">{{ (level.ratio * 100).toFixed(1).replace('.0', '') }}% · {{ Number(level.price).toFixed(2) }}</text>
            </g>
          </g>
          <g v-if="item.measure" class="measure-label" :class="item.measure.direction" :transform="`translate(${item.labelX},${item.labelY})`">
            <rect x="0" y="-14" width="196" height="36" rx="5" />
            <text x="7" y="0">{{ item.measure.difference }} ({{ item.measure.percent }})</text>
            <text x="7" y="14">{{ item.measure.barCount }} 根K · 量 {{ item.measure.volume }}</text>
          </g>
          <circle v-for="(point, anchorIndex) in item.selected && item.tool !== 'horizontal' ? item.anchorPoints : []" :key="`${item.id}-anchor-${anchorIndex}`" :data-testid="`drawing-anchor-${anchorIndex}`" :cx="point.x" :cy="point.y" r="6" fill="#ffffff" :stroke="item.color" stroke-width="2" vector-effect="non-scaling-stroke" class="drawing-anchor" @pointerdown.stop="selectDrawingAnchor(item.id, anchorIndex, $event)" />
        </g>
        <circle v-for="(point, index) in renderedDraft" :key="`draft-${index}`" :cx="point.x" :cy="point.y" r="4" fill="#0f172a" stroke="#ffffff" stroke-width="2" />
      </svg>
      <ChartVolumeProfile v-if="showVolumeProfile && volumeBlocks.length" :blocks="volumeBlocks" :guides="volumeGuides" :axis-width="priceAxisWidth" />
    </div>

    <div class="chart-caption">
      <span>红涨绿跌 · 支持缩放、拖拽、悬停读数与<strong>双击价格线设预警</strong> · 成交量可切完整数值</span>
      <span v-if="showNine || showDivergence || showVolumeProfile || (showLimit && limitInfo)" class="hc-enhance-note">九转/背离/量分布/涨跌停均为观察辅助，不构成买卖建议</span>
      <span v-if="drawings.length || drawingTool" class="hc-enhance-note">个人手绘标注仅保存在当前浏览器，不是行情信号</span>
      <button type="button" @click="fit">适应全部数据</button>
    </div>
    <p class="chart-notice"><a href="https://www.tradingview.com/" target="_blank" rel="noopener noreferrer">TradingView</a> · TradingView Lightweight Charts™ Copyright (с) 2025 TradingView, Inc. https://www.tradingview.com/</p>
  </div>
</template>
<style scoped>
.history-chart { background: #fff; color: #1e293b; min-width: 0; display: grid; gap: 8px; }
.hc-top-bar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; padding-bottom: 6px; border-bottom: 1px solid #eef2f7; }
.indicator-legend { font-size: 12px; color: #64748b; margin: 0; }
.indicator-layers { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; padding: 0; }
.hc-check { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; color: #334155; cursor: pointer; }
.hc-divider { width: 1px; height: 14px; background: #e2e8f0; }
.drawing-tools { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 4px; }
.drawing-tools button { padding: 3px 7px; border: 1px solid #cbd5e1; border-radius: 6px; background: #fff; color: #334155; font-size: 11px; }
.drawing-tools button[aria-pressed='true'] { border-color: #2563eb; background: #eff6ff; color: #1d4ed8; }
.drawing-tools button:disabled { opacity: .45; cursor: not-allowed; }
.measurement-snapshots, .measurement-save { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 5px; }
.measurement-save input { width: 190px; max-width: 45vw; padding: 4px 7px; border: 1px solid #cbd5e1; border-radius: 5px; color: #334155; font-size: 11px; }
.manual-drawing-overlay { position: absolute; inset: 0; z-index: 3; overflow: visible; pointer-events: none; }
.manual-drawing { cursor: grab; pointer-events: visiblePainted; }
.manual-drawing:active { cursor: grabbing; }
.manual-drawing line, .manual-drawing rect { pointer-events: visiblePainted; }
.drawing-anchor { cursor: crosshair; pointer-events: all; }
.fib-levels { pointer-events: none; font: 9px system-ui, sans-serif; }
.fib-levels text { fill: #9d174d; paint-order: stroke; stroke: #fff; stroke-width: 3px; stroke-linejoin: round; }
.measure-label { pointer-events: none; font: 10px system-ui, sans-serif; }
.measure-label rect { fill: #ffffff; fill-opacity: .94; stroke: #0891b2; stroke-width: 1; }
.measure-label text { fill: #0f172a; }
.measure-label.up rect { stroke: #dc2626; }
.measure-label.down rect { stroke: #15803d; }
.measure-label.up text { fill: #b91c1c; }
.measure-label.down text { fill: #166534; }
.hc-tabs { display: inline-flex; padding: 2px; border-radius: 8px; background: #f1f5f9; gap: 2px; }
.hc-tabs button { border: 0; background: transparent; padding: 4px 10px; border-radius: 6px; font-size: 12px; font-weight: 600; color: #475569; }
.hc-tabs button[aria-selected='true'] { background: #ffffff; color: #2563eb; box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08); }

.history-readout { display: flex; flex-wrap: wrap; gap: 10px 14px; align-items: center; padding: 9px 12px; border-radius: 10px; background: #f8fafd; border: 1px solid #e4eaf3; font-size: 12px; font-variant-numeric: tabular-nums; }
.hc-time { color: #0f172a; font-weight: 700; }
.hc-kv { color: #64748b; }
.hc-kv b { color: #0f172a; font-weight: 650; margin-left: 3px; }
.up-txt { color: #dc2626 !important; }
.down-txt { color: #15803d !important; }
.volume-readout { color: #475569; }
.quick-alert-btn { margin-left: auto; border: 1px solid #bfdbfe; background: #eff6ff; color: #1d4ed8; padding: 3px 9px; border-radius: 6px; font-size: 11px; font-weight: 600; cursor: pointer; }
.quick-alert-btn:hover { background: #dbeafe; }

.indicator-readout { display: flex; flex-wrap: wrap; gap: 6px 10px; align-items: center; padding: 2px 2px; font-size: 11px; font-variant-numeric: tabular-nums; }
.hc-ind-tag { padding: 2px 8px; border-radius: 6px; background: #f1f5f9; color: #334155; font-weight: 500; }
.hc-ind-tag.ma { background: #fef3c7; color: #92400e; }
.hc-ind-tag.rsi { background: #ccfbf1; color: #115e59; }
.hc-ind-tag.boll { background: #f1f5f9; color: #475569; }

.hc-canvas-frame { position: relative; border: 1px solid #e4eaf3; border-radius: 12px; overflow: hidden; background: #ffffff; }
.chart-canvas { width: 100%; }
.chart-caption { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px; font-size: 12px; color: #64748b; padding: 4px 0; }
.hc-enhance-note { font-size: 11px; color: #94a3b8; }
.chart-notice { font-size: 11px; color: #94a3b8; overflow-wrap: anywhere; margin: 0; }
button { cursor: pointer; padding: 5px 10px; background: #ffffff; border: 1px solid #d3deec; border-radius: 7px; color: #334155; font-size: 12px; font-weight: 500; }
button:hover { background: #f8fafd; border-color: #94a3b8; }
</style>
