<script setup lang="ts">
/** 币股 K 线蜡烛图（专业行情画布）。
 *
 * 只做展示：源端毫秒时间戳按确定换算为 UTC 秒，坐标轴与读数转北京时间；
 * 不计算指标、不生成信号、不补零（缺失成交量跳过该柱）、不推断最后一根是否收盘。
 * 涨红跌绿按 A 股习惯；成交量支持万/亿简写与完整数值切换，源端原值保留在悬浮提示。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  HistogramSeries,
  LineStyle,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type Time,
} from 'lightweight-charts'
import {
  barMetrics,
  formatAxisTick,
  formatCompactVolume,
  formatFullVolume,
  formatReadoutTime,
  inferPricePrecision,
} from '../candleFormat'
import type { ExchangeCandleBar } from '../types'

const props = defineProps<{ bars: ExchangeCandleBar[]; interval: string }>()
const container = ref<HTMLDivElement>()
const selected = ref<ExchangeCandleBar | null>(props.bars.at(-1) ?? null)
const showRawVolume = ref(false)
const CHART_HEIGHT = 480

let chart: IChartApi | undefined
let candleSeries: ISeriesApi<'Candlestick'> | undefined
let volumeSeries: ISeriesApi<'Histogram'> | undefined
let observer: ResizeObserver | undefined
let barIndex = new Map<number, ExchangeCandleBar>()

function chartKey(bar: ExchangeCandleBar): number {
  return Math.floor(Number(bar.open_time_raw) / 1000)
}

const activeBar = computed(() => selected.value ?? props.bars.at(-1) ?? null)
const activeMetrics = computed(() => (activeBar.value ? barMetrics(activeBar.value) : null))
const activeTimeText = computed(() =>
  activeBar.value ? formatReadoutTime(chartKey(activeBar.value), props.interval) : '',
)
const activeVolumeText = computed(() => {
  const raw = activeBar.value?.volume
  if (raw == null) return '—'
  return showRawVolume.value ? formatFullVolume(raw) : formatCompactVolume(raw)
})
const activeVolumeTitle = computed(() => {
  const raw = activeBar.value?.volume
  if (raw == null) return '该根 K 线源端未提供成交量（不补零）'
  return `完整数值：${formatFullVolume(raw)}；源端原值：${raw}`
})

function applyTimeAxisOptions() {
  if (!chart) return
  const currentInterval = props.interval
  chart.applyOptions({
    timeScale: {
      timeVisible: currentInterval !== '1d',
      secondsVisible: false,
      borderColor: '#dce3eb',
      rightOffset: 4,
      barSpacing: currentInterval === '1d' ? 9 : 8,
      minBarSpacing: 3,
      tickMarkFormatter: (time: Time) =>
        typeof time === 'number' ? formatAxisTick(time, currentInterval) : String(time),
    },
    localization: {
      timeFormatter: (time: Time) =>
        typeof time === 'number' ? formatReadoutTime(time, currentInterval) : String(time),
    },
  })
}

function sizePanes() {
  const panes = chart?.panes()
  if (!panes || panes.length < 2) return
  panes[0]?.setStretchFactor(4)
  panes[1]?.setStretchFactor(1)
}

function draw() {
  if (!chart || !candleSeries || !volumeSeries) return
  barIndex = new Map(props.bars.map(bar => [chartKey(bar), bar]))
  selected.value = props.bars.at(-1) ?? null

  const { precision, minMove } = inferPricePrecision(props.bars)
  candleSeries.applyOptions({
    priceFormat: { type: 'price', precision, minMove },
  })
  candleSeries.setData(
    props.bars.map(bar => ({
      time: chartKey(bar) as Time,
      open: Number(bar.open),
      high: Number(bar.high),
      low: Number(bar.low),
      close: Number(bar.close),
    })),
  )
  // 缺失成交量不补零：直接跳过该柱；半透明涨红跌绿避免抢主图蜡烛视觉。
  volumeSeries.setData(
    props.bars
      .filter(bar => bar.volume != null)
      .map(bar => ({
        time: chartKey(bar) as Time,
        value: Number(bar.volume),
        color: Number(bar.close) >= Number(bar.open) ? 'rgba(208, 48, 80, 0.58)' : 'rgba(22, 128, 74, 0.58)',
      })),
  )
  applyTimeAxisOptions()
  sizePanes()
  chart.timeScale().fitContent()
}

function fit() {
  chart?.timeScale().fitContent()
}

onMounted(() => {
  if (!container.value) return
  chart = createChart(container.value, {
    height: CHART_HEIGHT,
    width: container.value.clientWidth || 640,
    layout: {
      background: { type: ColorType.Solid, color: '#ffffff' },
      textColor: '#334155',
      fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif',
      fontSize: 12,
      attributionLogo: true,
    },
    grid: {
      vertLines: { color: '#f1f5f9' },
      horzLines: { color: '#f1f5f9' },
    },
    crosshair: {
      mode: CrosshairMode.Normal,
      vertLine: {
        color: '#94a3b8',
        width: 1,
        style: LineStyle.Dashed,
        labelBackgroundColor: '#334155',
      },
      horzLine: {
        color: '#94a3b8',
        width: 1,
        style: LineStyle.Dashed,
        labelBackgroundColor: '#334155',
      },
    },
    rightPriceScale: {
      borderColor: '#dce3eb',
      scaleMargins: { top: 0.08, bottom: 0.06 },
    },
    timeScale: {
      borderColor: '#dce3eb',
      rightOffset: 4,
    },
  })

  candleSeries = chart.addSeries(CandlestickSeries, {
    upColor: '#d03050',
    downColor: '#16804a',
    borderUpColor: '#d03050',
    borderDownColor: '#16804a',
    wickUpColor: '#d03050',
    wickDownColor: '#16804a',
    borderVisible: true,
    priceLineColor: '#2563eb',
    priceLineStyle: LineStyle.Dotted,
  })

  volumeSeries = chart.addSeries(
    HistogramSeries,
    {
      priceFormat: {
        type: 'custom',
        minMove: 0.01,
        formatter: (value: number) => formatCompactVolume(value),
      },
      priceLineVisible: false,
      lastValueVisible: false,
    },
    1,
  )
  chart.panes()[1]?.setHeight(96)

  chart.subscribeCrosshairMove(event => {
    const t = event.time
    if (typeof t === 'number' && barIndex.has(t)) {
      selected.value = barIndex.get(t) ?? null
    } else {
      selected.value = props.bars.at(-1) ?? null
    }
  })

  draw()
  observer = new ResizeObserver(() => {
    if (container.value && container.value.clientWidth > 0) {
      chart?.resize(container.value.clientWidth, CHART_HEIGHT)
    }
  })
  observer.observe(container.value)
})

watch(() => [props.bars, props.interval], draw)
onBeforeUnmount(() => {
  observer?.disconnect()
  chart?.remove()
  chart = undefined
})
</script>

<template>
  <div class="cx-chart-shell">
    <div v-if="activeBar && activeMetrics" class="cx-readout" data-testid="cx-candle-readout" aria-live="polite">
      <strong class="cx-readout-time">{{ activeTimeText }}</strong>
      <span>开 <b>{{ activeBar.open }}</b></span>
      <span>高 <b class="tone-up">{{ activeBar.high }}</b></span>
      <span>低 <b class="tone-down">{{ activeBar.low }}</b></span>
      <span>收 <b :class="`tone-${activeMetrics.direction}`">{{ activeBar.close }}</b></span>
      <span :class="`cx-readout-change tone-${activeMetrics.direction}`">
        本根 {{ activeMetrics.changeText }}（{{ activeMetrics.pctText }}）
      </span>
      <span>振幅 <b>{{ activeMetrics.amplitudeText }}</b></span>
      <span class="cx-readout-volume" :title="activeVolumeTitle">
        成交量 <b>{{ activeVolumeText }}</b>
      </span>
      <button
        v-if="activeBar.volume != null"
        type="button"
        class="cx-mini-btn"
        :aria-pressed="showRawVolume"
        @click="showRawVolume = !showRawVolume"
      >
        {{ showRawVolume ? '简写显示' : '完整数值' }}
      </button>
    </div>

    <div class="cx-canvas-frame">
      <div
        ref="container"
        class="cx-candle-chart"
        data-testid="cx-candle-chart"
        :style="{ height: `${CHART_HEIGHT}px` }"
        :aria-label="`${interval} K 线与成交量，源端时点按北京时间显示`"
      />
    </div>

    <div class="cx-chart-footer">
      <span>红涨绿跌 · 悬停查单根 OHLCV，滚轮缩放、拖拽平移 · 成交量默认万/亿简写（源端单位未核验）</span>
      <button type="button" class="cx-mini-btn" data-testid="cx-candle-fit" @click="fit">适应全部数据</button>
    </div>
  </div>
</template>

<style scoped>
.cx-chart-shell { min-width: 0; }
.cx-readout {
  display: flex; flex-wrap: wrap; align-items: center; gap: 6px 14px;
  padding: 8px 12px; margin-bottom: 8px;
  border: 1px solid #e2e8f0; border-radius: 6px; background: #f8fafc;
  font-size: 12px; color: #475569; font-variant-numeric: tabular-nums;
}
.cx-readout-time { color: #0f172a; font-weight: 600; }
.cx-readout b { font-weight: 600; color: #1e293b; }
.cx-readout-change { font-weight: 600; }
.tone-up, .cx-readout b.tone-up { color: #d03050; }
.tone-down, .cx-readout b.tone-down { color: #16804a; }
.tone-flat, .cx-readout b.tone-flat { color: #475569; }
.cx-canvas-frame {
  border: 1px solid #e2e8f0; border-radius: 8px; overflow: hidden; background: #fff;
}
.cx-candle-chart { width: 100%; }
.cx-chart-footer {
  display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px 12px;
  padding: 8px 2px 0; font-size: 12px; color: #64748b;
}
.cx-mini-btn {
  padding: 3px 9px; border: 1px solid #cbd5e1; border-radius: 4px;
  background: #fff; color: #334155; font-size: 11px; cursor: pointer;
}
.cx-mini-btn:hover { border-color: #2563eb; color: #2563eb; }
</style>
