<script setup lang="ts">
import { computed } from 'vue'
import type { QuoteDTO } from '../types'

const props = withDefaults(defineProps<{ quotes: QuoteDTO[]; label?: string; movementThreshold?: string }>(), {
  label: '分组概览',
  movementThreshold: '3',
})

interface Row {
  symbol: string
  percent: number
}

const usable = computed<Row[]>(() =>
  props.quotes
    .filter(item => item.price != null && !['INVALID', 'UNAVAILABLE'].includes(item.quality_status))
    .map(item => ({ symbol: item.symbol, percent: Number(item.change_percent) }))
    .filter(row => Number.isFinite(row.percent)),
)

const up = computed(() => usable.value.filter(row => row.percent > 0).length)
const down = computed(() => usable.value.filter(row => row.percent < 0).length)
const flat = computed(() => usable.value.filter(row => row.percent === 0).length)

const average = computed(() => {
  if (!usable.value.length) return null
  const sum = usable.value.reduce((total, row) => total + row.percent, 0)
  return sum / usable.value.length
})

const strongest = computed(() => [...usable.value].sort((a, b) => b.percent - a.percent)[0] ?? null)
const weakest = computed(() => [...usable.value].sort((a, b) => a.percent - b.percent)[0] ?? null)

const threshold = computed(() => {
  const value = Number(props.movementThreshold)
  return Number.isFinite(value) && value > 0 ? value : 3
})

// 异动只按当日涨跌幅绝对值排序，不臆造成交额或量比数据。
const movements = computed(() =>
  [...usable.value]
    .filter(row => Math.abs(row.percent) >= threshold.value)
    .sort((a, b) => Math.abs(b.percent) - Math.abs(a.percent))
    .slice(0, 3),
)

const total = computed(() => props.quotes.length)
const coverageNote = computed(() =>
  usable.value.length === total.value
    ? `覆盖 ${total.value} 只`
    : `覆盖 ${usable.value.length} / ${total.value} 只，其余报价或涨跌幅不可用，未补零`,
)

function percent(value: number | null) {
  if (value == null) return '—'
  return `${value > 0 ? '+' : ''}${value.toFixed(2)}%`
}
function tone(value: number | null) {
  if (value == null) return ''
  return value > 0 ? 'up' : value < 0 ? 'down' : 'flat'
}
</script>

<template>
  <section class="group-summary" data-testid="group-summary" :aria-label="label">
    <template v-if="usable.length">
      <div class="summary-head">
        <strong>{{ label }}</strong>
        <small>{{ coverageNote }} · 等权口径，仅观察</small>
      </div>
      <div class="summary-metrics">
        <span class="metric up">上涨 {{ up }}</span>
        <span class="metric down">下跌 {{ down }}</span>
        <span class="metric flat">平盘 {{ flat }}</span>
        <span class="metric" :class="tone(average)" data-testid="group-summary-average">
          等权平均 {{ percent(average) }}
        </span>
        <span v-if="strongest" class="metric up">最强 {{ strongest.symbol }} {{ percent(strongest.percent) }}</span>
        <span v-if="weakest && weakest.percent < 0" class="metric down">最弱 {{ weakest.symbol }} {{ percent(weakest.percent) }}</span>
      </div>
      <div class="summary-bar" aria-hidden="true">
        <span class="bar-up" :style="{ flexGrow: up }" />
        <span class="bar-flat" :style="{ flexGrow: flat }" />
        <span class="bar-down" :style="{ flexGrow: down }" />
      </div>
      <div v-if="movements.length" class="summary-movements" data-testid="group-movements">
        <span class="movement-title">异动（|涨跌幅| ≥ {{ threshold }}%）</span>
        <span
          v-for="row in movements"
          :key="row.symbol"
          class="movement-chip"
          :class="tone(row.percent)"
        >{{ row.symbol }} {{ percent(row.percent) }}</span>
      </div>
      <p v-else class="summary-empty-movement">暂无 |涨跌幅| ≥ {{ threshold }}% 的标的</p>
    </template>
    <p v-else class="summary-empty">暂无可用涨跌幅，暂不生成分组汇总（不补零、不猜数据）。</p>
  </section>
</template>

<style scoped>
.group-summary { display: grid; gap: 8px; padding: 12px 14px; border: 1px solid #e2e8f0; border-radius: 6px; background: #fbfdff; }
.summary-head { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; }
.summary-head strong { font-size: 13px; color: #1e293b; }
.summary-head small { font-size: 11px; color: #7b8794; }
.summary-metrics { display: flex; flex-wrap: wrap; gap: 8px; }
.metric { padding: 2px 8px; border-radius: 3px; background: #f1f5f9; color: #475569; font-size: 12px; font-variant-numeric: tabular-nums; }
.metric.up { background: #fdeef0; color: #b3243c; }
.metric.down { background: #eaf6ef; color: #126d40; }
.metric.flat { background: #f1f5f9; color: #475569; }
.summary-bar { display: flex; height: 4px; overflow: hidden; border-radius: 2px; background: #e2e8f0; }
.summary-bar span { display: block; min-width: 0; }
.bar-up { background: #d03050; }
.bar-flat { background: #cbd5e1; }
.bar-down { background: #16804a; }
.summary-movements { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.movement-title { font-size: 11px; color: #7b8794; }
.movement-chip { padding: 2px 7px; border: 1px solid #e2e8f0; border-radius: 12px; background: #fff; font-size: 11px; font-variant-numeric: tabular-nums; }
.movement-chip.up { border-color: #f3c7cf; color: #b3243c; }
.movement-chip.down { border-color: #bfe3cd; color: #126d40; }
.summary-empty, .summary-empty-movement { margin: 0; font-size: 12px; color: #7b8794; }
</style>
