<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { NButton, NIcon } from 'naive-ui'
import { RefreshCw, ArrowUpRight, AlertTriangle, TrendingUp, ShieldAlert, PieChart, Wallet } from 'lucide-vue-next'
import { getAnalyticsOverview, getPortfolioRisk, type AnalyticsOverviewResponse, type PortfolioRiskResponse, type RiskFlagStatus } from '../api'
import { decimalLabel, beijingTime } from '../../portfolio/composables/format'
import type { ConsolidatedCurrency } from '../../portfolio/types/consolidated'
import { errorMessage } from '../../../shared/api/client'
import BacktestPanel from '../components/BacktestPanel.vue'
import PortfolioBacktestPanel from '../components/PortfolioBacktestPanel.vue'
import PortfolioObservationPanel from '../components/PortfolioObservationPanel.vue'
import GridPanel from '../components/GridPanel.vue'
import AttributionPanel from '../components/AttributionPanel.vue'
import RiskContributionPanel from '../components/RiskContributionPanel.vue'
import StressTestPanel from '../components/StressTestPanel.vue'
import ObservationPanel from '../components/ObservationPanel.vue'

const baseCurrency = ref<ConsolidatedCurrency>('CNY')
// 保存观察后递增，让台账面板重新拉取；避免两个组件之间直接持有引用。
const observationKey = ref(0)
const loading = ref(false)
const error = ref('')
const overview = ref<AnalyticsOverviewResponse | null>(null)
const risk = ref<PortfolioRiskResponse | null>(null)
const riskError = ref('')

let controller: AbortController | undefined
let revision = 0

const currencySymbol: Record<ConsolidatedCurrency, string> = { CNY: '¥', HKD: 'HK$', USD: '$' }
const palette: Record<string, string> = {
  CNY: '#2563eb', HKD: '#0ea5e9', USD: '#6366f1',
  CN: '#2563eb', HK: '#0ea5e9', US: '#6366f1', CASH: '#94a3b8',
}

function fmtMoney(val: string | null | undefined): string {
  if (val == null) return '未覆盖'
  const sign = val.startsWith('-') ? '-' : ''
  const abs = sign ? val.slice(1) : val
  return `${sign}${currencySymbol[baseCurrency.value]}${decimalLabel(abs)}`
}

function fmtSignedMoney(val: string | null | undefined): string {
  if (val == null) return '未覆盖'
  const n = Number(val)
  if (!Number.isFinite(n)) return '—'
  if (n === 0) return `${currencySymbol[baseCurrency.value]}0`
  const prefix = n > 0 ? '+' : '-'
  return `${prefix}${currencySymbol[baseCurrency.value]}${decimalLabel(val.replace(/^-/, ''))}`
}

function pnlClass(val: string | null | undefined): string {
  if (val == null) return 'neutral'
  const n = Number(val)
  if (!Number.isFinite(n) || n === 0) return 'neutral'
  return n > 0 ? 'up' : 'down'
}

const topWarning = computed(() => overview.value?.top_positions?.find(item => item.concentration_warning) || null)

const hhiLevel = computed(() => {
  const raw = overview.value?.hhi_index
  if (!raw) return null
  const val = Number(raw)
  if (!Number.isFinite(val)) return null
  if (val >= 2500) return { label: '高度集中', cls: 'up' }
  if (val >= 1500) return { label: '中度集中', cls: 'warn' }
  return { label: '相对分散', cls: 'down' }
})

// 风险旗标四态：alert 已触发、watch 接近阈值、ok 有完整证据且正常、unavailable 数据不足。
// 缺证据一律显示「数据不足」，绝不渲染成 0 或「正常」。
const riskStatusMeta: Record<RiskFlagStatus, { cls: string; text: string }> = {
  alert: { cls: 'up', text: '已触发' },
  watch: { cls: 'warn', text: '接近阈值' },
  ok: { cls: 'down', text: '正常' },
  unavailable: { cls: 'neutral', text: '数据不足' },
}
const riskMetricLabels: Record<string, string> = {
  top_holding_pct: '第一重仓',
  max_drawdown_pct: '最大回撤',
  worst_unrealized_pct: '最差观察亏损',
  worst_symbol: '标的',
  total_positions: '持仓数',
  missing_price: '缺价',
  stale_price: '过期价',
}
const pctMetrics = new Set(['top_holding_pct', 'max_drawdown_pct', 'worst_unrealized_pct'])
const riskMetricText = (key: string, value: string) => (pctMetrics.has(key) ? `${value}%` : value)
const alertCount = computed(() => (risk.value?.flags || []).filter(item => item.status === 'alert').length)
const watchCount = computed(() => (risk.value?.flags || []).filter(item => item.status === 'watch').length)

