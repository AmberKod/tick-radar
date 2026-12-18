<script setup lang="ts">
/** Bitget 全量 USDT 永续合约趋势页。
 *
 * 只读展示全部合约的 1 小时 / 24 小时 / 7 天涨跌、24h 高低与成交额、资金费率与持仓量；
 * 热力图 + 可排序排行表 + 点击查看详情 K 线；Bitget 持仓页的合约高亮并置顶。
 * 涨跌颜色按 A 股习惯红涨绿跌；缺失锚点显示「—」，不补 0、不伪造。
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { NAlert, NButton } from 'naive-ui'
import { errorMessage } from '../../../shared/api/client'
import { getBitgetPositions } from '../../exchange_account/api'
import { getExchangeCandles } from '../../exchange_quotes/api'
import ExchangeCandleChart from '../../exchange_quotes/components/ExchangeCandleChart.vue'
import type { ExchangeCandlesResponse } from '../../exchange_quotes/types'
import * as api from '../api'
import {
  trendMetricLabels,
  trendQualityLabels,
  type ExchangeTrendContract,
  type ExchangeTrendsResponse,
  type TrendMetric,
} from '../types'

type SortKey = TrendMetric | 'usdt_volume_24h'

const DETAIL_LIMIT = 120

const data = ref<ExchangeTrendsResponse | null>(null)
const error = ref('')
const loading = ref(false)
const refreshing = ref(false)
const query = ref('')
const metric = ref<TrendMetric>('change_24h_pct')
const sortKey = ref<SortKey>('change_24h_pct')
const sortDir = ref<'desc' | 'asc'>('desc')
const onlyHeld = ref(false)
const pinHeld = ref(true)
const heldSymbols = ref<Set<string>>(new Set())
const selectedSymbol = ref('')
const detailInterval = ref<'1h' | '1d'>('1h')
const detail = ref<ExchangeCandlesResponse | null>(null)
const detailError = ref('')
const detailLoading = ref(false)

let revision = 0
let controller: AbortController | undefined
let detailRevision = 0
let detailController: AbortController | undefined

const contracts = computed(() => data.value?.contracts ?? [])
const disclosure = computed(() => data.value?.disclosure || '')
const warnings = computed(() => data.value?.warnings ?? [])
const metrics: TrendMetric[] = ['change_1h_pct', 'change_24h_pct', 'change_7d_pct']

function numberOrNull(value?: string | number | null): number | null {
  if (value == null || value === '') return null
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : null
}

function metricValue(item: ExchangeTrendContract, key: TrendMetric = metric.value): number | null {
  return numberOrNull(item[key])
}

function sortValue(item: ExchangeTrendContract, key: SortKey): number | null {
  if (key === 'usdt_volume_24h') return numberOrNull(item.usdt_volume_24h)
  return numberOrNull(item[key])
}

function isHeld(symbol: string): boolean {
  return heldSymbols.value.has(symbol)
}

function pctClass(value?: string | number | null): string {
  const parsed = numberOrNull(value)
  if (parsed == null) return ''
  return parsed > 0 ? 'price-up' : parsed < 0 ? 'price-down' : ''
}

function formatPct(value?: string | number | null): string {
  const parsed = numberOrNull(value)
  if (parsed == null) return '—'
  if (parsed === 0) return '0.00%'
  const abs = Math.abs(parsed).toFixed(2)
  return `${parsed > 0 ? '+' : '-'}${abs}%`
}

function formatVolume(value?: string | null): string {
  const parsed = numberOrNull(value)
  if (parsed == null) return '—'
  if (Math.abs(parsed) >= 1e8) return `${(parsed / 1e8).toFixed(2)} 亿`
  if (Math.abs(parsed) >= 1e4) return `${(parsed / 1e4).toFixed(2)} 万`
  return parsed.toFixed(2)
}

function formatFunding(value?: string | null): string {
  const parsed = numberOrNull(value)
  if (parsed == null) return '—'
  return `${(parsed * 100).toFixed(4)}%`
}

function baseSymbol(symbol: string): string {
  return symbol.endsWith('USDT') ? symbol.slice(0, -4) : symbol
}

function time(value: string | null | undefined): string {
  if (!value) return '—'
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime())
    ? value
    : parsed.toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })
}

const checkedAt = computed(() => time(data.value?.checked_at))
const receivedAt = computed(() => time(data.value?.received_at))
const cacheAge = computed(() => {
  const value = data.value?.cache_age_seconds
  return value == null || !Number.isFinite(value) ? '' : `缓存龄 ${value.toFixed(1)} 秒`
})
const qualityText = computed(() =>
  data.value ? trendQualityLabels[data.value.quality_status] : '—',
)

const filteredContracts = computed(() => {
  const keyword = query.value.trim().toUpperCase()
  const list = contracts.value.filter(item => {
    if (keyword && !item.symbol.includes(keyword)) return false
    if (onlyHeld.value && !isHeld(item.symbol)) return false
    return true
  })
  const direction = sortDir.value === 'desc' ? -1 : 1
  return [...list].sort((left, right) => {
    if (pinHeld.value) {
      const heldDiff = Number(isHeld(right.symbol)) - Number(isHeld(left.symbol))
      if (heldDiff !== 0) return heldDiff
    }
    const leftValue = sortValue(left, sortKey.value)
    const rightValue = sortValue(right, sortKey.value)
    if (leftValue == null && rightValue == null) return left.symbol.localeCompare(right.symbol)
    if (leftValue == null) return 1
    if (rightValue == null) return -1
    const diff = (leftValue - rightValue) * direction
    return diff !== 0 ? diff : left.symbol.localeCompare(right.symbol)
  })
})

const heatmapContracts = computed(() => {
  const direction = sortDir.value === 'desc' ? -1 : 1
  return [...filteredContracts.value].sort((left, right) => {
    const leftValue = metricValue(left)
    const rightValue = metricValue(right)
    if (leftValue == null && rightValue == null) return left.symbol.localeCompare(right.symbol)
    if (leftValue == null) return 1
    if (rightValue == null) return -1
    const diff = (leftValue - rightValue) * direction
    return diff !== 0 ? diff : left.symbol.localeCompare(right.symbol)
  })
})

const summary = computed(() => {
  let up = 0
  let down = 0
  let flat = 0
  let missing = 0
  for (const item of contracts.value) {
    const value = metricValue(item)
    if (value == null) missing += 1
    else if (value > 0) up += 1
    else if (value < 0) down += 1
    else flat += 1
  }
  return { up, down, flat, missing }
})

function heatmapStyle(item: ExchangeTrendContract): Record<string, string> {
  const value = metricValue(item)
  if (value == null) {
    return { backgroundColor: 'rgba(148, 163, 184, 0.16)', color: '#334155' }
  }
  const intensity = Math.min(Math.abs(value) / 10, 1)
  const alpha = 0.14 + intensity * 0.72
  if (value > 0) {
    return {
      backgroundColor: `rgba(208, 48, 80, ${alpha.toFixed(2)})`,
      color: alpha > 0.48 ? '#ffffff' : '#7f1d2f',
    }
  }
  if (value < 0) {
    return {
      backgroundColor: `rgba(22, 128, 74, ${alpha.toFixed(2)})`,
      color: alpha > 0.48 ? '#ffffff' : '#14532d',
    }
  }
  return { backgroundColor: 'rgba(148, 163, 184, 0.18)', color: '#334155' }
}

function changeMetric(next: TrendMetric) {
  metric.value = next
  sortKey.value = next
  sortDir.value = 'desc'
}

function toggleSort(key: SortKey) {
  if (sortKey.value === key) {
    sortDir.value = sortDir.value === 'desc' ? 'asc' : 'desc'
  } else {
    sortKey.value = key
    sortDir.value = 'desc'
  }
}

function sortIndicator(key: SortKey): string {
  if (sortKey.value !== key) return ''
  return sortDir.value === 'desc' ? ' ↓' : ' ↑'
}

async function load(forceRefresh = false) {
  const current = ++revision
  controller?.abort()
  controller = new AbortController()
  error.value = ''
  loading.value = !forceRefresh
  refreshing.value = forceRefresh
  try {
    const response = forceRefresh
      ? await api.refreshExchangeTrends({ signal: controller.signal })
      : await api.getExchangeTrends({ signal: controller.signal })
    if (current !== revision) return
    if (!response || !Array.isArray(response.contracts)) {
      throw new Error('合约趋势响应格式异常，请重试。')
    }
    data.value = response
  } catch (cause) {
    if (current !== revision) return
    error.value = errorMessage(cause)
  } finally {
    if (current === revision) {
      loading.value = false
      refreshing.value = false
    }
  }
}

async function loadPositions() {
  try {
    const response = await getBitgetPositions()
    const symbols = Array.isArray(response?.positions) ? response.positions : []
    heldSymbols.value = new Set(symbols.map(item => item.symbol))
  } catch {
    // 持仓仅用于高亮与置顶，读取失败不影响公共合约趋势展示。
    heldSymbols.value = new Set()
  }
}

async function loadDetail() {
  const symbol = selectedSymbol.value
  if (!symbol) return
  const current = ++detailRevision
  detailController?.abort()
  detailController = new AbortController()
  detailLoading.value = true
  detailError.value = ''
  try {
    const response = await getExchangeCandles(
      `CX:BITGET:PERP:${symbol}`,
      detailInterval.value,
      DETAIL_LIMIT,
      { signal: detailController.signal },
    )
    if (current !== detailRevision) return
    if (!response || !Array.isArray(response.bars)) {
      throw new Error('K 线响应格式异常，请重试。')
    }
    detail.value = response
  } catch (cause) {
    if (current !== detailRevision) return
    detail.value = null
    detailError.value = errorMessage(cause)
  } finally {
    if (current === detailRevision) detailLoading.value = false
  }
}

function selectSymbol(symbol: string) {
  selectedSymbol.value = symbol
  void loadDetail()
}

function changeDetailInterval(next: '1h' | '1d') {
  if (detailInterval.value === next) return
  detailInterval.value = next
  if (selectedSymbol.value) void loadDetail()
}

onMounted(() => {
  void load()
  void loadPositions()
})
onBeforeUnmount(() => {
  ++revision
  controller?.abort()
  ++detailRevision
  detailController?.abort()
})
</script>

<template>
  <div class="business-page trends-page" data-testid="trends-page">
    <section class="page-heading">
      <div>
        <div class="eyebrow">EXCHANGE TRENDS / BITGET</div>
        <h1>合约趋势</h1>
        <p>Bitget 全量 USDT 永续合约的 1 小时 / 24 小时 / 7 天变化热力图与排行；持仓合约高亮置顶，点击合约查看 K 线走势。</p>
      </div>
      <div class="toolbar trends-head-actions">
        <NButton size="small" :loading="loading" :disabled="loading || refreshing" @click="load()">读取快照</NButton>
        <NButton type="primary" size="small" :loading="refreshing" :disabled="loading || refreshing" data-testid="trends-refresh" @click="load(true)">强制刷新</NButton>
      </div>
    </section>

    <NAlert v-if="disclosure" type="warning" class="trends-disclosure" data-testid="trends-disclosure">{{ disclosure }}</NAlert>
    <NAlert v-if="error" type="error" data-testid="trends-error">{{ error }}</NAlert>
    <NAlert v-if="data?.error" type="error" data-testid="trends-provider-error">
      {{ data.error.code }}：{{ data.error.message }}
    </NAlert>

    <section class="panel business-panel trends-controls" data-testid="trends-controls">
      <div class="trends-metric-pills" role="group" aria-label="热力图涨跌口径">
        <button
          v-for="item in metrics"
          :key="item"
          type="button"
          class="trends-pill"
          :class="{ active: metric === item }"
          :aria-pressed="metric === item"
          :data-testid="`trends-metric-${item}`"
          @click="changeMetric(item)"
        >
          {{ trendMetricLabels[item] }}涨跌
        </button>
      </div>
      <input
        v-model.trim="query"
        class="trends-search"
        type="search"
        placeholder="筛选合约代码，如 BTC"
        aria-label="筛选合约代码"
        data-testid="trends-search"
      >
      <label class="trends-check">
        <input v-model="onlyHeld" type="checkbox" data-testid="trends-only-held">
        仅看持仓
      </label>
      <label class="trends-check">
        <input v-model="pinHeld" type="checkbox" data-testid="trends-pin-held">
        持仓置顶
      </label>
      <span class="trends-meta" data-testid="trends-meta">
        {{ contracts.length }} 个合约 · {{ qualityText }} · 1h 锚点 {{ data?.anchors_1h_ready ?? 0 }} / 7d 锚点 {{ data?.anchors_7d_ready ?? 0 }}
        <template v-if="cacheAge"> · {{ cacheAge }}</template>
        · 检查 {{ checkedAt }}
      </span>
    </section>

    <section class="trends-summary" data-testid="trends-summary">
      <article class="summary-card">
        <span>合约总数</span>
        <strong>{{ contracts.length }}</strong>
        <small>Bitget USDT-FUTURES</small>
      </article>
      <article class="summary-card">
        <span>{{ trendMetricLabels[metric] }}上涨</span>
        <strong class="price-up" data-testid="summary-up">{{ summary.up }}</strong>
        <small>当前口径</small>
      </article>
      <article class="summary-card">
        <span>{{ trendMetricLabels[metric] }}下跌</span>
        <strong class="price-down" data-testid="summary-down">{{ summary.down }}</strong>
        <small>当前口径</small>
      </article>
      <article class="summary-card">
        <span>平盘 / 缺失</span>
        <strong>{{ summary.flat }} / {{ summary.missing }}</strong>
        <small>缺失不补 0</small>
      </article>
    </section>

    <section class="panel business-panel trends-panel" data-testid="trends-heatmap-panel">
      <div class="trends-panel-heading">
        <h2>涨跌热力图 <small>{{ trendMetricLabels[metric] }}口径 · 颜色越深幅度越大 · 点击方块查看 K 线</small></h2>
        <span class="trends-legend"><i class="legend-up" />涨（红） <i class="legend-down" />跌（绿）</span>
      </div>
      <div v-if="heatmapContracts.length" class="heatmap-grid" data-testid="trends-heatmap">
        <button
          v-for="item in heatmapContracts"
          :key="item.symbol"
          type="button"
          class="heatmap-tile"
          :class="{ held: isHeld(item.symbol), active: selectedSymbol === item.symbol }"
          :style="heatmapStyle(item)"
          :data-testid="`heatmap-tile-${item.symbol}`"
          :aria-label="`${item.symbol} ${trendMetricLabels[metric]}涨跌 ${formatPct(metricValue(item))}`"
          @click="selectSymbol(item.symbol)"
        >
          <span class="tile-symbol">{{ baseSymbol(item.symbol) }}<small>USDT</small></span>
          <strong>{{ formatPct(metricValue(item)) }}</strong>
          <span class="tile-price">{{ item.last_price }}</span>
          <span v-if="isHeld(item.symbol)" class="tile-held">持仓</span>
        </button>
      </div>
      <p v-else class="small-empty" data-testid="trends-empty">
        {{ loading ? '正在读取全量合约趋势…' : '暂无可展示的合约趋势数据。' }}
      </p>
    </section>

    <section class="panel business-panel trends-panel" data-testid="trends-table-panel">
      <div class="trends-panel-heading">
        <h2>涨跌排行 <small>{{ filteredContracts.length }} 个合约 · 点击表头排序</small></h2>
        <span v-if="heldSymbols.size" class="trends-held-count" data-testid="trends-held-count">我的持仓 {{ heldSymbols.size }} 个（已高亮）</span>
      </div>
      <div class="table-scroll">
        <table class="data-table trends-table">
          <thead>
            <tr>
              <th>标的</th>
              <th>最新价</th>
              <th><button type="button" class="sort-btn" data-testid="sort-1h" @click="toggleSort('change_1h_pct')">1 小时{{ sortIndicator('change_1h_pct') }}</button></th>
              <th><button type="button" class="sort-btn" data-testid="sort-24h" @click="toggleSort('change_24h_pct')">24 小时{{ sortIndicator('change_24h_pct') }}</button></th>
              <th><button type="button" class="sort-btn" data-testid="sort-7d" @click="toggleSort('change_7d_pct')">7 天{{ sortIndicator('change_7d_pct') }}</button></th>
              <th>24h 高 / 低</th>
              <th><button type="button" class="sort-btn" data-testid="sort-volume" @click="toggleSort('usdt_volume_24h')">24h 成交额{{ sortIndicator('usdt_volume_24h') }}</button></th>
              <th>资金费率</th>
              <th>持仓量 OI</th>
              <th>走势</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="item in filteredContracts"
              :key="item.symbol"
              :class="{ 'held-row': isHeld(item.symbol), 'active-row': selectedSymbol === item.symbol }"
              data-testid="trend-row"
            >
              <td>
                <strong>{{ item.symbol }}</strong>
                <span v-if="isHeld(item.symbol)" class="held-badge" data-testid="trend-held-badge">持仓</span>
                <small v-if="item.symbol_status">{{ item.symbol_status }}</small>
              </td>
              <td class="price-cell">{{ item.last_price }}</td>
              <td :class="pctClass(item.change_1h_pct)" data-testid="trend-change-1h">{{ formatPct(item.change_1h_pct) }}</td>
              <td :class="pctClass(item.change_24h_pct)" data-testid="trend-change-24h">{{ formatPct(item.change_24h_pct) }}</td>
              <td :class="pctClass(item.change_7d_pct)" data-testid="trend-change-7d">{{ formatPct(item.change_7d_pct) }}</td>
              <td>{{ item.high_24h ?? '—' }} / {{ item.low_24h ?? '—' }}</td>
              <td :title="item.usdt_volume_24h ? `原始值 ${item.usdt_volume_24h}` : ''">{{ formatVolume(item.usdt_volume_24h) }}</td>
              <td :title="item.funding_rate ? `原始值 ${item.funding_rate}` : ''">{{ formatFunding(item.funding_rate) }}</td>
              <td :title="item.open_interest ? `原始值 ${item.open_interest}` : ''">{{ formatVolume(item.open_interest) }}</td>
              <td>
                <button
                  type="button"
                  class="kline-link"
                  :class="{ active: selectedSymbol === item.symbol }"
                  :data-testid="`trend-kline-${item.symbol}`"
                  @click="selectSymbol(item.symbol)"
                >
                  {{ selectedSymbol === item.symbol ? '查看中' : 'K 线' }}
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="!filteredContracts.length && !loading" class="small-empty" data-testid="trends-table-empty">
        {{ contracts.length ? '没有符合筛选条件的合约。' : '暂无合约趋势数据。' }}
      </p>
    </section>

    <section v-if="selectedSymbol" class="panel business-panel trends-detail" data-testid="trends-detail">
      <div class="trends-panel-heading">
        <h2>{{ selectedSymbol }} 走势 <small>详情 K 线复用币股观察公开接口</small></h2>
        <div class="trends-detail-pills" role="group" aria-label="详情 K 线周期">
          <button
            type="button"
            class="trends-pill"
            :class="{ active: detailInterval === '1h' }"
            :aria-pressed="detailInterval === '1h'"
            data-testid="detail-interval-1h"
            @click="changeDetailInterval('1h')"
          >
            1 小时
          </button>
          <button
            type="button"
            class="trends-pill"
            :class="{ active: detailInterval === '1d' }"
            :aria-pressed="detailInterval === '1d'"
            data-testid="detail-interval-1d"
            @click="changeDetailInterval('1d')"
          >
            日线
          </button>
        </div>
      </div>
      <p v-if="detailError" class="trends-detail-error" data-testid="trends-detail-error">{{ detailError }}</p>
      <p v-else-if="detailLoading" class="small-empty" role="status">正在读取 {{ selectedSymbol }} 的 {{ detailInterval }} K 线…</p>
      <template v-else-if="detail">
        <div class="trends-detail-meta">
          <span>{{ detail.venue_symbol }} · {{ detail.interval_parameter }} · {{ detail.bars.length }} 根</span>
          <span>接收 {{ time(detail.received_at) }}</span>
          <span>最后一根是否收盘未核验</span>
        </div>
        <ExchangeCandleChart v-if="detail.bars.length" :bars="detail.bars" :interval="detail.interval" />
        <p v-else class="small-empty">本轮未取得可绘制的 K 线（不补零、不拼接）。</p>
      </template>
    </section>

    <details class="trends-footnote" data-testid="trends-footnote">
      <summary>口径说明、警告与源端信息（公开接口只读快照）</summary>
      <p>1 小时变化 = 最新价相对上一完整小时收盘锚点；7 天变化 = 最新价相对 7 个自然日前 UTC 日收盘锚点；24 小时变化来自平台 ticker 原文比率换算。锚点由后台 1H K 线补齐，缺失时显示「—」。</p>
      <ul v-if="warnings.length">
        <li v-for="warning in warnings" :key="warning">{{ warning }}</li>
      </ul>
      <p>接收 {{ receivedAt }} · 检查 {{ checkedAt }} · 仅观察，不构成投资建议。</p>
    </details>
  </div>
</template>

<style scoped>
.trends-disclosure { margin-bottom: 12px; }
.trends-controls {
  display: flex; flex-wrap: wrap; align-items: center; gap: 10px 14px;
  padding: 12px 16px; margin-bottom: 14px;
}
.trends-metric-pills, .trends-detail-pills {
  display: inline-flex; border: 1px solid #cbd5e1; border-radius: 6px; overflow: hidden; background: #f8fafc;
}
.trends-pill {
  padding: 5px 11px; border: 0; border-right: 1px solid #e2e8f0; background: transparent;
  color: #334155; font-size: 12px; cursor: pointer; white-space: nowrap;
}
.trends-pill:last-child { border-right: 0; }
.trends-pill:hover { background: #eff6ff; color: #1d4ed8; }
.trends-pill.active { background: #2563eb; color: #fff; font-weight: 600; }
.trends-search {
  padding: 6px 10px; border: 1px solid #cbd5e1; border-radius: 6px;
  background: #fff; color: #1e293b; font-size: 12px; min-width: 190px;
}
.trends-check { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; color: #475569; cursor: pointer; }
.trends-meta { margin-left: auto; font-size: 11px; color: #64748b; font-variant-numeric: tabular-nums; }

.trends-summary {
  display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin-bottom: 14px;
}
.summary-card {
  background: #fff; border: 1px solid #e5e9f0; border-radius: 10px; padding: 14px 16px;
  display: flex; flex-direction: column; gap: 4px; min-width: 0;
}
.summary-card span { font-size: 11px; color: #7b8798; }
.summary-card strong { font-size: 22px; color: #1e293b; font-variant-numeric: tabular-nums; }
.summary-card small { font-size: 10px; color: #9aa5b5; }

.trends-panel { padding: 16px 18px; margin-bottom: 14px; }
.trends-panel-heading {
  display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
  gap: 8px 12px; margin-bottom: 12px;
}
.trends-panel-heading h2 { margin: 0; font-size: 15px; }
.trends-panel-heading h2 small { font-size: 11px; color: #8793a5; font-weight: 400; margin-left: 6px; }
.trends-legend { font-size: 11px; color: #64748b; display: inline-flex; align-items: center; gap: 5px; }
.legend-up, .legend-down { display: inline-block; width: 10px; height: 10px; border-radius: 2px; }
.legend-up { background: rgba(208, 48, 80, 0.75); }
.legend-down { background: rgba(22, 128, 74, 0.75); }
.trends-held-count { font-size: 11px; color: #2563eb; }

.heatmap-grid {
  display: grid; grid-template-columns: repeat(auto-fill, minmax(104px, 1fr)); gap: 7px;
  max-height: 560px; overflow-y: auto; padding-right: 2px;
}
.heatmap-tile {
  position: relative; display: flex; flex-direction: column; align-items: flex-start; gap: 3px;
  min-height: 76px; padding: 8px 9px; border: 1px solid transparent; border-radius: 8px;
  text-align: left; cursor: pointer; font-variant-numeric: tabular-nums;
  transition: transform .12s ease, box-shadow .12s ease;
}
.heatmap-tile:hover { transform: translateY(-1px); box-shadow: 0 4px 12px rgba(15, 23, 42, .16); }
.heatmap-tile.active { border-color: #2563eb; box-shadow: 0 0 0 2px rgba(37, 99, 235, .25); }
.heatmap-tile.held { border-color: #f59e0b; box-shadow: inset 0 0 0 1px rgba(245, 158, 11, .65); }
.tile-symbol { font-size: 12px; font-weight: 700; letter-spacing: .2px; }
.tile-symbol small { font-size: 8px; font-weight: 400; opacity: .7; margin-left: 2px; }
.heatmap-tile strong { font-size: 14px; font-weight: 700; }
.tile-price { font-size: 10px; opacity: .82; }
.tile-held {
  position: absolute; top: 5px; right: 5px; padding: 0 4px; border-radius: 3px;
  background: #f59e0b; color: #fff; font-size: 9px; line-height: 15px;
}

.trends-table { min-width: 1080px; }
.trends-table .price-cell { font-weight: 600; color: #263750; }
.trends-table th { white-space: nowrap; }
.sort-btn {
  padding: 0; border: 0; background: transparent; color: inherit; font: inherit; cursor: pointer;
}
.sort-btn:hover { color: #2563eb; }
.held-row td { background: #fffaf0; }
.active-row td { background: #eff6ff; }
.held-badge {
  display: inline-block; margin-left: 6px; padding: 1px 5px; border-radius: 3px;
  background: #f59e0b; color: #fff; font-size: 10px; vertical-align: middle;
}
.kline-link {
  padding: 3px 9px; border: 1px solid #2f6fd0; border-radius: 3px;
  background: #fff; color: #2f6fd0; font-size: 11px; cursor: pointer;
}
.kline-link.active { background: #2f6fd0; color: #fff; }
.price-up { color: #d03050; font-weight: 600; }
.price-down { color: #16804a; font-weight: 600; }

.trends-detail { padding: 16px 18px; margin-bottom: 14px; }
.trends-detail-meta {
  display: flex; flex-wrap: wrap; gap: 6px 16px; margin-bottom: 10px;
  font-size: 11px; color: #64748b; font-variant-numeric: tabular-nums;
}
.trends-detail-error { color: #b54b41; font-size: 12px; margin: 6px 0; }

.trends-footnote {
  margin-top: 4px; padding: 10px 14px; border: 1px solid #e2e8f0; border-radius: 8px;
  background: #f8fafc; font-size: 11px; color: #64748b; line-height: 1.75;
}
.trends-footnote summary { cursor: pointer; color: #334155; font-weight: 500; }
.trends-footnote p { margin-top: 6px; }
.trends-footnote ul { margin: 6px 0 0; padding-left: 18px; color: #8a6d1b; }

@media (max-width: 900px) {
  .trends-summary { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .trends-meta { margin-left: 0; width: 100%; }
  .heatmap-grid { grid-template-columns: repeat(auto-fill, minmax(92px, 1fr)); max-height: 420px; }
}
</style>
