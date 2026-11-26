<script setup lang="ts">
/** 币股标的的同页内联 K 线面板。
 *
 * 与 /market/history 完全分离：只调 /exchange-quotes/candles*，GET 只读无需 Token，
 * 强制刷新走鉴权 POST；工具栏与画布居首屏主体，合规披露、源端元信息与字段可用性完整保留。
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { errorMessage } from '../../../shared/api/client'
import * as api from '../api'
import {
  candleFieldLabels,
  candleIntervals,
  candleLimits,
  fieldStatusLabels,
  qualityLabels,
  type CandleInterval,
  type ExchangeCandlesResponse,
} from '../types'
import ExchangeCandleChart from './ExchangeCandleChart.vue'

const props = defineProps<{ symbol: string; authenticated: boolean }>()
const interval = ref<CandleInterval>('1m')
const limit = ref(120)
const response = ref<ExchangeCandlesResponse | null>(null)
const error = ref('')
const loading = ref(false)
const refreshing = ref(false)
const disclosure = ref('')
let revision = 0
let controller: AbortController | undefined

const bars = computed(() => response.value?.bars ?? [])
const warnings = computed(() => response.value?.warnings ?? [])
const canRefresh = computed(() => props.authenticated && !!response.value && !loading.value && !refreshing.value)
const receivedAt = computed(() => time(response.value?.received_at ?? ''))
const checkedAt = computed(() => time(response.value?.checked_at ?? ''))

function time(value: string): string {
  if (!value) return '—'
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? value : `${parsed.toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })} GMT+8`
}
function firstSourceTime(): string {
  const raw = bars.value[0]?.open_time_raw
  if (!raw) return '—'
  const parsed = new Date(Number(raw))
  return Number.isNaN(parsed.getTime()) ? raw : `${raw}（${time(parsed.toISOString())}）`
}
function statusText(key: string): string {
  const status = response.value?.field_availability?.[key]
  return status ? fieldStatusLabels[status] : '未标注'
}
function selectInterval(next: CandleInterval) {
  if (loading.value || refreshing.value || interval.value === next) return
  interval.value = next
}

async function load(forceRefresh = false) {
  if (!props.symbol) return
  if (forceRefresh && !props.authenticated) { error.value = '强制刷新 K 线需要先验证访问 Token。'; return }
  const current = ++revision
  controller?.abort(); controller = new AbortController()
  error.value = ''
  loading.value = !forceRefresh
  refreshing.value = forceRefresh
  const requested = { symbol: props.symbol, interval: interval.value, limit: limit.value }
  try {
    const data = forceRefresh
      ? await api.refreshExchangeCandles(requested, { signal: controller.signal })
      : await api.getExchangeCandles(requested.symbol, requested.interval, requested.limit, { signal: controller.signal })
    if (current !== revision) return
    const received: ExchangeCandlesResponse = data
    if (
      received.symbol !== requested.symbol || received.interval !== requested.interval
      || received.limit !== requested.limit || !Array.isArray(received.bars)
    ) {
      throw new Error('K 线响应与本次请求的标的、周期或根数不一致，请重新查询。')
    }
    const valid = received.bars.every(bar =>
      /^[0-9]{13}$/.test(bar.open_time_raw)
      && [bar.open, bar.high, bar.low, bar.close].every(value => typeof value === 'string' && value.trim() !== '' && Number.isFinite(Number(value)) && Number(value) > 0)
      && (bar.volume == null || (Number.isFinite(Number(bar.volume)) && Number(bar.volume) >= 0)))
    const ordered = received.bars.every((bar, index) => index === 0 || Number(bar.open_time_raw) > Number(received.bars[index - 1]!.open_time_raw))
    if (!valid || !ordered) throw new Error('K 线数据格式异常，无法绘制，请稍后重试。')
    response.value = received
    disclosure.value = received.disclosure
  } catch (cause) {
    if (current !== revision) return
    response.value = null
    error.value = errorMessage(cause)
  } finally {
    if (current === revision) { loading.value = false; refreshing.value = false }
  }
}

// 切换标的时取消在途请求并清空旧图，防止 A 的 K 线贴到 B 标题下。
watch(() => props.symbol, (value, previous) => {
  if (value === previous) return
  ++revision
  controller?.abort()
  response.value = null
  disclosure.value = ''
  error.value = ''
  loading.value = false
  refreshing.value = false
  if (value) void load()
}, { immediate: true })
// 已有结果时切换周期/根数自动更新，避免显示与选择器不一致的图。
watch([interval, limit], () => { if (response.value) void load() })
onBeforeUnmount(() => { ++revision; controller?.abort() })
</script>

<template>
  <section class="panel business-panel cx-candle-panel" data-testid="cx-candle-panel">
    <div class="cx-candle-header">
      <div class="cx-candle-heading">
        <h2>K 线观察 <small>{{ symbol }}</small></h2>
        <span class="cx-pill">7×24 · 无收盘</span>
        <span class="cx-pill cx-pill-warn">延迟未知 · 仅供观察</span>
      </div>

      <form class="cx-candle-toolbar" @submit.prevent="load()">
        <div class="cx-interval-pills" role="group" aria-label="快捷周期">
          <button
            v-for="item in candleIntervals"
            :key="item.value"
            type="button"
            class="cx-interval-btn"
            :class="{ active: interval === item.value }"
            :aria-pressed="interval === item.value"
            :data-testid="`cx-interval-pill-${item.value}`"
            :disabled="loading || refreshing"
            @click="selectInterval(item.value)"
          >
            {{ item.label }}
          </button>
        </div>
        <select v-model="interval" class="cx-select cx-interval-select" aria-label="K线周期" data-testid="cx-candle-interval">
          <option v-for="item in candleIntervals" :key="item.value" :value="item.value">{{ item.label }}</option>
        </select>
        <select v-model.number="limit" class="cx-select" aria-label="K线根数" data-testid="cx-candle-limit">
          <option v-for="item in candleLimits" :key="item" :value="item">{{ item }} 根</option>
        </select>
        <button type="submit" class="cx-candle-button" :disabled="loading || refreshing">
          {{ loading ? '加载中…' : '查询 K 线' }}
        </button>
        <button type="button" class="cx-candle-button cx-candle-secondary" :disabled="!canRefresh" @click="load(true)">
          {{ refreshing ? '刷新中…' : '强制刷新 K 线' }}
        </button>
      </form>
    </div>

    <div v-if="disclosure" class="cx-candle-disclosure" data-testid="cx-candle-disclosure">{{ disclosure }}</div>
    <p v-if="error" class="cx-candle-error" data-testid="cx-candle-error">{{ error }}</p>

    <template v-if="response">
      <div class="cx-candle-meta" data-testid="cx-candle-meta">
        <span>周期参数 <strong>{{ response.interval_parameter }}</strong></span>
        <span><strong>{{ bars.length }}</strong> 根 · {{ qualityLabels[response.quality_status] }}</span>
        <span>接收 {{ receivedAt }}</span>
        <span>最后一根：<strong>未核验是否已收盘</strong></span>
        <span v-if="response.error" class="cx-candle-error">{{ response.error.code }}：{{ response.error.message }}</span>
      </div>

      <ExchangeCandleChart v-if="bars.length" :bars="bars" :interval="response.interval" />
      <p v-else class="small-empty">本轮未取得可绘制的 K 线（不补零、不拼接、不伪造）。</p>

      <details class="cx-candle-details">
        <summary>口径详情、警告与字段可用性（源端 {{ response.source_time_field }} · 30 秒缓存）</summary>
        <div class="cx-details-meta">
          <span>首根源端原文 <strong>{{ firstSourceTime() }}</strong></span>
          <span>本次检查 {{ checkedAt }}</span>
          <span>不推断 confirmed · Bitget 1h/1d 参数映射为 1H/1D</span>
        </div>
        <ul v-if="warnings.length" class="cx-candle-warnings" data-testid="cx-candle-warnings">
          <li v-for="warning in warnings" :key="warning">{{ warning }}</li>
        </ul>
        <div class="cx-candle-availability" data-testid="cx-candle-availability">
          <span class="availability-title">字段可用性</span>
          <span v-for="(label, key) in candleFieldLabels" :key="key" class="availability-item">
            {{ label }}：{{ statusText(key) }}
          </span>
        </div>
      </details>
    </template>
    <p v-else-if="loading" class="small-empty" role="status">正在获取 {{ symbol }} 的 {{ interval }} K 线…</p>
    <p v-else-if="!error" class="small-empty">尚未查询 K 线。</p>

    <p class="muted cx-candle-footnote">K 线为公开接口 REST 快照，不进入组合、账本与日终，也不纳入阶段 0 判定；源端时间语义、授权与独立性未核实。</p>
  </section>
</template>

<style scoped>
.cx-candle-header {
  display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px 16px;
  padding-bottom: 10px; border-bottom: 1px solid #e2e8f0;
}
.cx-candle-heading { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 10px; }
.cx-candle-heading h2 { margin: 0; font-size: 16px; }
.cx-candle-heading small { font-size: 13px; color: #475569; font-weight: 500; }
.cx-pill {
  padding: 2px 8px; border-radius: 999px; background: #f1f5f9; color: #475569;
  font-size: 11px; white-space: nowrap;
}
.cx-pill-warn { background: #fef3c7; color: #92400e; }

.cx-candle-toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.cx-interval-pills {
  display: inline-flex; border: 1px solid #cbd5e1; border-radius: 6px; overflow: hidden; background: #f8fafc;
}
.cx-interval-btn {
  padding: 5px 10px; border: 0; border-right: 1px solid #e2e8f0; background: transparent;
  color: #334155; font-size: 12px; cursor: pointer; white-space: nowrap;
}
.cx-interval-btn:last-child { border-right: 0; }
.cx-interval-btn:hover:not(:disabled) { background: #eff6ff; color: #1d4ed8; }
.cx-interval-btn.active { background: #2563eb; color: #fff; font-weight: 600; }
.cx-interval-btn:disabled { opacity: .55; cursor: not-allowed; }
.cx-select {
  padding: 5px 8px; border: 1px solid #cbd5e1; border-radius: 6px;
  background: #fff; color: #1e293b; font-size: 12px;
}
.cx-interval-select {
  position: absolute; width: 1px; height: 1px; opacity: 0; pointer-events: none;
}
.cx-candle-button {
  padding: 6px 12px; border: 1px solid #2563eb; border-radius: 6px;
  background: #2563eb; color: #fff; font-size: 12px; cursor: pointer; white-space: nowrap;
}
.cx-candle-secondary { background: #fff; color: #2563eb; }
.cx-candle-button:disabled { opacity: .5; cursor: not-allowed; }

.cx-candle-disclosure {
  margin: 10px 0 8px; padding: 7px 11px; border-left: 3px solid #c9a227; border-radius: 4px;
  background: #fffbeb; color: #7a5f14; line-height: 1.6; font-size: 12px;
}
.cx-candle-error { color: #b54b41; font-size: 12px; margin: 6px 0; }
.cx-candle-meta {
  display: flex; flex-wrap: wrap; align-items: center; gap: 6px 16px;
  margin-bottom: 8px; font-size: 12px; color: #475569; font-variant-numeric: tabular-nums;
}
.cx-candle-details {
  margin-top: 10px; padding: 8px 12px; border: 1px solid #e2e8f0; border-radius: 6px;
  background: #f8fafc; font-size: 12px; color: #475569;
}
.cx-candle-details summary { cursor: pointer; font-weight: 500; color: #334155; }
.cx-details-meta { display: flex; flex-wrap: wrap; gap: 6px 16px; margin: 8px 0; font-size: 12px; }
.cx-candle-warnings { margin: 6px 0 8px; padding-left: 18px; color: #8a6d1b; font-size: 12px; line-height: 1.75; }
.cx-candle-availability { display: flex; flex-wrap: wrap; gap: 6px 14px; font-size: 11px; color: #64748b; }
.availability-title { font-weight: 600; color: #475569; }
.availability-item { white-space: nowrap; }
.cx-candle-footnote { margin-top: 10px; font-size: 12px; }

@media (max-width: 640px) {
  .cx-interval-pills { display: none; }
  .cx-interval-select {
    position: static; width: auto; height: auto; opacity: 1; pointer-events: auto;
  }
}
</style>
