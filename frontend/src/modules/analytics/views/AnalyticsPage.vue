<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { NButton, NIcon } from 'naive-ui'
import { RefreshCw, ArrowUpRight, AlertTriangle } from 'lucide-vue-next'
import { getConsolidatedValuation } from '../../portfolio/api/consolidated'
import { getSnapshots } from '../../portfolio/api/snapshots'
import { decimalLabel, beijingTime } from '../../portfolio/composables/format'
import type { ConsolidatedCurrency, ConsolidatedValuationResponse } from '../../portfolio/types/consolidated'
import type { SnapshotListItem } from '../../portfolio/types/snapshots'
import { errorMessage } from '../../../shared/api/client'

const baseCurrency = ref<ConsolidatedCurrency>('CNY')
const loading = ref(false)
const error = ref('')
const valuation = ref<ConsolidatedValuationResponse | null>(null)
const snapshots = ref<SnapshotListItem[]>([])

let controller: AbortController | undefined
let revision = 0

const currencySymbol: Record<ConsolidatedCurrency, string> = { CNY: '¥', HKD: 'HK$', USD: '$' }

const totalKnownNav = computed(() => {
  const v = valuation.value
  if (!v) return 0
  const n = Number(v.net_asset_value ?? v.known_net_asset_value ?? 0)
  return Number.isFinite(n) ? n : 0
})

// 按账户原币种聚合资产分布
const currencyBreakdown = computed(() => {
  const v = valuation.value
  if (!v || totalKnownNav.value <= 0) return []
  const map = new Map<string, number>()
  for (const acc of v.accounts) {
    const val = Number(acc.base_net_asset_value ?? acc.base_known_market_value ?? 0)
    if (!Number.isFinite(val) || val <= 0) continue
    map.set(acc.currency, (map.get(acc.currency) || 0) + val)
  }
  const palette: Record<string, string> = { CNY: '#2563eb', HKD: '#0ea5e9', USD: '#6366f1' }
  return [...map.entries()]
    .map(([cur, amount]) => ({
      key: cur,
      label: cur,
      amount,
      pct: Math.round((amount / totalKnownNav.value) * 1000) / 10,
      color: palette[cur] || '#64748b',
    }))
    .sort((a, b) => b.amount - a.amount)
})

// 按单票聚合持仓集中度
const positionConcentration = computed(() => {
  const v = valuation.value
  if (!v || totalKnownNav.value <= 0) return []
  const map = new Map<string, { symbol: string; name: string; currency: string; baseAmount: number }>()
  for (const acc of v.accounts) {
    const rate = Number(acc.fx_rate_to_base ?? (acc.currency === v.base_currency ? 1 : 0))
    for (const pos of acc.positions) {
      const mv = Number(pos.market_value ?? 0)
      if (!Number.isFinite(mv) || mv <= 0 || !Number.isFinite(rate) || rate <= 0) continue
      const baseMv = mv * rate
      const existing = map.get(pos.symbol)
      if (existing) existing.baseAmount += baseMv
      else map.set(pos.symbol, { symbol: pos.symbol, name: pos.name, currency: pos.currency, baseAmount: baseMv })
    }
  }
  return [...map.values()]
    .map(item => ({
      ...item,
      pct: Math.round((item.baseAmount / totalKnownNav.value) * 1000) / 10,
    }))
    .sort((a, b) => b.baseAmount - a.baseAmount)
})

const topHoldingWarning = computed(() => {
  const top = positionConcentration.value[0]
  return top && top.pct >= 35 ? top : null
})

// 观察净值快照趋势点（按时间升序，只绘制有有效净值的点）
const trendPoints = computed(() => {
  return [...snapshots.value]
    .reverse()
    .map(item => ({
      id: item.id,
      time: item.generated_at,
      value: Number(item.net_asset_value ?? item.known_net_asset_value ?? NaN),
      complete: item.complete,
    }))
    .filter(item => Number.isFinite(item.value))
})

const trendSvg = computed(() => {
  const pts = trendPoints.value
  if (pts.length < 2) return null
  const width = 620, height = 180, padX = 24, padY = 20
  const vals = pts.map(p => p.value)
  const min = Math.min(...vals), max = Math.max(...vals)
  const span = max - min || 1
  const coords = pts.map((p, i) => {
    const x = padX + (i / (pts.length - 1)) * (width - padX * 2)
    const y = height - padY - ((p.value - min) / span) * (height - padY * 2)
    return { ...p, x: Math.round(x * 10) / 10, y: Math.round(y * 10) / 10 }
  })
  const line = coords.map(c => `${c.x},${c.y}`).join(' ')
  const area = `${coords[0]!.x},${height - padY} ${line} ${coords[coords.length - 1]!.x},${height - padY}`
  return { width, height, line, area, coords, min, max }
})

