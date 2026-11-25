<script setup lang="ts">
/** 币股 K 线蜡烛图。
 *
 * 只做展示：源端毫秒时间戳按确定换算为 UTC 秒，坐标轴与读数转北京时间；
 * 不计算指标、不生成信号、不补零（缺失成交量跳过该柱）、不推断最后一根是否收盘。
 * 涨红跌绿按 A 股习惯。
 */
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  CandlestickSeries,
  ColorType,
  HistogramSeries,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type Time,
} from 'lightweight-charts'
import type { ExchangeCandleBar } from '../types'

const props = defineProps<{ bars: ExchangeCandleBar[]; interval: string }>()
const container = ref<HTMLDivElement>()
let chart: IChartApi | undefined
let candleSeries: ISeriesApi<'Candlestick'> | undefined
let volumeSeries: ISeriesApi<'Histogram'> | undefined
let observer: ResizeObserver | undefined

function chartKey(bar: ExchangeCandleBar): Time {
  return Math.floor(Number(bar.open_time_raw) / 1000) as Time
}
function shanghaiTime(value: number): string {
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).formatToParts(new Date(value * 1000))
  const get = (key: string) => parts.find(part => part.type === key)?.value
  return `${get('year')}/${get('month')}/${get('day')} ${get('hour')}:${get('minute')} GMT+8`
}
function draw() {
  if (!chart || !candleSeries || !volumeSeries) return
  candleSeries.setData(props.bars.map(bar => ({
    time: chartKey(bar), open: Number(bar.open), high: Number(bar.high),
    low: Number(bar.low), close: Number(bar.close),
  })))
  // 缺失成交量不补零：直接跳过该柱。
  volumeSeries.setData(props.bars.filter(bar => bar.volume != null).map(bar => ({
    time: chartKey(bar), value: Number(bar.volume),
    color: Number(bar.close) >= Number(bar.open) ? '#d03050' : '#16804a',
  })))
  chart.timeScale().fitContent()
}
onMounted(() => {
  if (!container.value) return
  chart = createChart(container.value, {
    height: 420, width: container.value.clientWidth,
    layout: { background: { type: ColorType.Solid, color: '#ffffff' }, textColor: '#273449' },
    grid: { vertLines: { color: '#edf1f5' }, horzLines: { color: '#edf1f5' } },
    timeScale: {
      timeVisible: props.interval !== '1d', borderColor: '#dce3eb',
      tickMarkFormatter: (time: Time) => typeof time === 'number' ? shanghaiTime(time).replace(' GMT+8', '') : String(time),
    },
    localization: { timeFormatter: (time: Time) => typeof time === 'number' ? shanghaiTime(time) : String(time) },
  })
  candleSeries = chart.addSeries(CandlestickSeries, {
    upColor: '#d03050', downColor: '#16804a', wickUpColor: '#d03050', wickDownColor: '#16804a', borderVisible: false,
  })
  volumeSeries = chart.addSeries(HistogramSeries, { priceFormat: { type: 'volume' } }, 1)
  chart.panes()[1]?.setHeight(90)
  draw()
  observer = new ResizeObserver(() => {
    if (container.value) chart?.applyOptions({ width: container.value.clientWidth })
  })
  observer.observe(container.value)
})
watch(() => props.bars, draw)
onBeforeUnmount(() => { observer?.disconnect(); chart?.remove() })
</script>

<template>
  <div ref="container" class="cx-candle-chart" data-testid="cx-candle-chart" :aria-label="`${interval} K 线，源端时点按北京时间显示`" />
</template>

<style scoped>
.cx-candle-chart { width: 100%; }
</style>