const trendSvg = computed(() => {
  const rows = overview.value?.nav_trend || []
  const groups: { id: string; time: string; value: number; complete: boolean }[][] = []
  let group: { id: string; time: string; value: number; complete: boolean }[] = []
  let included = 0
  rows.forEach((item, index) => {
    const value = item.net_asset_value == null ? NaN : Number(item.net_asset_value)
    const valid = item.complete && Number.isFinite(value) && value > 0
    const previous = rows[index - 1]
    const linked = index === 0 || Boolean(valid && previous?.complete && item.comparison_status === 'COMPARABLE'
      && item.previous_snapshot_id === previous.snapshot_id && item.external_flow_count === 0
      && item.external_net_flow != null && Number(item.external_net_flow) === 0)
    if (!valid) {
      if (group.length) groups.push(group)
      group = []
      return
    }
    included += 1
    if (!linked) {
      if (group.length) groups.push(group)
      group = []
    }
    group.push({ id: item.snapshot_id, time: item.generated_at, value, complete: item.complete })
  })
  if (group.length) groups.push(group)
  const usable = groups.filter(items => items.length >= 2)
  const pts = usable.flat()
  if (!pts.length) return null
  const width = 640, height = 190, padX = 24, padY = 20
  const vals = pts.map(point => point.value)
  const min = Math.min(...vals), max = Math.max(...vals)
  const span = max - min || 1
  let position = 0
  const segments = usable.map(items => {
    const coords = items.map(point => {
      const x = padX + (position / Math.max(1, pts.length - 1)) * (width - padX * 2)
      position += 1
      const y = height - padY - ((point.value - min) / span) * (height - padY * 2)
      return { ...point, x: Math.round(x * 10) / 10, y: Math.round(y * 10) / 10 }
    })
    const line = coords.map(point => `${point.x},${point.y}`).join(' ')
    const area = `${coords[0]!.x},${height - padY} ${line} ${coords[coords.length - 1]!.x},${height - padY}`
    return { id: coords[0]!.id, line, area, coords }
  })
  return { width, height, segments, min, max, count: pts.length, included, latestAt: pts[pts.length - 1]!.time }
})

const drawdownSvg = computed(() => {
  const rows = overview.value?.drawdown.points || []
  const groups = new Map<string, typeof rows>()
  for (const point of rows) {
    const group = groups.get(point.segment_id) || []
    group.push(point)
    groups.set(point.segment_id, group)
  }
  const usable = [...groups.entries()].map(([id, points]) => ({ id, points })).filter(item => item.points.length >= 2)
  const pts = usable.flatMap(item => item.points)
  if (!pts.length) return null
  const width = 640, height = 132, padX = 24, padY = 14
  const max = Math.max(...pts.map(point => Number(point.drawdown_pct))) || 1
  let position = 0
  const segments = usable.map(item => {
    const coords = item.points.map(point => {
      const x = padX + position / Math.max(1, pts.length - 1) * (width - padX * 2)
      position += 1
      const y = padY + Number(point.drawdown_pct) / max * (height - padY * 2)
      return { x: Math.round(x * 10) / 10, y: Math.round(y * 10) / 10 }
    })
    return { id: item.id, line: coords.map(point => `${point.x},${point.y}`).join(' ') }
  })
  return { width, height, segments, max, count: pts.length }
})
const recoveryLabel = (status: string) => ({ RECOVERED: '已恢复峰值', UNDERWATER: '仍在水下', DATA_GAP: '数据缺口，无法判定', INSUFFICIENT: '快照不足', NO_DRAWDOWN: '未观察到回撤' }[status] || status)

