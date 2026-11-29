<script setup lang="ts">
import { computed } from 'vue'
import type { SparklinePoint } from '../types'

const props = withDefaults(
  defineProps<{
    points: SparklinePoint[]
    symbol?: string
    changePercent?: string | null
    width?: number
    height?: number
  }>(),
  { symbol: '', changePercent: null, width: 92, height: 28 },
)

const closes = computed(() =>
  props.points
    .map(point => ({ date: point.date, close: Number(point.close) }))
    .filter(point => Number.isFinite(point.close)),
)

const trend = computed(() => {
  const values = closes.value
  if (values.length < 2) return 0
  return values[values.length - 1]!.close - values[0]!.close
})

const color = computed(() =>
  trend.value > 0 ? '#d03050' : trend.value < 0 ? '#16804a' : '#8a94a6',
)

// 纵轴按本段最高/最低自适应；横轴等距，不表示真实交易日间隔。
const geometry = computed(() => {
  const values = closes.value
  if (values.length < 2) return null
  const numbers = values.map(point => point.close)
  const min = Math.min(...numbers)
  const max = Math.max(...numbers)
  const span = max - min || 1
  const pad = 2
  const usableHeight = props.height - pad * 2
  const step = props.width / (values.length - 1)
  const line = values
    .map((point, index) => {
      const x = (index * step).toFixed(2)
      const y = (pad + ((max - point.close) / span) * usableHeight).toFixed(2)
      return `${index === 0 ? 'M' : 'L'}${x},${y}`
    })
    .join(' ')
  const area = `${line} L${props.width.toFixed(2)},${props.height} L0,${props.height} Z`
  return { line, area }
})

const title = computed(() => {
  const values = closes.value
  if (values.length < 2) return `${props.symbol} 近 N 日收盘走势暂不可用`
  const percent = props.changePercent
  const suffix = percent == null ? '区间涨跌幅未知' : `区间 ${Number(percent) >= 0 ? '+' : ''}${percent}%`
  return `${props.symbol} ${values.length} 个交易日收盘走势（${values[0]!.date} → ${values[values.length - 1]!.date}），${suffix}；仅形态观察，非实时`
})

const ariaLabel = computed(() => {
  const values = closes.value
  if (values.length < 2) return `${props.symbol} 近 N 日走势暂不可用`
  return `${props.symbol} 近 ${values.length} 个交易日收盘走势，区间涨跌幅 ${props.changePercent ?? '未知'}`
})
</script>

<template>
  <span class="quote-sparkline" :title="title" data-testid="quote-sparkline-svg">
    <svg
      v-if="geometry"
      :width="width"
      :height="height"
      :viewBox="`0 0 ${width} ${height}`"
      role="img"
      :aria-label="ariaLabel"
      focusable="false"
    >
      <path :d="geometry.area" :fill="color" fill-opacity="0.1" />
      <path :d="geometry.line" fill="none" :stroke="color" stroke-width="1.4" stroke-linejoin="round" stroke-linecap="round" />
    </svg>
    <small v-else class="quote-sparkline-empty">—</small>
  </span>
</template>

<style scoped>
.quote-sparkline { display: inline-flex; align-items: center; justify-content: center; min-width: 92px; }
.quote-sparkline svg { display: block; overflow: visible; }
.quote-sparkline-empty { color: #94a3b8; font-size: 12px; }
</style>