async function load() {
  const current = ++revision
  controller?.abort()
  const request = new AbortController()
  controller = request
  loading.value = true
  error.value = ''
  try {
    const [valRes, snapRes] = await Promise.all([
      getConsolidatedValuation(baseCurrency.value, { signal: request.signal }),
      getSnapshots(baseCurrency.value, 1, { signal: request.signal }),
    ])
    if (request.signal.aborted || current !== revision) return
    valuation.value = valRes
    snapshots.value = snapRes.items
  } catch (cause) {
    if (request.signal.aborted || current !== revision) return
    error.value = errorMessage(cause)
  } finally {
    if (current === revision) loading.value = false
  }
}

function selectCurrency(cur: ConsolidatedCurrency) {
  if (baseCurrency.value === cur) return
  baseCurrency.value = cur
  void load()
}

onMounted(() => { void load() })
onBeforeUnmount(() => { ++revision; controller?.abort() })
</script>

<template>
  <div class="business-page analytics-page" data-testid="analytics-page">
    <section class="page-heading">
      <div>
        <div class="eyebrow">PORTFOLIO ANALYTICS</div>
        <h1>分析研究</h1>
        <p>基于真实持仓与已冻结观察快照，检视跨币种分布、单票集中度与资产净值走势。</p>
      </div>
      <div class="an-actions">
        <div class="currency-pills" role="group" aria-label="分析基准币种">
          <button
            v-for="cur in (['CNY', 'HKD', 'USD'] as ConsolidatedCurrency[])"
            :key="cur"
            type="button"
            class="currency-pill"
            :class="{ active: baseCurrency === cur }"
            @click="selectCurrency(cur)"
          >
            {{ cur }}
          </button>
        </div>
        <NButton size="small" type="primary" :loading="loading" @click="load">
          <template #icon><NIcon :component="RefreshCw" /></template>
          刷新分析
        </NButton>
      </div>
    </section>

    <p v-if="error" role="alert" class="an-error">读取分析数据失败：{{ error }}</p>

    <div v-if="topHoldingWarning" class="panel an-risk-alert">
      <NIcon :component="AlertTriangle" size="18" />
      <span>
        单票集中度提醒：<strong>{{ topHoldingWarning.symbol }}（{{ topHoldingWarning.name }}）</strong>
        约占已覆盖净资产的 <strong>{{ topHoldingWarning.pct }}%</strong>，请结合个人风险承受度复核仓位结构。
      </span>
    </div>

    <div class="an-grid">
      <!-- 币种与账户结构 -->
      <section class="panel business-panel an-card">
        <header class="an-card-head">
          <h2>币种分布（折算 {{ baseCurrency }}）</h2>
          <RouterLink to="/portfolio" class="tr-btn ghost">账本明细 <NIcon :component="ArrowUpRight" size="14" /></RouterLink>
        </header>
        <div v-if="currencyBreakdown.length" class="bar-list">
          <div v-for="row in currencyBreakdown" :key="row.key" class="bar-item">
            <div class="bar-meta">
              <strong>{{ row.label }} 账户</strong>
              <span class="tr-num">{{ currencySymbol[baseCurrency] }}{{ decimalLabel(row.amount.toFixed(2)) }} · {{ row.pct }}%</span>
            </div>
            <div class="bar-track">
              <div class="bar-fill" :style="{ width: `${Math.min(100, row.pct)}%`, background: row.color }"></div>
            </div>
          </div>
        </div>
        <div v-else class="an-empty">
          <p>暂无已覆盖的账户资产数据。前往「资产组合」创建账户并录入资金与持仓后，此处自动生成分布图。</p>
          <RouterLink to="/portfolio" class="tr-btn">前往资产组合</RouterLink>
        </div>
      </section>

      <!-- 单票集中度 Top 持仓 -->
      <section class="panel business-panel an-card">
        <header class="an-card-head">
          <h2>单票持仓集中度</h2>
          <span class="an-sub">按估值占已覆盖净资产比例排序</span>
        </header>
        <div v-if="positionConcentration.length" class="bar-list">
          <div v-for="pos in positionConcentration.slice(0, 8)" :key="pos.symbol" class="bar-item">
            <div class="bar-meta">
              <RouterLink :to="{ path: '/market/history', query: { symbol: pos.symbol } }" class="pos-link">
                <strong>{{ pos.symbol }}</strong> <small>{{ pos.name }}</small>
              </RouterLink>
              <span class="tr-num">{{ currencySymbol[baseCurrency] }}{{ decimalLabel(pos.baseAmount.toFixed(2)) }} · <strong>{{ pos.pct }}%</strong></span>
            </div>
            <div class="bar-track">
              <div class="bar-fill" :style="{ width: `${Math.min(100, pos.pct)}%`, background: pos.pct >= 35 ? '#dc2626' : '#2563eb' }"></div>
            </div>
          </div>
        </div>
        <div v-else class="an-empty">
          <p>当前暂无有效估值的股票持仓。录入买入流水并刷新估值后即可检视集中度。</p>
        </div>
      </section>
    </div>

    <!-- 观察净值快照趋势 -->
    <section class="panel business-panel an-card">
      <header class="an-card-head">
        <div>
          <h2>观察净值快照趋势（{{ baseCurrency }}）</h2>
          <p class="an-sub">基于「资产组合 → 观察快照」冻结的历史记录绘制，绝不补造或篡改历史节点</p>
        </div>
        <RouterLink to="/portfolio" class="tr-btn">去生成观察快照</RouterLink>
      </header>

      <div v-if="trendSvg" class="trend-wrap">
        <svg :viewBox="`0 0 ${trendSvg.width} ${trendSvg.height}`" class="trend-svg" role="img" aria-label="观察净值快照折线图">
          <defs>
            <linearGradient id="trNavGrad" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="#2563eb" stop-opacity="0.22" />
              <stop offset="100%" stop-color="#2563eb" stop-opacity="0.01" />
            </linearGradient>
          </defs>
          <polygon :points="trendSvg.area" fill="url(#trNavGrad)" />
          <polyline :points="trendSvg.line" fill="none" stroke="#2563eb" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round" />
          <circle v-for="pt in trendSvg.coords" :key="pt.id" :cx="pt.x" :cy="pt.y" r="4" fill="#ffffff" stroke="#2563eb" stroke-width="2" />
        </svg>
        <div class="trend-legend tr-num">
          <span>区间低点：{{ currencySymbol[baseCurrency] }}{{ decimalLabel(trendSvg.min.toFixed(2)) }}</span>
          <span>区间高点：{{ currencySymbol[baseCurrency] }}{{ decimalLabel(trendSvg.max.toFixed(2)) }}</span>
          <span>共 {{ trendPoints.length }} 个冻结快照（最新 {{ beijingTime(trendPoints[trendPoints.length - 1]?.time) }}）</span>
        </div>
      </div>
      <div v-else class="an-empty">
        <p>{{ trendPoints.length === 1 ? '当前仅有 1 条观察快照，至少冻结 2 条后即可绘制趋势曲线。' : '尚未冻结任何观察快照。可在「资产组合 → 观察快照」随时冻结当前资产状态。' }}</p>
      </div>
    </section>

    <details class="tr-disclosure-fold">
      <summary>口径边界说明（观察估值 · 非正式日终收益曲线）</summary>
      <p>当前分析基于观察估值与手工冻结的观察快照，价格来自跨市场异步公开报价、汇率来自已归档日参考汇率；正式日终统一快照、当日盈亏及价格/汇率收益归因拆解待阶段 0 行情与正式日终口径核验完成后启用。</p>
    </details>
  </div>