async function load() {
  const current = ++revision
  controller?.abort()
  const request = new AbortController()
  controller = request
  loading.value = true
  error.value = ''
  riskError.value = ''
  try {
    // 风险旗标是独立端点：它失败不应连带让概览整页不可读。
    const [data, riskData] = await Promise.all([
      getAnalyticsOverview(baseCurrency.value, 60, { signal: request.signal }),
      getPortfolioRisk(baseCurrency.value, 60, { signal: request.signal }).catch((cause: unknown) => {
        if (!request.signal.aborted) riskError.value = errorMessage(cause)
        return null
      }),
    ])
    if (request.signal.aborted || current !== revision) return
    overview.value = data
    risk.value = riskData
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
        <p>由后端十进制引擎统一聚合：回报拆解、跨市场/币种结构、单票集中度 HHI 与观察净值最大回撤。</p>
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

    <div v-if="topWarning" class="panel an-risk-alert" data-testid="concentration-alert">
      <NIcon :component="AlertTriangle" size="18" />
      <span>
        单票集中度提醒：<strong>{{ topWarning.symbol }}（{{ topWarning.name }}）</strong>
        占已覆盖净资产的 <strong>{{ topWarning.weight_pct }}%</strong>（超过 35% 阈值），请结合风险承受度复核仓位结构。
      </span>
    </div>

    <section v-if="overview" class="an-kpi-grid">
      <article class="panel an-kpi">
        <div class="an-kpi-head">
          <span>净资产总额（{{ baseCurrency }}）</span>
          <NIcon :component="Wallet" size="16" class="an-icon" />
        </div>
        <strong class="tr-num">{{ fmtMoney(overview.complete ? overview.net_asset_value : overview.known_net_asset_value) }}</strong>
        <div class="an-kpi-foot">
          <span class="tr-pill" :class="overview.complete ? 'brand' : 'warn'">
            {{ overview.complete ? `覆盖 ${overview.valued_accounts}/${overview.total_accounts} 账户` : '已覆盖小计' }}
          </span>
          <span v-if="overview.position_ratio_pct" class="an-sub">仓位 {{ overview.position_ratio_pct }}% · 现金 {{ overview.cash_ratio_pct }}%</span>
        </div>
      </article>

      <article class="panel an-kpi">
        <div class="an-kpi-head">
          <span>观察总回报（{{ baseCurrency }}）</span>
          <NIcon :component="TrendingUp" size="16" class="an-icon" />
        </div>
        <strong class="tr-num" :class="`${pnlClass(overview.returns.total_observation_return)}-txt`">
          {{ fmtSignedMoney(overview.returns.total_observation_return) }}
        </strong>
        <div class="an-kpi-foot tr-num">
          <span class="an-sub">未实现 {{ fmtSignedMoney(overview.returns.known_unrealized_pnl) }}</span>
          <span class="an-sub">已实现 {{ fmtSignedMoney(overview.returns.known_realized_pnl) }}</span>
        </div>
      </article>

      <article class="panel an-kpi">
        <div class="an-kpi-head">
          <span>组合集中度（HHI 指数）</span>
          <NIcon :component="PieChart" size="16" class="an-icon" />
        </div>
        <strong class="tr-num">{{ overview.hhi_index ?? '—' }}</strong>
        <div class="an-kpi-foot">
          <span v-if="hhiLevel" class="tr-pill" :class="hhiLevel.cls">{{ hhiLevel.label }}</span>
          <span v-if="overview.top_holding_pct" class="an-sub">第一重仓 {{ overview.top_holding_pct }}%</span>
          <span v-else class="an-sub">暂无有效持仓</span>
        </div>
      </article>

      <article class="panel an-kpi">
        <div class="an-kpi-head">
          <span>观察快照最大回撤</span>
          <NIcon :component="ShieldAlert" size="16" class="an-icon" />
        </div>
        <strong class="tr-num">{{ overview.drawdown.max_drawdown_pct ? `-${overview.drawdown.max_drawdown_pct}%` : '—' }}</strong>
        <div class="an-kpi-foot">
          <span class="an-sub">连续可比快照 {{ overview.drawdown.included_snapshots }} 条 · 排除区间 {{ overview.drawdown.excluded_intervals }} 个</span>
          <span class="an-sub">当前回撤 {{ overview.drawdown.current_drawdown_pct == null ? '未覆盖' : `-${overview.drawdown.current_drawdown_pct}%` }}</span>
          <span class="an-sub">{{ recoveryLabel(overview.drawdown.recovery_status) }}<template v-if="overview.drawdown.recovery_days != null"> · 峰值恢复用时 {{ overview.drawdown.recovery_days }} 天</template></span>
          <span v-if="overview.drawdown.peak_at && overview.drawdown.trough_at" class="an-sub">高水位 {{ beijingTime(overview.drawdown.peak_at) }} · 谷底 {{ beijingTime(overview.drawdown.trough_at) }}</span>
          <span v-if="overview.drawdown.cumulative_interval_pnl" class="an-sub tr-num">观察区间盈亏 {{ fmtSignedMoney(overview.drawdown.cumulative_interval_pnl) }}</span>
        </div>
      </article>
    </section>

    <section v-if="risk" class="panel business-panel an-card" data-testid="risk-flags">
      <header class="an-card-head">
        <div>
          <h2>组合风险旗标</h2>
          <p class="an-sub">缺数据一律标「数据不足」，不把未知伪装成正常；本系统不设置止损价，亏损旗标仅为观察口径</p>
        </div>
        <div class="risk-summary">
          <span class="tr-pill" :class="alertCount ? 'up' : 'neutral'">已触发 {{ alertCount }}</span>
          <span class="tr-pill" :class="watchCount ? 'warn' : 'neutral'">接近阈值 {{ watchCount }}</span>
          <span class="an-sub tr-num">有价 {{ risk.coverage.priced_positions }}/{{ risk.coverage.total_positions }}</span>
        </div>
      </header>
      <div class="risk-grid">
        <article
          v-for="flag in risk.flags"
          :key="flag.key"
          class="risk-card"
          :class="`is-${flag.status}`"
          :data-testid="`risk-flag-${flag.key}`"
        >
          <div class="risk-top">
            <strong>{{ flag.label }}</strong>
            <span class="tr-pill" :class="riskStatusMeta[flag.status].cls">{{ riskStatusMeta[flag.status].text }}</span>
          </div>
          <p>{{ flag.detail }}</p>
          <div v-if="Object.keys(flag.metrics || {}).length" class="risk-metrics tr-num">
            <span v-for="(value, key) in (flag.metrics || {})" :key="key">
              {{ riskMetricLabels[key] || key }} {{ riskMetricText(key, value) }}
            </span>
          </div>
        </article>
      </div>
      <p v-if="risk.coverage.missing_price || risk.coverage.stale_price" class="an-sub">
        价格覆盖 {{ risk.coverage.priced_positions }}/{{ risk.coverage.total_positions }}：缺价
        {{ risk.coverage.missing_price }} 只、过期 {{ risk.coverage.stale_price }} 只。缺价与过期会让集中度、回撤与亏损判断降级为「数据不足」。
      </p>
      <p v-for="warning in risk.warnings" :key="warning" class="an-sub">{{ warning }}</p>
    </section>
    <p v-else-if="riskError" role="alert" class="an-error">风险旗标读取失败：{{ riskError }}</p>

    <section v-if="overview" class="panel business-panel an-card">
      <header class="an-card-head">
        <div>
          <h2>观察回报结构拆解（{{ baseCurrency }}）</h2>
          <p class="an-sub">按当前有效日参考汇率与观察报价合并，与原币账本事实保持可追溯</p>
        </div>
        <RouterLink to="/portfolio" class="tr-btn ghost">账本明细 <NIcon :component="ArrowUpRight" size="14" /></RouterLink>
      </header>
      <div class="return-strip tr-num">
        <div class="return-cell">
          <span>未实现盈亏</span>
          <strong :class="`${pnlClass(overview.returns.known_unrealized_pnl)}-txt`">{{ fmtSignedMoney(overview.returns.known_unrealized_pnl) }}</strong>
        </div>
        <div class="return-cell">
          <span>累计已实现盈亏</span>
          <strong :class="`${pnlClass(overview.returns.known_realized_pnl)}-txt`">{{ fmtSignedMoney(overview.returns.known_realized_pnl) }}</strong>
        </div>
        <div class="return-cell">
          <span>累计现金分红</span>
          <strong :class="`${pnlClass(overview.returns.known_dividend_income)}-txt`">{{ fmtSignedMoney(overview.returns.known_dividend_income) }}</strong>
        </div>
        <div class="return-cell">
          <span>独立费用支出</span>
          <strong>{{ fmtMoney(overview.returns.known_standalone_fees) }}</strong>
        </div>
      </div>
    </section>

    <div v-if="overview" class="an-grid">
      <section class="panel business-panel an-card">
        <header class="an-card-head">
          <h2>市场与现金结构</h2>
          <span class="an-sub">CN / HK / US 持仓与现金占比</span>
        </header>
        <div v-if="overview.by_market?.length" class="bar-list">
          <div v-for="row in overview.by_market" :key="row.key" class="bar-item">
            <div class="bar-meta">
              <strong>{{ row.label }}</strong>
              <span class="tr-num">{{ fmtMoney(row.amount) }} · <strong>{{ row.weight_pct }}%</strong></span>
            </div>
            <div class="bar-track">
              <div class="bar-fill" :style="{ width: `${Math.min(100, Number(row.weight_pct))}%`, background: palette[row.key] || '#2563eb' }"></div>
            </div>
          </div>
        </div>
        <div v-else class="an-empty">
          <p>暂无已覆盖的资产结构数据。前往「资产组合」创建账户并录入资金或持仓后自动生成。</p>
          <RouterLink to="/portfolio" class="tr-btn">前往资产组合</RouterLink>
        </div>
      </section>

      <section class="panel business-panel an-card">
        <header class="an-card-head">
          <h2>币种分布（折算 {{ baseCurrency }}）</h2>
          <span class="an-sub">CNY / HKD / USD 账户权重</span>
        </header>
        <div v-if="overview.by_currency?.length" class="bar-list">
          <div v-for="row in overview.by_currency" :key="row.key" class="bar-item">
            <div class="bar-meta">
              <strong>{{ row.label }}</strong>
              <span class="tr-num">{{ fmtMoney(row.amount) }} · <strong>{{ row.weight_pct }}%</strong></span>
            </div>
            <div class="bar-track">
              <div class="bar-fill" :style="{ width: `${Math.min(100, Number(row.weight_pct))}%`, background: palette[row.key] || '#2563eb' }"></div>
            </div>
          </div>
        </div>
        <div v-else class="an-empty">
          <p>暂无币种分布数据。</p>
        </div>
      </section>
    </div>

    <section v-if="overview" class="panel business-panel an-card">
      <header class="an-card-head">
        <div>
          <h2>单票持仓集中度与未实现盈亏</h2>
          <p class="an-sub">点击标的代码直达历史 K 线与指标图表</p>
        </div>
        <span class="an-sub">共 {{ overview.top_positions?.length || 0 }} 只有效估值标的</span>
      </header>
      <div v-if="overview.top_positions?.length" class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>标的</th>
              <th>市场 / 币种</th>
              <th>折算市值 ({{ baseCurrency }})</th>
              <th>仓位占比</th>
              <th>未实现盈亏 ({{ baseCurrency }})</th>
              <th>状态</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="pos in overview.top_positions" :key="pos.symbol">
              <td>
                <RouterLink :to="{ path: '/market/history', query: { symbol: pos.symbol } }" class="pos-link">
                  <strong>{{ pos.symbol }}</strong>
                  <small>{{ pos.name }}</small>
                </RouterLink>
              </td>
              <td>{{ pos.market }} · {{ pos.currency }}</td>
              <td class="tr-num">{{ fmtMoney(pos.base_market_value) }}</td>
              <td class="tr-num"><strong>{{ pos.weight_pct }}%</strong></td>
              <td class="tr-num">
                <span class="tr-pill" :class="pnlClass(pos.base_unrealized_pnl)">
                  {{ fmtSignedMoney(pos.base_unrealized_pnl) }}
                </span>
              </td>
              <td>
                <span v-if="pos.concentration_warning" class="tr-pill warn">高集中度</span>
                <span v-else class="tr-pill neutral">正常</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-else class="an-empty">
        <p>当前暂无有效估值的持仓记录。录入买入流水并刷新估值后即可展示单票集中度排行。</p>
      </div>
    </section>

    <section v-if="overview" class="panel business-panel an-card">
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
          <g v-for="segment in trendSvg.segments" :key="segment.id">
            <polygon :points="segment.area" fill="url(#trNavGrad)" />
            <polyline :points="segment.line" fill="none" stroke="#2563eb" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round" />
            <circle v-for="pt in segment.coords" :key="pt.id" :cx="pt.x" :cy="pt.y" r="4" fill="#ffffff" stroke="#2563eb" stroke-width="2" />
          </g>
        </svg>
        <div class="trend-legend tr-num">
          <span>区间低点：{{ fmtMoney(trendSvg.min.toFixed(2)) }}</span>
          <span>区间高点：{{ fmtMoney(trendSvg.max.toFixed(2)) }}</span>
          <span>共 {{ trendSvg.count }} 个冻结快照（最新 {{ beijingTime(trendSvg.latestAt) }}）</span>
        </div>
      </div>
      <div v-else class="an-empty">
        <p>{{ (overview.nav_trend?.length || 0) === 1 ? '当前仅有 1 条观察快照，至少冻结 2 条连续、完整且无外部资金流的快照后即可绘制曲线。' : '尚未冻结任何观察快照。可在「资产组合 → 观察快照」随时冻结当前资产状态。' }}</p>
      </div>

      <div class="drawdown-section" data-testid="drawdown-analysis">
        <div>
          <h3>连续区间回撤曲线</h3>
          <p class="an-sub">只串联相邻、估值完整、账本可比且无外部入出金的快照区间；缺口会断开，不会跨越推算。</p>
        </div>
        <svg v-if="drawdownSvg" :viewBox="`0 0 ${drawdownSvg.width} ${drawdownSvg.height}`" class="drawdown-svg" role="img" aria-label="组合连续区间回撤水下曲线">
          <line x1="24" y1="14" :x2="drawdownSvg.width - 24" y2="14" class="drawdown-baseline" />
          <polyline v-for="segment in drawdownSvg.segments" :key="segment.id" :points="segment.line" fill="none" class="drawdown-line" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round" />
        </svg>
        <p v-else class="an-sub">当前没有足够的连续完整无外部资金流快照，回撤曲线未覆盖。</p>
        <p v-if="drawdownSvg" class="an-sub">曲线仅覆盖 {{ drawdownSvg.count }} 个快照；最高水下幅度 {{ drawdownSvg.max.toFixed(2) }}%。线段断开表示区间不满足计算条件。</p>
      </div>
    </section>

    <BacktestPanel @saved="observationKey += 1" />

    <PortfolioBacktestPanel @saved="observationKey += 1" />

    <PortfolioObservationPanel :refresh-key="observationKey" />

    <GridPanel />

    <ObservationPanel :refresh-key="observationKey" />

    <RiskContributionPanel :base-currency="baseCurrency" />

    <StressTestPanel :base-currency="baseCurrency" />

    <AttributionPanel :base-currency="baseCurrency" />

    <details class="tr-disclosure-fold">
      <summary>口径边界说明（观察估值 · 非正式日终收益归因）</summary>
      <p v-for="w in overview?.warnings || []" :key="w">{{ w }}</p>
      <p v-for="w in overview?.returns.warnings || []" :key="w">{{ w }}</p>
      <p>正式日终统一快照、当日盈亏及价格/汇率收益归因拆解待阶段 0 行情与正式日终口径核验完成后启用。</p>
    </details>
  </div>
</template>

<style scoped>
.analytics-page { gap: 18px; }
.an-actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.currency-pills { display: inline-flex; padding: 3px; border-radius: 9px; background: var(--tr-surface); border: 1px solid var(--tr-border); }
.currency-pill { border: 0; background: transparent; color: var(--tr-text-secondary); padding: 4px 11px; border-radius: 6px; font-size: 12px; font-weight: 600; cursor: pointer; }
.currency-pill.active { background: var(--tr-brand); color: #fff; }
.an-error { color: var(--tr-up); font-size: 13px; }
.an-risk-alert { padding: 12px 16px; display: flex; align-items: center; gap: 10px; background: var(--tr-warn-soft); border-color: #fde68a; color: var(--tr-warn); font-size: 13px; }

.an-kpi-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; }
.an-kpi { padding: 18px 20px; display: grid; gap: 10px; align-content: space-between; }
.an-kpi-head { display: flex; justify-content: space-between; align-items: center; font-size: 12px; font-weight: 600; color: var(--tr-text-secondary); }
.an-icon { color: var(--tr-brand); }
.an-kpi strong { font-size: 22px; font-weight: 750; color: var(--tr-text); overflow-wrap: anywhere; }
.an-kpi-foot { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; font-size: 12px; }
.up-txt { color: var(--tr-up) !important; }
.down-txt { color: var(--tr-down) !important; }

.return-strip { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
.return-cell { padding: 14px; border-radius: 10px; background: var(--tr-surface-soft); border: 1px solid var(--tr-border); display: grid; gap: 6px; }
.return-cell span { font-size: 12px; color: var(--tr-text-secondary); }
.return-cell strong { font-size: 18px; font-weight: 700; color: var(--tr-text); }

.an-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 18px; }
.risk-summary { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.risk-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; }
.risk-card { padding: 13px 14px; border-radius: 10px; background: var(--tr-surface-soft); border: 1px solid var(--tr-border); display: grid; gap: 7px; align-content: start; }
.risk-card.is-alert { border-color: #fecaca; background: var(--tr-up-soft); }
.risk-card.is-watch { border-color: #fde68a; background: var(--tr-warn-soft); }
.risk-card.is-unavailable { border-style: dashed; }
.risk-top { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.risk-top strong { font-size: 13px; color: var(--tr-text); }
.risk-card p { font-size: 12px; line-height: 1.6; color: var(--tr-text-secondary); }
.risk-metrics { display: flex; flex-wrap: wrap; gap: 6px 10px; font-size: 11px; color: var(--tr-text-muted); }
.an-card { display: grid; gap: 16px; align-content: start; }
.an-card-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap; }
.an-card-head h2 { margin-bottom: 0; }
.an-sub { font-size: 12px; color: var(--tr-text-muted); margin-top: 2px; }
.bar-list { display: grid; gap: 14px; }
.bar-item { display: grid; gap: 6px; }
.bar-meta { display: flex; justify-content: space-between; align-items: baseline; gap: 10px; font-size: 13px; }
.bar-meta strong { color: var(--tr-text); }
.pos-link:hover strong { color: var(--tr-brand); }
.bar-track { height: 8px; border-radius: 999px; background: var(--tr-surface-muted); overflow: hidden; }
.bar-fill { height: 100%; border-radius: 999px; transition: width 0.25s ease; }
.an-empty { padding: 20px; border-radius: 10px; background: var(--tr-surface-soft); border: 1px dashed var(--tr-border-strong); display: grid; gap: 10px; justify-items: start; font-size: 13px; color: var(--tr-text-secondary); }
.trend-wrap { display: grid; gap: 12px; }
.trend-svg { width: 100%; height: auto; max-height: 210px; background: var(--tr-surface-soft); border: 1px solid var(--tr-border); border-radius: 10px; }
.trend-legend { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 10px; font-size: 12px; color: var(--tr-text-secondary); }
.drawdown-section { display: grid; gap: 8px; border-top: 1px solid var(--tr-border); padding-top: 14px; }
.drawdown-section h3 { margin: 0; font-size: 14px; }
.drawdown-svg { width: 100%; height: auto; max-height: 150px; background: var(--tr-surface-soft); border: 1px solid var(--tr-border); border-radius: 10px; }
.drawdown-baseline { stroke: var(--tr-border-strong); stroke-width: 1; stroke-dasharray: 4 3; }
.drawdown-line { stroke: var(--tr-down); }

@media (max-width: 1180px) {
  .an-kpi-grid, .return-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 960px) {
  .an-grid { grid-template-columns: 1fr; }
}
@media (max-width: 640px) {
  .an-kpi-grid, .return-strip { grid-template-columns: 1fr; }
}
</style>
