<script setup lang="ts">
/** 币股标的的同页内联 K 线面板。
 *
 * 与 /market/history 完全分离：只调 /exchange-quotes/candles*，GET 只读无需 Token，
 * 强制刷新走鉴权 POST；源端时点、周期参数、未收盘与延迟未知常显，不补零不拼接。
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
    <div class="cx-candle-heading">
      <h2>K 线观察 <small>{{ symbol }}</small></h2>
      <span class="muted">7×24 · 无收盘概念 · 延迟状态未知 · 仅供观察</span>
    </div>
    <form class="toolbar cx-candle-toolbar" @submit.prevent="load()">
      <label>周期<select v-model="interval" aria-label="K线周期" data-testid="cx-candle-interval">
        <option v-for="item in candleIntervals" :key="item.value" :value="item.value">{{ item.label }}</option>
      </select></label>
      <label>根数<select v-model.number="limit" aria-label="K线根数" data-testid="cx-candle-limit">
        <option v-for="item in candleLimits" :key="item" :value="item">{{ item }} 根</option>
      </select></label>
      <button type="submit" class="cx-candle-button" :disabled="loading || refreshing">查询 K 线</button>
      <button type="button" class="cx-candle-button" :disabled="!canRefresh" @click="load(true)">强制刷新 K 线</button>
    </form>
    <p class="muted">周期按场所映射：Bitget 的 1 小时 / 日线实际参数为 1H / 1D；GET 只读无需 Token，同参数 30 秒内复用后端独立缓存。</p>

    <div v-if="disclosure" class="cx-candle-disclosure" data-testid="cx-candle-disclosure">{{ disclosure }}</div>
    <p v-if="error" class="cx-candle-error" data-testid="cx-candle-error">{{ error }}</p>
    <ul v-if="warnings.length" class="cx-candle-warnings" data-testid="cx-candle-warnings">
      <li v-for="warning in warnings" :key="warning">{{ warning }}</li>
    </ul>

    <template v-if="response">
      <div class="cx-candle-meta" data-testid="cx-candle-meta">
        <span>场所周期参数 <strong>{{ response.interval_parameter }}</strong></span>
        <span>源端时点字段 <strong>{{ response.source_time_field }}</strong></span>
        <span>首根源端原文 <strong>{{ firstSourceTime() }}</strong></span>
        <span>接收 {{ receivedAt }} · 本次检查 {{ checkedAt }}</span>
        <span>{{ bars.length }} 根 · {{ qualityLabels[response.quality_status] }}</span>
        <span>最后一根：<strong>未核验是否已收盘</strong>（不推断 confirmed）</span>
        <span v-if="response.error" class="cx-candle-error">{{ response.error.code }}：{{ response.error.message }}</span>
      </div>
      <div class="cx-candle-availability" data-testid="cx-candle-availability">
        <span class="availability-title">字段可用性</span>
        <span v-for="(label, key) in candleFieldLabels" :key="key" class="availability-item">
          {{ label }}：{{ statusText(key) }}
        </span>
      </div>
      <ExchangeCandleChart v-if="bars.length" :bars="bars" :interval="response.interval" />
      <p v-else class="small-empty">本轮未取得可绘制的 K 线（不补零、不拼接、不伪造）。</p>
    </template>
    <p v-else-if="!loading && !error" class="small-empty">尚未查询 K 线。</p>
    <p class="muted cx-candle-footnote">K 线为公开接口 REST 快照，不进入组合、账本与日终，也不纳入阶段 0 判定；源端时间语义、授权与独立性未核实。</p>
  </section>
</template>

<style scoped>
.cx-candle-heading { display: flex; flex-wrap: wrap; align-items: baseline; gap: 8px 16px; }
.cx-candle-heading h2 { margin: 0; }
.cx-candle-heading small { font-size: 13px; color: #6c788c; font-weight: 400; }
.cx-candle-toolbar { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 10px; }
.cx-candle-toolbar label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: #5f6c81; }
.cx-candle-toolbar select { min-width: 110px; padding: 6px 8px; border: 1px solid #d3dbe6; border-radius: 4px; background: #fff; color: #263750; }
.cx-candle-button { padding: 7px 14px; border: 1px solid #2f6fd0; border-radius: 4px; background: #2f6fd0; color: #fff; cursor: pointer; }
.cx-candle-button:disabled { opacity: .5; cursor: not-allowed; }
.cx-candle-disclosure { margin: 10px 0; padding: 10px 12px; border-left: 3px solid #c9a227; background: #fffbeb; color: #7a5f14; line-height: 1.8; font-size: 12px; }
.cx-candle-warnings { margin: 8px 0 12px; padding-left: 18px; color: #8a6d1b; font-size: 12px; line-height: 1.9; }
.cx-candle-error { color: #b54b41; font-size: 12px; }
.cx-candle-meta { display: flex; flex-wrap: wrap; gap: 6px 18px; margin-bottom: 10px; font-size: 12px; color: #5f6c81; }
.cx-candle-availability { display: flex; flex-wrap: wrap; gap: 6px 14px; margin-bottom: 12px; font-size: 11px; color: #6c788c; }
.availability-title { font-weight: 600; color: #5f6c81; }
.availability-item { white-space: nowrap; }
.cx-candle-footnote { margin-top: 12px; font-size: 12px; }
</style>