</template>

<style scoped>
.analytics-page { gap: 20px; }
.an-actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.currency-pills { display: inline-flex; padding: 3px; border-radius: 9px; background: var(--tr-surface); border: 1px solid var(--tr-border); }
.currency-pill { border: 0; background: transparent; color: var(--tr-text-secondary); padding: 4px 11px; border-radius: 6px; font-size: 12px; font-weight: 600; cursor: pointer; }
.currency-pill.active { background: var(--tr-brand); color: #fff; }
.an-error { color: var(--tr-up); font-size: 13px; }
.an-risk-alert { padding: 12px 16px; display: flex; align-items: center; gap: 10px; background: var(--tr-warn-soft); border-color: #fde68a; color: var(--tr-warn); font-size: 13px; }
.an-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 18px; }
.an-card { display: grid; gap: 16px; align-content: start; }
.an-card-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap; }
.an-card-head h2 { margin-bottom: 0; }
.an-sub { font-size: 12px; color: var(--tr-text-muted); margin-top: 3px; }
.bar-list { display: grid; gap: 14px; }
.bar-item { display: grid; gap: 6px; }
.bar-meta { display: flex; justify-content: space-between; align-items: baseline; gap: 10px; font-size: 13px; }
.bar-meta strong { color: var(--tr-text); }
.bar-meta small { color: var(--tr-text-muted); font-size: 11px; margin-left: 4px; }
.pos-link:hover strong { color: var(--tr-brand); }
.bar-track { height: 8px; border-radius: 999px; background: var(--tr-surface-muted); overflow: hidden; }
.bar-fill { height: 100%; border-radius: 999px; transition: width 0.25s ease; }
.an-empty { padding: 20px; border-radius: 10px; background: var(--tr-surface-soft); border: 1px dashed var(--tr-border-strong); display: grid; gap: 10px; justify-items: start; font-size: 13px; color: var(--tr-text-secondary); }
.trend-wrap { display: grid; gap: 12px; }
.trend-svg { width: 100%; height: auto; max-height: 210px; background: var(--tr-surface-soft); border: 1px solid var(--tr-border); border-radius: 10px; }
.trend-legend { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 10px; font-size: 12px; color: var(--tr-text-secondary); }

@media (max-width: 960px) {
  .an-grid { grid-template-columns: 1fr; }
}
</style>
