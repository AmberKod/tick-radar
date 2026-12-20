<script setup lang="ts">
/** Bitget USDT 永续合约趋势页（围绕「我的持仓 + 我的候选」两个视角）。
 *
 * 顶部页签：我的持仓（合并持仓明细与趋势指标）/ 我的候选（手工候选池，可搜索添加与移除）/
 * 全部合约（全量热力图与排行，作为候选添加池）。
 * 热力图 + 可排序表 + 右侧抽屉详情 K 线；涨跌颜色按 A 股习惯红涨绿跌；缺失锚点显示「—」，不补 0。
 * 性能与体验：热力图与全量表格设渲染上限（可展开/加载更多），页面可见时每 60 秒静默刷新，
 * 页签与涨跌口径偏好保存在本地。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { NAlert, NButton } from 'naive-ui'
import { errorMessage } from '../../../shared/api/client'
import { getPositions } from '../../exchange_account/api'
import { accountModeLabels } from '../../exchange_account/types'
import type {
  ExchangeAccountMode,
  ExchangeAccountSummaryDTO,
  ExchangePositionDTO,
} from '../../exchange_account/types'
import { getExchangeCandles } from '../../exchange_quotes/api'
import ExchangeCandleChart from '../../exchange_quotes/components/ExchangeCandleChart.vue'
import type { ExchangeCandlesResponse } from '../../exchange_quotes/types'
import * as api from '../api'
import {
  trendMetricLabels,
  trendQualityLabels,
  trendVenueLabels,
  type ExchangeTrendCandidate,
  type ExchangeTrendContract,
  type ExchangeTrendsResponse,
  type ExchangeTrendVenue,
  type TrendMetric,
} from '../types'

type SortKey =
  | TrendMetric
  | 'usdt_volume_24h'
  | 'unrealized_pl'
  | 'total'
  | 'last_price'
  | 'funding_rate'
  | 'open_interest'
type TrendTab = 'positions' | 'candidates' | 'leaderboard' | 'all'
type LeaderboardMode = 'gainers' | 'losers'

interface PositionRow {
  symbol: string
  position: ExchangePositionDTO
  contract: ExchangeTrendContract | null
}

interface CandidateRow {
  symbol: string
  candidate: ExchangeTrendCandidate
  contract: ExchangeTrendContract | null
}

const DETAIL_LIMIT = 120
const HEATMAP_TILE_LIMIT = 150
const TABLE_PAGE_SIZE = 100
const LEADERBOARD_LIMIT = 50
const AUTO_REFRESH_MS = 60_000
const PREFS_KEY = 'trends:prefs:v1'

const VENUE_KEY = 'trends:venue:v1'

function readVenue(): ExchangeTrendVenue {
  try {
    return localStorage.getItem(VENUE_KEY) === 'BINANCE' ? 'BINANCE' : 'BITGET'
  } catch {
    return 'BITGET'
  }
}

// 顶部交易所切换：持仓、候选池、趋势榜单、全部合约与 K 线均跟随所选交易所。
const venue = ref<ExchangeTrendVenue>(readVenue())
const venueLabel = computed(() => trendVenueLabels[venue.value])

const data = ref<ExchangeTrendsResponse | null>(null)
const error = ref('')
const loading = ref(false)
const refreshing = ref(false)
const activeTab = ref<TrendTab>('positions')
const query = ref('')
const metric = ref<TrendMetric>('change_24h_pct')
const sortKey = ref<SortKey>('change_24h_pct')
const sortDir = ref<'desc' | 'asc'>('desc')
const onlyHeld = ref(false)
const pinHeld = ref(true)
const autoRefresh = ref(true)
const leaderboardMode = ref<LeaderboardMode>('gainers')
const heatmapExpanded = ref(false)
const tableLimit = ref(TABLE_PAGE_SIZE)
const positions = ref<ExchangePositionDTO[]>([])
const positionsAccount = ref<ExchangeAccountSummaryDTO | null>(null)
const positionsAccountMode = ref<ExchangeAccountMode>('CLASSIC')
const positionsConfigured = ref(true)
const positionsError = ref('')
const candidates = ref<ExchangeTrendCandidate[]>([])
const candidatesError = ref('')
const candidateInput = ref('')
const candidateBusy = ref('')
const selectedSymbol = ref('')
const selectedHoldSide = ref<'long' | 'short' | null>(null)
const detailInterval = ref<'1h' | '1d'>('1h')
const detail = ref<ExchangeCandlesResponse | null>(null)
const detailError = ref('')
const detailLoading = ref(false)

let revision = 0
let controller: AbortController | undefined
let positionsRevision = 0
let positionsController: AbortController | undefined
let candidatesRevision = 0
let candidatesController: AbortController | undefined
let venueGeneration = 0
let detailRevision = 0
let detailController: AbortController | undefined
let autoTimer: ReturnType<typeof setInterval> | undefined

const metrics: TrendMetric[] = ['change_1h_pct', 'change_24h_pct', 'change_7d_pct']

const contracts = computed(() => data.value?.contracts ?? [])
const disclosure = computed(() => data.value?.disclosure || '')
const warnings = computed(() => data.value?.warnings ?? [])

const contractMap = computed(() => new Map(contracts.value.map(item => [item.symbol, item])))
const heldSymbols = computed(() => new Set(positions.value.map(item => item.symbol)))
const candidateSymbols = computed(() => new Set(candidates.value.map(item => item.symbol)))

const selectedContract = computed(() => contractMap.value.get(selectedSymbol.value) ?? null)
const selectedPosition = computed(
  () =>
    positions.value.find(
      item =>
        item.symbol === selectedSymbol.value &&
        (selectedHoldSide.value === null || item.hold_side === selectedHoldSide.value),
    ) ?? null,
)

const positionRows = computed<PositionRow[]>(() =>
  positions.value.map(position => ({
    symbol: position.symbol,
    position,
    contract: contractMap.value.get(position.symbol) ?? null,
  })),
)

const candidateRows = computed<CandidateRow[]>(() =>
  candidates.value.map(candidate => ({
    symbol: candidate.symbol,
    candidate,
    contract: contractMap.value.get(candidate.symbol) ?? null,
  })),
)

function loadPrefs() {
  try {
    const raw = localStorage.getItem(PREFS_KEY)
    if (!raw) return
    const prefs = JSON.parse(raw) as Partial<{
      tab: TrendTab
      metric: TrendMetric
      autoRefresh: boolean
      leaderboardMode: LeaderboardMode
    }>
    if (
      prefs.tab === 'positions' ||
      prefs.tab === 'candidates' ||
      prefs.tab === 'leaderboard' ||
      prefs.tab === 'all'
    ) {
      activeTab.value = prefs.tab
    }
    if (prefs.metric && metrics.includes(prefs.metric)) {
      metric.value = prefs.metric
      sortKey.value = prefs.metric
    }
    if (typeof prefs.autoRefresh === 'boolean') autoRefresh.value = prefs.autoRefresh
    if (prefs.leaderboardMode === 'gainers' || prefs.leaderboardMode === 'losers') {
      leaderboardMode.value = prefs.leaderboardMode
    }
  } catch {
    // 本地偏好损坏时回退默认值，不影响页面加载。
  }
}

function savePrefs() {
  try {
    localStorage.setItem(
      PREFS_KEY,
      JSON.stringify({
        tab: activeTab.value,
        metric: metric.value,
        autoRefresh: autoRefresh.value,
        leaderboardMode: leaderboardMode.value,
      }),
    )
  } catch {
    // 存储不可用时忽略。
  }
}

function numberOrNull(value?: string | number | null): number | null {
  if (value == null || value === '') return null
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : null
}

function metricValue(item: ExchangeTrendContract, key: TrendMetric = metric.value): number | null {
  return numberOrNull(item[key])
}

function sortValueFor(contract: ExchangeTrendContract | null, key: SortKey): number | null {
  if (!contract) return null
  if (key === 'usdt_volume_24h') return numberOrNull(contract.usdt_volume_24h)
  if (key === 'last_price') return numberOrNull(contract.last_price)
  if (key === 'funding_rate') return numberOrNull(contract.funding_rate)
  if (key === 'open_interest') return numberOrNull(contract.open_interest)
  if (key === 'unrealized_pl' || key === 'total') return null
  return numberOrNull(contract[key])
}

function positionSortValue(row: PositionRow, key: SortKey): number | null {
  if (key === 'unrealized_pl') return numberOrNull(row.position.unrealized_pl)
  if (key === 'total') return numberOrNull(row.position.total)
  if (key === 'last_price') {
    return numberOrNull(row.contract?.last_price ?? row.position.mark_price)
  }
  return sortValueFor(row.contract, key)
}

function isHeld(symbol: string): boolean {
  return heldSymbols.value.has(symbol)
}

function isCandidate(symbol: string): boolean {
  return candidateSymbols.value.has(symbol)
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

function compareNullable(
  left: number | null,
  right: number | null,
  leftKey: string,
  rightKey: string,
  direction: number,
): number {
  if (left == null && right == null) return leftKey.localeCompare(rightKey)
  if (left == null) return 1
  if (right == null) return -1
  const diff = (left - right) * direction
  return diff !== 0 ? diff : leftKey.localeCompare(rightKey)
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
const accountModeLabel = computed(() => accountModeLabels[positionsAccountMode.value])

const filteredPositionRows = computed(() => {
  const keyword = query.value.trim().toUpperCase()
  const direction = sortDir.value === 'desc' ? -1 : 1
  const list = positionRows.value.filter(
    row => !keyword || row.symbol.toUpperCase().includes(keyword),
  )
  return [...list].sort((left, right) =>
    compareNullable(
      positionSortValue(left, sortKey.value),
      positionSortValue(right, sortKey.value),
      left.symbol,
      right.symbol,
      direction,
    ),
  )
})

const filteredCandidateRows = computed(() => {
  const keyword = query.value.trim().toUpperCase()
  const direction = sortDir.value === 'desc' ? -1 : 1
  const list = candidateRows.value.filter(
    row => !keyword || row.symbol.toUpperCase().includes(keyword),
  )
  return [...list].sort((left, right) =>
    compareNullable(
      sortValueFor(left.contract, sortKey.value),
      sortValueFor(right.contract, sortKey.value),
      left.symbol,
      right.symbol,
      direction,
    ),
  )
})

const filteredContracts = computed(() => {
  const keyword = query.value.trim().toUpperCase()
  const list = contracts.value.filter(item => {
    if (keyword && !item.symbol.toUpperCase().includes(keyword)) return false
    if (onlyHeld.value && !isHeld(item.symbol)) return false
    return true
  })
  const direction = sortDir.value === 'desc' ? -1 : 1
  return [...list].sort((left, right) => {
    if (pinHeld.value) {
      const heldDiff = Number(isHeld(right.symbol)) - Number(isHeld(left.symbol))
      if (heldDiff !== 0) return heldDiff
    }
    return compareNullable(
      sortValueFor(left, sortKey.value),
      sortValueFor(right, sortKey.value),
      left.symbol,
      right.symbol,
      direction,
    )
  })
})

const visibleContracts = computed(() => filteredContracts.value.slice(0, tableLimit.value))
const hiddenContractCount = computed(() =>
  Math.max(0, filteredContracts.value.length - visibleContracts.value.length),
)

const leaderboardUniverse = computed(() => {
  const keyword = query.value.trim().toUpperCase()
  return keyword
    ? contracts.value.filter(item => item.symbol.toUpperCase().includes(keyword))
    : contracts.value
})

function rankLeaderboard(
  list: ExchangeTrendContract[],
  mode: LeaderboardMode,
): ExchangeTrendContract[] {
  return [...list].sort((left, right) => {
    const leftValue = metricValue(left)
    const rightValue = metricValue(right)
    if (leftValue == null && rightValue == null) return left.symbol.localeCompare(right.symbol)
    if (leftValue == null) return 1
    if (rightValue == null) return -1
    const diff = mode === 'gainers' ? rightValue - leftValue : leftValue - rightValue
    if (diff !== 0) return diff
    const volumeDiff =
      (numberOrNull(right.usdt_volume_24h) ?? 0) - (numberOrNull(left.usdt_volume_24h) ?? 0)
    return volumeDiff !== 0 ? volumeDiff : left.symbol.localeCompare(right.symbol)
  })
}

const leaderboardGainers = computed(() =>
  rankLeaderboard(
    leaderboardUniverse.value.filter(item => (metricValue(item) ?? 0) > 0),
    'gainers',
  ),
)
const leaderboardLosers = computed(() =>
  rankLeaderboard(
    leaderboardUniverse.value.filter(item => (metricValue(item) ?? 0) < 0),
    'losers',
  ),
)
const leaderboardAll = computed(() =>
  leaderboardMode.value === 'gainers' ? leaderboardGainers.value : leaderboardLosers.value,
)
const leaderboardRows = computed(() =>
  leaderboardAll.value.slice(0, LEADERBOARD_LIMIT).map((contract, index) => ({
    rank: index + 1,
    contract,
  })),
)
const leaderboardTop = computed(() => leaderboardRows.value[0]?.contract ?? null)
const gainersCount = computed(() => leaderboardGainers.value.length)
const losersCount = computed(() => leaderboardLosers.value.length)
const leaderboardFlatCount = computed(
  () => leaderboardUniverse.value.filter(item => metricValue(item) === 0).length,
)
const leaderboardMissingCount = computed(
  () => leaderboardUniverse.value.filter(item => metricValue(item) == null).length,
)
const leaderboardModeLabel = computed(() =>
  leaderboardMode.value === 'gainers' ? '涨幅榜' : '跌幅榜',
)
const leaderboardEmptyText = computed(() => {
  if (loading.value) return '正在读取合约趋势…'
  if (!contracts.value.length) return '暂无合约趋势数据。'
  if (query.value.trim()) return '没有符合筛选条件的合约。'
  return leaderboardMode.value === 'gainers'
    ? `当前周期没有上涨合约（平盘 ${leaderboardFlatCount.value} 个、缺失 ${leaderboardMissingCount.value} 个不参与排名）。`
    : `当前周期没有下跌合约（平盘 ${leaderboardFlatCount.value} 个、缺失 ${leaderboardMissingCount.value} 个不参与排名）。`
})

const activeContracts = computed<ExchangeTrendContract[]>(() => {
  if (activeTab.value === 'positions') {
    return positionRows.value
      .map(row => row.contract)
      .filter((item): item is ExchangeTrendContract => item != null)
  }
  if (activeTab.value === 'candidates') {
    return candidateRows.value
      .map(row => row.contract)
      .filter((item): item is ExchangeTrendContract => item != null)
  }
  return contracts.value
})

const activeCount = computed(() => {
  if (activeTab.value === 'positions') return positions.value.length
  if (activeTab.value === 'candidates') return candidates.value.length
  return contracts.value.length
})

const activeCountLabel = computed(() => {
  if (activeTab.value === 'positions') return '持仓合约'
  if (activeTab.value === 'candidates') return '候选合约'
  return '合约总数'
})

const activeCountHint = computed(() => {
  if (activeTab.value === 'positions') return `${venueLabel.value} 只读持仓`
  if (activeTab.value === 'candidates') return `${venueLabel.value} 手工候选池`
  return venue.value === 'BINANCE' ? '币安 USDⓈ-M 永续' : 'Bitget USDT-FUTURES'
})

const summary = computed(() => {
  let up = 0
  let down = 0
  let flat = 0
  let missing = 0
  for (const item of activeContracts.value) {
    const value = metricValue(item)
    if (value == null) missing += 1
    else if (value > 0) up += 1
    else if (value < 0) down += 1
    else flat += 1
  }
  return { up, down, flat, missing }
})

const heatmapTitle = computed(() => {
  if (activeTab.value === 'positions') return '我的持仓涨跌热力图'
  if (activeTab.value === 'candidates') return '我的候选涨跌热力图'
  return '涨跌热力图'
})

const heatmapItems = computed<ExchangeTrendContract[]>(() => {
  let list: ExchangeTrendContract[]
  if (activeTab.value === 'positions') {
    list = filteredPositionRows.value
      .map(row => row.contract)
      .filter((item): item is ExchangeTrendContract => item != null)
  } else if (activeTab.value === 'candidates') {
    list = filteredCandidateRows.value
      .map(row => row.contract)
      .filter((item): item is ExchangeTrendContract => item != null)
  } else {
    list = filteredContracts.value
  }
  const direction = sortDir.value === 'desc' ? -1 : 1
  return [...list].sort((left, right) =>
    compareNullable(
      metricValue(left),
      metricValue(right),
      left.symbol,
      right.symbol,
      direction,
    ),
  )
})

const heatmapVisible = computed(() =>
  heatmapExpanded.value ? heatmapItems.value : heatmapItems.value.slice(0, HEATMAP_TILE_LIMIT),
)
const heatmapTruncated = computed(() => heatmapItems.value.length > HEATMAP_TILE_LIMIT)

const heatmapEmptyText = computed(() => {
  if (loading.value) return '正在读取合约趋势…'
  if (activeTab.value === 'positions') {
    if (positionsError.value) return '持仓读取失败，暂无可展示的持仓合约。'
    if (!positionsConfigured.value) return `尚未配置 ${venueLabel.value} 只读 API 凭据，暂无持仓合约。`
    return positions.value.length ? '没有符合筛选条件的持仓合约。' : '当前账户没有 USDT 永续持仓。'
  }
  if (activeTab.value === 'candidates') {
    return candidates.value.length ? '没有符合筛选条件的候选合约。' : '还没有候选合约，请在下方搜索并加入。'
  }
  return '暂无可展示的合约趋势数据。'
})

const positionsEmptyText = computed(() => {
  if (positionsError.value) return '持仓读取失败，暂无可展示的持仓合约。'
  if (!positionsConfigured.value) return `尚未配置 ${venueLabel.value} 只读 API 凭据，请前往系统设置页填写。`
  if (!positions.value.length) return '当前账户没有 USDT 永续持仓。'
  return '没有符合筛选条件的持仓合约。'
})

const candidatesEmptyText = computed(() =>
  candidates.value.length
    ? '没有符合筛选条件的候选合约。'
    : '还没有候选合约：在上方搜索全量合约并点「＋」加入。',
)

const candidateSuggestions = computed(() => {
  const keyword = candidateInput.value.trim().toUpperCase()
  if (!keyword) return []
  const existing = candidateSymbols.value
  return contracts.value
    .filter(item => !existing.has(item.symbol) && item.symbol.toUpperCase().includes(keyword))
    .slice(0, 8)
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

function switchTab(tab: TrendTab) {
  activeTab.value = tab
  savePrefs()
}

function setLeaderboardMode(mode: LeaderboardMode) {
  leaderboardMode.value = mode
  savePrefs()
}

function leaderboardSortMark(key: TrendMetric): string {
  if (metric.value !== key) return '⇅'
  return leaderboardMode.value === 'gainers' ? '↓' : '↑'
}

function leaderboardAriaSort(key: TrendMetric): 'descending' | 'ascending' | 'none' {
  if (metric.value !== key) return 'none'
  return leaderboardMode.value === 'gainers' ? 'descending' : 'ascending'
}

function sortLeaderboardBy(next: TrendMetric) {
  if (metric.value === next) {
    leaderboardMode.value = leaderboardMode.value === 'gainers' ? 'losers' : 'gainers'
    savePrefs()
    return
  }
  changeMetric(next)
}

function changeMetric(next: TrendMetric) {
  metric.value = next
  sortKey.value = next
  sortDir.value = 'desc'
  savePrefs()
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

async function load(forceRefresh = false, silent = false) {
  const current = ++revision
  controller?.abort()
  controller = new AbortController()
  if (!silent) error.value = ''
  loading.value = !forceRefresh && !silent
  refreshing.value = forceRefresh
  try {
    const response = forceRefresh
      ? await api.refreshExchangeTrends(venue.value, { signal: controller.signal })
      : await api.getExchangeTrends(venue.value, { signal: controller.signal })
    if (current !== revision) return
    if (!response || !Array.isArray(response.contracts)) {
      throw new Error('合约趋势响应格式异常，请重试。')
    }
    if (response.venue !== venue.value) return
    data.value = response
    error.value = ''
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
  const targetVenue = venue.value
  const current = ++positionsRevision
  positionsController?.abort()
  const request = new AbortController()
  positionsController = request
  try {
    const response = await getPositions(targetVenue, { signal: request.signal })
    if (request.signal.aborted || current !== positionsRevision || targetVenue !== venue.value) {
      return
    }
    const list = Array.isArray(response?.positions) ? response.positions : []
    positions.value = list
    positionsAccount.value = response?.account ?? null
    positionsAccountMode.value = response?.account_mode ?? 'CLASSIC'
    positionsConfigured.value = response?.configured !== false
    positionsError.value = response?.error ? response.error.message : ''
  } catch (cause) {
    if (request.signal.aborted || current !== positionsRevision || targetVenue !== venue.value) {
      return
    }
    positions.value = []
    positionsAccount.value = null
    positionsError.value = errorMessage(cause)
  }
}

async function loadCandidates() {
  const targetVenue = venue.value
  const current = ++candidatesRevision
  candidatesController?.abort()
  const request = new AbortController()
  candidatesController = request
  try {
    const response = await api.getExchangeTrendCandidates(targetVenue, { signal: request.signal })
    if (request.signal.aborted || current !== candidatesRevision || targetVenue !== venue.value) {
      return
    }
    candidates.value = Array.isArray(response?.candidates) ? response.candidates : []
    candidatesError.value = ''
  } catch (cause) {
    if (request.signal.aborted || current !== candidatesRevision || targetVenue !== venue.value) {
      return
    }
    candidatesError.value = errorMessage(cause)
  }
}

async function addCandidate(symbol: string) {
  const target = symbol.trim().toUpperCase()
  if (!target || candidateBusy.value) return
  const targetVenue = venue.value
  const gen = venueGeneration
  candidateBusy.value = target
  candidatesError.value = ''
  try {
    const created = await api.addExchangeTrendCandidate(targetVenue, target)
    if (gen !== venueGeneration || targetVenue !== venue.value) return
    if (created && created.symbol && !isCandidate(created.symbol)) {
      candidates.value = [...candidates.value, created]
    }
    candidateInput.value = ''
  } catch (cause) {
    if (gen !== venueGeneration || targetVenue !== venue.value) return
    candidatesError.value = errorMessage(cause)
  } finally {
    if (gen === venueGeneration && candidateBusy.value === target) candidateBusy.value = ''
  }
}

function addFirstSuggestion() {
  const first = candidateSuggestions.value[0]
  if (first) void addCandidate(first.symbol)
}

async function removeCandidate(symbol: string) {
  if (!symbol || candidateBusy.value) return
  const targetVenue = venue.value
  const gen = venueGeneration
  candidateBusy.value = symbol
  candidatesError.value = ''
  try {
    await api.removeExchangeTrendCandidate(targetVenue, symbol)
    if (gen !== venueGeneration || targetVenue !== venue.value) return
    candidates.value = candidates.value.filter(item => item.symbol !== symbol)
  } catch (cause) {
    if (gen !== venueGeneration || targetVenue !== venue.value) return
    candidatesError.value = errorMessage(cause)
  } finally {
    if (gen === venueGeneration && candidateBusy.value === symbol) candidateBusy.value = ''
  }
}

function toggleCandidate(symbol: string) {
  if (candidateBusy.value) return
  if (isCandidate(symbol)) void removeCandidate(symbol)
  else void addCandidate(symbol)
}

function startAutoRefresh() {
  stopAutoRefresh()
  if (!autoRefresh.value) return
  autoTimer = setInterval(() => {
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
    if (loading.value || refreshing.value) return
    void load(false, true)
    void loadPositions()
  }, AUTO_REFRESH_MS)
}

function stopAutoRefresh() {
  if (autoTimer !== undefined) {
    clearInterval(autoTimer)
    autoTimer = undefined
  }
}

function toggleAutoRefresh() {
  savePrefs()
  startAutoRefresh()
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
      `CX:${venue.value}:PERP:${symbol}`,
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

function selectSymbol(symbol: string, holdSide: 'long' | 'short' | null = null) {
  selectedSymbol.value = symbol
  selectedHoldSide.value = holdSide
  void loadDetail()
}

function selectVenue(next: ExchangeTrendVenue) {
  if (venue.value === next) return
  venue.value = next
  try {
    localStorage.setItem(VENUE_KEY, next)
  } catch {
    // 本地存储不可用时仅保留本次会话的选择
  }
  // 两所快照、候选池与持仓互相独立：先清空再重新加载，避免短暂展示另一所的数据。
  ++venueGeneration
  ++revision
  controller?.abort()
  ++positionsRevision
  positionsController?.abort()
  ++candidatesRevision
  candidatesController?.abort()
  candidateBusy.value = ''
  closeDetail()
  data.value = null
  error.value = ''
  positions.value = []
  positionsAccount.value = null
  positionsError.value = ''
  candidates.value = []
  candidatesError.value = ''
  query.value = ''
  void load()
  void loadPositions()
  void loadCandidates()
}

function closeDetail() {
  ++detailRevision
  detailController?.abort()
  selectedSymbol.value = ''
  selectedHoldSide.value = null
  detail.value = null
  detailError.value = ''
  detailLoading.value = false
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && selectedSymbol.value) closeDetail()
}

function changeDetailInterval(next: '1h' | '1d') {
  if (detailInterval.value === next) return
  detailInterval.value = next
  if (selectedSymbol.value) void loadDetail()
}

// 筛选、排序或页签变化时回到首批渲染，避免保留旧列表的展开状态。
watch([query, onlyHeld, pinHeld, sortKey, sortDir, activeTab, metric], () => {
  tableLimit.value = TABLE_PAGE_SIZE
  heatmapExpanded.value = false
})

loadPrefs()

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  startAutoRefresh()
  void load()
  void loadPositions()
  void loadCandidates()
})
onBeforeUnmount(() => {
  stopAutoRefresh()
  window.removeEventListener('keydown', onKeydown)
  ++venueGeneration
  ++revision
  controller?.abort()
  ++positionsRevision
  positionsController?.abort()
  ++candidatesRevision
  candidatesController?.abort()
  ++detailRevision
  detailController?.abort()
})
</script>

<template>
  <div class="business-page trends-page" data-testid="trends-page">
    <section class="page-heading">
      <div>
        <h1>合约趋势</h1>
      </div>
      <div class="toolbar trends-head-actions">
        <RouterLink to="/notification-channels#trend-digests" class="tr-btn ghost" data-testid="trends-digest-link">定时推送</RouterLink>
        <div class="venue-switch" role="tablist" aria-label="交易所" data-testid="trends-venue-switch">
          <button
            v-for="item in (['BITGET', 'BINANCE'] as ExchangeTrendVenue[])"
            :key="item"
            type="button"
            role="tab"
            class="venue-tab"
            :class="{ active: venue === item }"
            :aria-selected="venue === item"
            :data-testid="`trends-venue-${item.toLowerCase()}`"
            @click="selectVenue(item)"
          >
            {{ trendVenueLabels[item] }}
          </button>
        </div>
        <NButton size="small" :loading="loading" :disabled="loading || refreshing" @click="load()">读取快照</NButton>
        <NButton type="primary" size="small" :loading="refreshing" :disabled="loading || refreshing" data-testid="trends-refresh" @click="load(true)">强制刷新</NButton>
      </div>
    </section>

    <NAlert v-if="disclosure" type="warning" class="trends-disclosure" data-testid="trends-disclosure">{{ disclosure }}</NAlert>
    <NAlert v-if="error" type="error" data-testid="trends-error">{{ error }}</NAlert>
    <NAlert v-if="data?.error" type="error" data-testid="trends-provider-error">
      {{ data.error.code }}：{{ data.error.message }}
    </NAlert>
    <NAlert v-else-if="data?.quality_status === 'STALE'" type="warning" data-testid="trends-stale">
      合约趋势快照已陈旧（接收龄超过阈值），当前展示的是上一次成功快照，等待后台刷新。
    </NAlert>

    <nav class="trends-tabs" role="tablist" aria-label="合约趋势视角" data-testid="trends-tabs">
      <button
        type="button"
        role="tab"
        class="trends-tab"
        :class="{ active: activeTab === 'positions' }"
        :aria-selected="activeTab === 'positions'"
        data-testid="trends-tab-positions"
        @click="switchTab('positions')"
      >
        我的持仓 <span class="tab-count" data-testid="tab-count-positions">{{ positions.length }}</span>
      </button>
      <button
        type="button"
        role="tab"
        class="trends-tab"
        :class="{ active: activeTab === 'candidates' }"
        :aria-selected="activeTab === 'candidates'"
        data-testid="trends-tab-candidates"
        @click="switchTab('candidates')"
      >
        我的候选 <span class="tab-count" data-testid="tab-count-candidates">{{ candidates.length }}</span>
      </button>
      <button
        type="button"
        role="tab"
        class="trends-tab"
        :class="{ active: activeTab === 'leaderboard' }"
        :aria-selected="activeTab === 'leaderboard'"
        data-testid="trends-tab-leaderboard"
        @click="switchTab('leaderboard')"
      >
        趋势排行榜 <span class="tab-count" data-testid="tab-count-leaderboard">{{ leaderboardAll.length }}</span>
      </button>
      <button
        type="button"
        role="tab"
        class="trends-tab"
        :class="{ active: activeTab === 'all' }"
        :aria-selected="activeTab === 'all'"
        data-testid="trends-tab-all"
        @click="switchTab('all')"
      >
        全部合约 <span class="tab-count" data-testid="tab-count-all">{{ contracts.length }}</span>
      </button>
    </nav>

    <section class="panel business-panel trends-controls" data-testid="trends-controls">
      <div class="trends-metric-pills" role="group" aria-label="涨跌周期口径">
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
      <template v-if="activeTab === 'all'">
        <label class="trends-check">
          <input v-model="onlyHeld" type="checkbox" data-testid="trends-only-held">
          仅看持仓
        </label>
        <label class="trends-check">
          <input v-model="pinHeld" type="checkbox" data-testid="trends-pin-held">
          持仓置顶
        </label>
      </template>
      <label class="trends-check" title="页面可见时每 60 秒静默刷新趋势快照与持仓">
        <input v-model="autoRefresh" type="checkbox" data-testid="trends-auto-refresh" @change="toggleAutoRefresh">
        自动刷新
      </label>
      <span class="trends-meta" data-testid="trends-meta">
        {{ contracts.length }} 个合约 · {{ qualityText }} · 1h 锚点 {{ data?.anchors_1h_ready ?? 0 }} / 7d 锚点 {{ data?.anchors_7d_ready ?? 0 }}
        <template v-if="cacheAge"> · {{ cacheAge }}</template>
        <template v-if="autoRefresh"> · 自动刷新 60 秒</template>
        · 检查 {{ checkedAt }}
      </span>
    </section>

    <section class="trends-summary" data-testid="trends-summary">
      <article class="summary-card">
        <span>{{ activeCountLabel }}</span>
        <strong data-testid="summary-count">{{ activeCount }}</strong>
        <small>{{ activeCountHint }}</small>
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
        <strong data-testid="summary-flat-missing">{{ summary.flat }} / {{ summary.missing }}</strong>
        <small>缺失不补 0</small>
      </article>
    </section>

    <section
      v-if="activeTab === 'positions' && positionsAccount"
      class="panel business-panel trends-account-strip"
      data-testid="trends-account-strip"
    >
      <span>账户模式 <strong>{{ accountModeLabel }}</strong></span>
      <span>账户权益 <strong>{{ positionsAccount.account_equity }}</strong> {{ positionsAccount.margin_coin }}</span>
      <span>可用 <strong>{{ positionsAccount.available ?? '—' }}</strong></span>
      <span>未实现盈亏 <strong :class="pctClass(positionsAccount.unrealized_pl)">{{ positionsAccount.unrealized_pl ?? '—' }}</strong></span>
      <span>保证金率 <strong>{{ positionsAccount.margin_ratio ?? positionsAccount.crossed_risk_rate ?? '—' }}</strong></span>
      <small>平台原文，未换算口径</small>
    </section>

    <section v-if="activeTab !== 'leaderboard'" class="panel business-panel trends-panel" data-testid="trends-heatmap-panel">
      <div class="trends-panel-heading">
        <h2>{{ heatmapTitle }} <small>{{ trendMetricLabels[metric] }}口径 · 颜色越深幅度越大 · 点击方块查看 K 线</small></h2>
        <span class="trends-legend"><i class="legend-up" />涨（红） <i class="legend-down" />跌（绿）</span>
      </div>
      <div v-if="heatmapItems.length" class="heatmap-grid" data-testid="trends-heatmap">
        <button
          v-for="item in heatmapVisible"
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
          <span v-if="activeTab !== 'positions' && isHeld(item.symbol)" class="tile-held">持仓</span>
        </button>
      </div>
      <p v-else class="small-empty" data-testid="trends-empty">{{ heatmapEmptyText }}</p>
      <div v-if="heatmapTruncated" class="trends-more" data-testid="trends-heatmap-more">
        <span v-if="!heatmapExpanded">已展示幅度最大的 {{ HEATMAP_TILE_LIMIT }} / {{ heatmapItems.length }} 个合约</span>
        <span v-else>已展开全部 {{ heatmapItems.length }} 个合约</span>
        <button
          type="button"
          class="trends-more-btn"
          data-testid="trends-heatmap-toggle"
          @click="heatmapExpanded = !heatmapExpanded"
        >
          {{ heatmapExpanded ? '收起' : `展开全部 ${heatmapItems.length} 个` }}
        </button>
      </div>
    </section>

    <!-- 趋势排行榜 -->
    <template v-if="activeTab === 'leaderboard'">
      <section class="panel business-panel trends-panel" data-testid="trends-leaderboard-panel">
        <div class="trends-panel-heading">
          <h2>趋势排行榜 <small>{{ trendMetricLabels[metric] }}口径 · {{ leaderboardModeLabel }} · 最多展示前 {{ LEADERBOARD_LIMIT }} 名</small></h2>
          <div class="leaderboard-modes" role="group" aria-label="排行榜方向">
            <button
              type="button"
              class="trends-pill"
              :class="{ active: leaderboardMode === 'gainers' }"
              :aria-pressed="leaderboardMode === 'gainers'"
              data-testid="leaderboard-mode-gainers"
              @click="setLeaderboardMode('gainers')"
            >
              涨幅榜 {{ gainersCount }}
            </button>
            <button
              type="button"
              class="trends-pill"
              :class="{ active: leaderboardMode === 'losers' }"
              :aria-pressed="leaderboardMode === 'losers'"
              data-testid="leaderboard-mode-losers"
              @click="setLeaderboardMode('losers')"
            >
              跌幅榜 {{ losersCount }}
            </button>
          </div>
        </div>
        <div class="leaderboard-stats" data-testid="leaderboard-stats">
          <span>参与{{ leaderboardModeLabel }} <strong>{{ leaderboardAll.length }}</strong> 个</span>
          <span v-if="leaderboardTop">
            榜首
            <strong>{{ leaderboardTop.symbol }}</strong>
            <strong :class="pctClass(metricValue(leaderboardTop))">{{ formatPct(metricValue(leaderboardTop)) }}</strong>
          </span>
          <span>平盘 {{ leaderboardFlatCount }} · 缺失 {{ leaderboardMissingCount }}（不参与排名）</span>
          <button type="button" class="trends-more-btn" data-testid="leaderboard-open-all" @click="switchTab('all')">在全部合约中查看</button>
        </div>
        <div class="table-scroll">
          <table class="data-table trends-table leaderboard-table">
            <thead>
              <tr>
                <th>排名</th>
                <th>合约</th>
                <th>最新价</th>
                <th :class="{ 'metric-col': metric === 'change_1h_pct' }" :aria-sort="leaderboardAriaSort('change_1h_pct')">
                  <button
                    type="button"
                    class="sort-btn leaderboard-sort"
                    :class="{ active: metric === 'change_1h_pct' }"
                    data-testid="leaderboard-sort-1h"
                    title="按 1 小时涨跌排名；再次点击切换涨幅榜 / 跌幅榜"
                    @click="sortLeaderboardBy('change_1h_pct')"
                  >
                    1 小时<span class="sort-mark">{{ leaderboardSortMark('change_1h_pct') }}</span>
                  </button>
                </th>
                <th :class="{ 'metric-col': metric === 'change_24h_pct' }" :aria-sort="leaderboardAriaSort('change_24h_pct')">
                  <button
                    type="button"
                    class="sort-btn leaderboard-sort"
                    :class="{ active: metric === 'change_24h_pct' }"
                    data-testid="leaderboard-sort-24h"
                    title="按 24 小时涨跌排名；再次点击切换涨幅榜 / 跌幅榜"
                    @click="sortLeaderboardBy('change_24h_pct')"
                  >
                    24 小时<span class="sort-mark">{{ leaderboardSortMark('change_24h_pct') }}</span>
                  </button>
                </th>
                <th :class="{ 'metric-col': metric === 'change_7d_pct' }" :aria-sort="leaderboardAriaSort('change_7d_pct')">
                  <button
                    type="button"
                    class="sort-btn leaderboard-sort"
                    :class="{ active: metric === 'change_7d_pct' }"
                    data-testid="leaderboard-sort-7d"
                    title="按 7 天涨跌排名；再次点击切换涨幅榜 / 跌幅榜"
                    @click="sortLeaderboardBy('change_7d_pct')"
                  >
                    7 天<span class="sort-mark">{{ leaderboardSortMark('change_7d_pct') }}</span>
                  </button>
                </th>
                <th>24h 高 / 低</th>
                <th>24h 成交额</th>
                <th>资金费率</th>
                <th>持仓量 OI</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="row in leaderboardRows"
                :key="row.contract.symbol"
                :class="{
                  'held-row': isHeld(row.contract.symbol),
                  'active-row': selectedSymbol === row.contract.symbol,
                  'top-row': row.rank <= 3,
                }"
                data-testid="leaderboard-row"
              >
                <td>
                  <span class="rank-badge" :class="`rank-${row.rank <= 3 ? row.rank : 'plain'}`" data-testid="leaderboard-rank">{{ row.rank }}</span>
                </td>
                <td>
                  <strong>{{ row.contract.symbol }}</strong>
                  <span v-if="isHeld(row.contract.symbol)" class="held-badge" data-testid="trend-held-badge">持仓</span>
                  <span v-if="isCandidate(row.contract.symbol)" class="candidate-badge" data-testid="trend-candidate-badge">候选</span>
                </td>
                <td class="price-cell">{{ row.contract.last_price }}</td>
                <td :class="pctClass(row.contract.change_1h_pct)" data-testid="trend-change-1h">{{ formatPct(row.contract.change_1h_pct) }}</td>
                <td :class="pctClass(row.contract.change_24h_pct)" data-testid="trend-change-24h">{{ formatPct(row.contract.change_24h_pct) }}</td>
                <td :class="pctClass(row.contract.change_7d_pct)" data-testid="trend-change-7d">{{ formatPct(row.contract.change_7d_pct) }}</td>
                <td>{{ row.contract.high_24h ?? '—' }} / {{ row.contract.low_24h ?? '—' }}</td>
                <td :title="row.contract.usdt_volume_24h ? `原始值 ${row.contract.usdt_volume_24h}` : ''">{{ formatVolume(row.contract.usdt_volume_24h) }}</td>
                <td :title="row.contract.funding_rate ? `原始值 ${row.contract.funding_rate}` : ''">{{ formatFunding(row.contract.funding_rate) }}</td>
                <td :title="row.contract.open_interest ? `原始值 ${row.contract.open_interest}` : ''">{{ formatVolume(row.contract.open_interest) }}</td>
                <td class="row-actions">
                  <button
                    type="button"
                    class="kline-link"
                    :class="{ active: selectedSymbol === row.contract.symbol }"
                    :data-testid="`trend-kline-${row.contract.symbol}`"
                    @click="selectSymbol(row.contract.symbol)"
                  >
                    {{ selectedSymbol === row.contract.symbol ? '查看中' : 'K 线' }}
                  </button>
                  <button
                    type="button"
                    class="candidate-toggle"
                    :class="{ active: isCandidate(row.contract.symbol) }"
                    :disabled="candidateBusy === row.contract.symbol"
                    :data-testid="`candidate-toggle-${row.contract.symbol}`"
                    @click="toggleCandidate(row.contract.symbol)"
                  >
                    {{ isCandidate(row.contract.symbol) ? '已候选' : '＋候选' }}
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-if="!leaderboardRows.length && !loading" class="small-empty" data-testid="leaderboard-empty">{{ leaderboardEmptyText }}</p>
        <p v-else class="leaderboard-footnote" data-testid="leaderboard-footnote">
          <template v-if="leaderboardAll.length > leaderboardRows.length">仅展示前 {{ LEADERBOARD_LIMIT }} 名，共 {{ leaderboardAll.length }} 个合约参与{{ leaderboardModeLabel }}排名。</template>
          <template v-else>缺失{{ trendMetricLabels[metric] }}涨跌数据或平盘的合约不参与排名；涨跌幅相同时按 24h 成交额降序。</template>
        </p>
      </section>
    </template>

    <!-- 我的持仓 -->
    <template v-else-if="activeTab === 'positions'">
      <NAlert v-if="positionsError" type="error" class="trends-tab-alert" data-testid="trends-positions-error">{{ positionsError }}</NAlert>
      <section class="panel business-panel trends-panel" data-testid="trends-positions-panel">
        <div class="trends-panel-heading">
          <h2>我的持仓 <small>{{ filteredPositionRows.length }} 个持仓合约 · 趋势与持仓明细合并 · 点击表头排序</small></h2>
          <span class="trends-held-count" data-testid="trends-held-count">持仓 {{ positions.length }} 个</span>
        </div>
        <div class="table-scroll">
          <table class="data-table trends-table positions-table">
            <thead>
              <tr>
                <th>合约</th>
                <th>方向</th>
                <th><button type="button" class="sort-btn" data-testid="sort-last-price" @click="toggleSort('last_price')">最新价{{ sortIndicator('last_price') }}</button></th>
                <th><button type="button" class="sort-btn" data-testid="sort-1h" @click="toggleSort('change_1h_pct')">1 小时{{ sortIndicator('change_1h_pct') }}</button></th>
                <th><button type="button" class="sort-btn" data-testid="sort-24h" @click="toggleSort('change_24h_pct')">24 小时{{ sortIndicator('change_24h_pct') }}</button></th>
                <th><button type="button" class="sort-btn" data-testid="sort-7d" @click="toggleSort('change_7d_pct')">7 天{{ sortIndicator('change_7d_pct') }}</button></th>
                <th><button type="button" class="sort-btn" data-testid="sort-total" @click="toggleSort('total')">持仓量{{ sortIndicator('total') }}</button></th>
                <th>开仓均价</th>
                <th>标记价</th>
                <th>强平价</th>
                <th><button type="button" class="sort-btn" data-testid="sort-unrealized" @click="toggleSort('unrealized_pl')">未实现盈亏{{ sortIndicator('unrealized_pl') }}</button></th>
                <th><button type="button" class="sort-btn" data-testid="sort-funding" @click="toggleSort('funding_rate')">资金费率{{ sortIndicator('funding_rate') }}</button></th>
                <th>走势</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="row in filteredPositionRows"
                :key="`${row.symbol}-${row.position.hold_side}`"
                :class="{
                  'active-row':
                    selectedSymbol === row.symbol &&
                    (selectedHoldSide === null || selectedHoldSide === row.position.hold_side),
                }"
                data-testid="trend-position-row"
              >
                <td>
                  <strong>{{ row.symbol }}</strong>
                  <span v-if="isCandidate(row.symbol)" class="candidate-badge" data-testid="trend-position-candidate-badge">候选</span>
                  <small v-if="!row.contract" class="row-note">不在当前快照</small>
                </td>
                <td>
                  <span class="side-badge" :class="row.position.hold_side === 'long' ? 'side-long' : 'side-short'">
                    {{ row.position.hold_side === 'long' ? '多' : '空' }}
                  </span>
                  <small>{{ row.position.leverage ? `${row.position.leverage}x` : '—' }}</small>
                </td>
                <td class="price-cell">{{ row.contract?.last_price ?? row.position.mark_price }}</td>
                <td :class="pctClass(row.contract?.change_1h_pct)" data-testid="trend-change-1h">{{ formatPct(row.contract?.change_1h_pct) }}</td>
                <td :class="pctClass(row.contract?.change_24h_pct)" data-testid="trend-change-24h">{{ formatPct(row.contract?.change_24h_pct) }}</td>
                <td :class="pctClass(row.contract?.change_7d_pct)" data-testid="trend-change-7d">{{ formatPct(row.contract?.change_7d_pct) }}</td>
                <td>{{ row.position.total }}</td>
                <td>{{ row.position.open_price_avg }}</td>
                <td>{{ row.position.mark_price }}</td>
                <td>{{ row.position.liquidation_price ?? '—' }}</td>
                <td :class="pctClass(row.position.unrealized_pl)" data-testid="trend-position-pl">{{ row.position.unrealized_pl }}</td>
                <td :title="row.contract?.funding_rate ? `原始值 ${row.contract.funding_rate}` : ''">{{ formatFunding(row.contract?.funding_rate) }}</td>
                <td>
                  <button
                    type="button"
                    class="kline-link"
                    :class="{
                      active:
                        selectedSymbol === row.symbol &&
                        (selectedHoldSide === null || selectedHoldSide === row.position.hold_side),
                    }"
                    :data-testid="`trend-kline-${row.symbol}`"
                    @click="selectSymbol(row.symbol, row.position.hold_side)"
                  >
                    {{ selectedSymbol === row.symbol && (selectedHoldSide === null || selectedHoldSide === row.position.hold_side) ? '查看中' : 'K 线' }}
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-if="!filteredPositionRows.length && !loading" class="small-empty" data-testid="trends-positions-empty">
          {{ positionsEmptyText }}
        </p>
      </section>
    </template>

    <!-- 我的候选 -->
    <template v-else-if="activeTab === 'candidates'">
      <NAlert v-if="candidatesError" type="error" class="trends-tab-alert" data-testid="trends-candidates-error">{{ candidatesError }}</NAlert>
      <section class="panel business-panel trends-panel" data-testid="trends-candidates-panel">
        <div class="trends-panel-heading">
          <h2>我的候选 <small>{{ filteredCandidateRows.length }} 个候选合约 · 手工维护 · 点击表头排序</small></h2>
          <span class="trends-held-count" data-testid="trends-candidate-count">候选 {{ candidates.length }} 个</span>
        </div>
        <div class="candidate-add" data-testid="candidate-add">
          <input
            v-model.trim="candidateInput"
            class="trends-search candidate-search"
            type="search"
            placeholder="搜索全量合约并加入候选，如 BTC / 龙虾（回车加入首个匹配）"
            aria-label="搜索并添加候选合约"
            data-testid="candidate-search"
            @keydown.enter.prevent="addFirstSuggestion"
          >
          <div v-if="candidateSuggestions.length" class="candidate-suggestions" data-testid="candidate-suggestions">
            <button
              v-for="item in candidateSuggestions"
              :key="item.symbol"
              type="button"
              class="candidate-suggestion"
              :disabled="!!candidateBusy"
              :data-testid="`candidate-suggestion-${item.symbol}`"
              @click="addCandidate(item.symbol)"
            >
              ＋ {{ item.symbol }}
              <small :class="pctClass(item.change_24h_pct)">{{ formatPct(item.change_24h_pct) }}</small>
            </button>
          </div>
          <p v-else-if="candidateInput" class="candidate-hint" data-testid="candidate-no-match">
            未找到可加入的合约（可能已在候选或不在当前快照）。
          </p>
        </div>
        <div class="table-scroll">
          <table class="data-table trends-table">
            <thead>
              <tr>
                <th>标的</th>
                <th><button type="button" class="sort-btn" data-testid="sort-last-price" @click="toggleSort('last_price')">最新价{{ sortIndicator('last_price') }}</button></th>
                <th><button type="button" class="sort-btn" data-testid="sort-1h" @click="toggleSort('change_1h_pct')">1 小时{{ sortIndicator('change_1h_pct') }}</button></th>
                <th><button type="button" class="sort-btn" data-testid="sort-24h" @click="toggleSort('change_24h_pct')">24 小时{{ sortIndicator('change_24h_pct') }}</button></th>
                <th><button type="button" class="sort-btn" data-testid="sort-7d" @click="toggleSort('change_7d_pct')">7 天{{ sortIndicator('change_7d_pct') }}</button></th>
                <th>24h 高 / 低</th>
                <th><button type="button" class="sort-btn" data-testid="sort-volume" @click="toggleSort('usdt_volume_24h')">24h 成交额{{ sortIndicator('usdt_volume_24h') }}</button></th>
                <th><button type="button" class="sort-btn" data-testid="sort-funding" @click="toggleSort('funding_rate')">资金费率{{ sortIndicator('funding_rate') }}</button></th>
                <th><button type="button" class="sort-btn" data-testid="sort-oi" @click="toggleSort('open_interest')">持仓量 OI{{ sortIndicator('open_interest') }}</button></th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="row in filteredCandidateRows"
                :key="row.symbol"
                :class="{ 'held-row': isHeld(row.symbol), 'active-row': selectedSymbol === row.symbol }"
                data-testid="trend-candidate-row"
              >
                <td>
                  <strong>{{ row.symbol }}</strong>
                  <span v-if="isHeld(row.symbol)" class="held-badge" data-testid="trend-held-badge">持仓</span>
                  <small v-if="!row.contract" class="row-note">不在当前快照</small>
                </td>
                <td class="price-cell">{{ row.contract?.last_price ?? '—' }}</td>
                <td :class="pctClass(row.contract?.change_1h_pct)" data-testid="trend-change-1h">{{ formatPct(row.contract?.change_1h_pct) }}</td>
                <td :class="pctClass(row.contract?.change_24h_pct)" data-testid="trend-change-24h">{{ formatPct(row.contract?.change_24h_pct) }}</td>
                <td :class="pctClass(row.contract?.change_7d_pct)" data-testid="trend-change-7d">{{ formatPct(row.contract?.change_7d_pct) }}</td>
                <td>{{ row.contract ? `${row.contract.high_24h ?? '—'} / ${row.contract.low_24h ?? '—'}` : '—' }}</td>
                <td :title="row.contract?.usdt_volume_24h ? `原始值 ${row.contract.usdt_volume_24h}` : ''">{{ formatVolume(row.contract?.usdt_volume_24h) }}</td>
                <td :title="row.contract?.funding_rate ? `原始值 ${row.contract.funding_rate}` : ''">{{ formatFunding(row.contract?.funding_rate) }}</td>
                <td :title="row.contract?.open_interest ? `原始值 ${row.contract.open_interest}` : ''">{{ formatVolume(row.contract?.open_interest) }}</td>
                <td class="row-actions">
                  <button
                    type="button"
                    class="kline-link"
                    :class="{ active: selectedSymbol === row.symbol }"
                    :data-testid="`trend-kline-${row.symbol}`"
                    @click="selectSymbol(row.symbol)"
                  >
                    {{ selectedSymbol === row.symbol ? '查看中' : 'K 线' }}
                  </button>
                  <button
                    type="button"
                    class="candidate-remove"
                    :disabled="candidateBusy === row.symbol"
                    :data-testid="`candidate-remove-${row.symbol}`"
                    @click="removeCandidate(row.symbol)"
                  >
                    移除
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-if="!filteredCandidateRows.length && !loading" class="small-empty" data-testid="trends-candidates-empty">
          {{ candidatesEmptyText }}
        </p>
      </section>
    </template>

    <!-- 全部合约 -->
    <section v-else class="panel business-panel trends-panel" data-testid="trends-table-panel">
      <div class="trends-panel-heading">
        <h2>全部合约 <small>{{ filteredContracts.length }} 个合约 · 点击表头排序 · 可加入候选</small></h2>
        <span v-if="heldSymbols.size" class="trends-held-count" data-testid="trends-all-held-count">我的持仓 {{ heldSymbols.size }} 个（已高亮）</span>
      </div>
      <div class="table-scroll">
        <table class="data-table trends-table">
          <thead>
            <tr>
              <th>标的</th>
              <th><button type="button" class="sort-btn" data-testid="sort-last-price" @click="toggleSort('last_price')">最新价{{ sortIndicator('last_price') }}</button></th>
              <th><button type="button" class="sort-btn" data-testid="sort-1h" @click="toggleSort('change_1h_pct')">1 小时{{ sortIndicator('change_1h_pct') }}</button></th>
              <th><button type="button" class="sort-btn" data-testid="sort-24h" @click="toggleSort('change_24h_pct')">24 小时{{ sortIndicator('change_24h_pct') }}</button></th>
              <th><button type="button" class="sort-btn" data-testid="sort-7d" @click="toggleSort('change_7d_pct')">7 天{{ sortIndicator('change_7d_pct') }}</button></th>
              <th>24h 高 / 低</th>
              <th><button type="button" class="sort-btn" data-testid="sort-volume" @click="toggleSort('usdt_volume_24h')">24h 成交额{{ sortIndicator('usdt_volume_24h') }}</button></th>
              <th><button type="button" class="sort-btn" data-testid="sort-funding" @click="toggleSort('funding_rate')">资金费率{{ sortIndicator('funding_rate') }}</button></th>
              <th><button type="button" class="sort-btn" data-testid="sort-oi" @click="toggleSort('open_interest')">持仓量 OI{{ sortIndicator('open_interest') }}</button></th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="item in visibleContracts"
              :key="item.symbol"
              :class="{ 'held-row': isHeld(item.symbol), 'active-row': selectedSymbol === item.symbol }"
              data-testid="trend-row"
            >
              <td>
                <strong>{{ item.symbol }}</strong>
                <span v-if="isHeld(item.symbol)" class="held-badge" data-testid="trend-held-badge">持仓</span>
                <span v-if="isCandidate(item.symbol)" class="candidate-badge" data-testid="trend-candidate-badge">候选</span>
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
              <td class="row-actions">
                <button
                  type="button"
                  class="kline-link"
                  :class="{ active: selectedSymbol === item.symbol }"
                  :data-testid="`trend-kline-${item.symbol}`"
                  @click="selectSymbol(item.symbol)"
                >
                  {{ selectedSymbol === item.symbol ? '查看中' : 'K 线' }}
                </button>
                <button
                  type="button"
                  class="candidate-toggle"
                  :class="{ active: isCandidate(item.symbol) }"
                  :disabled="candidateBusy === item.symbol"
                  :data-testid="`candidate-toggle-${item.symbol}`"
                  @click="toggleCandidate(item.symbol)"
                >
                  {{ isCandidate(item.symbol) ? '已候选' : '＋候选' }}
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-if="filteredContracts.length > TABLE_PAGE_SIZE" class="trends-more" data-testid="trends-table-more">
        <span>已显示 {{ visibleContracts.length }} / {{ filteredContracts.length }} 个合约</span>
        <button
          v-if="hiddenContractCount > 0"
          type="button"
          class="trends-more-btn"
          data-testid="trends-load-more"
          @click="tableLimit += TABLE_PAGE_SIZE"
        >
          加载更多（剩余 {{ hiddenContractCount }} 个）
        </button>
      </div>
      <p v-if="!filteredContracts.length && !loading" class="small-empty" data-testid="trends-table-empty">
        {{ contracts.length ? '没有符合筛选条件的合约。' : '暂无合约趋势数据。' }}
      </p>
    </section>

    <!-- 详情抽屉：不打断当前页签位置 -->
    <div
      v-if="selectedSymbol"
      class="trends-drawer-mask"
      data-testid="trends-detail-mask"
      @click.self="closeDetail"
    >
      <aside
        class="trends-drawer"
        role="dialog"
        aria-modal="true"
        :aria-label="`${selectedSymbol} 走势`"
        data-testid="trends-detail"
      >
        <div class="trends-drawer-head">
          <div>
            <h2>{{ selectedSymbol }} 走势</h2>
          </div>
          <button
            type="button"
            class="trends-drawer-close"
            data-testid="trends-detail-close"
            aria-label="关闭详情"
            @click="closeDetail"
          >
            关闭
          </button>
        </div>
        <div v-if="selectedContract || selectedPosition" class="trends-drawer-chips" data-testid="trends-detail-summary">
          <template v-if="selectedContract">
            <span>最新价 <strong>{{ selectedContract.last_price }}</strong></span>
            <span>1h <strong :class="pctClass(selectedContract.change_1h_pct)">{{ formatPct(selectedContract.change_1h_pct) }}</strong></span>
            <span>24h <strong :class="pctClass(selectedContract.change_24h_pct)">{{ formatPct(selectedContract.change_24h_pct) }}</strong></span>
            <span>7d <strong :class="pctClass(selectedContract.change_7d_pct)">{{ formatPct(selectedContract.change_7d_pct) }}</strong></span>
            <span>资金费率 <strong>{{ formatFunding(selectedContract.funding_rate) }}</strong></span>
          </template>
          <span v-if="selectedPosition" class="drawer-position">
            持仓
            <strong :class="selectedPosition.hold_side === 'long' ? 'price-up' : 'price-down'">{{ selectedPosition.hold_side === 'long' ? '多' : '空' }}</strong>
            {{ selectedPosition.total }} · 开仓 {{ selectedPosition.open_price_avg }} · 未实现盈亏
            <strong :class="pctClass(selectedPosition.unrealized_pl)">{{ selectedPosition.unrealized_pl }}</strong>
          </span>
        </div>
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
      </aside>
    </div>

    <details class="trends-footnote" data-testid="trends-footnote">
      <summary>口径说明、警告与源端信息（公开接口只读快照）</summary>
      <p>1 小时变化 = 最新价相对上一完整小时收盘锚点；7 天变化 = 最新价相对 7 个自然日前 UTC 日收盘锚点；24 小时变化来自平台 ticker 原文比率换算。锚点由后台 1H K 线补齐，缺失时显示「—」。候选合约由你手工维护，加入时对照当前全量快照校验。页面可见时每 60 秒静默刷新趋势快照与持仓，可在工具栏关闭。</p>
      <ul v-if="warnings.length">
        <li v-for="warning in warnings" :key="warning">{{ warning }}</li>
      </ul>
      <p>接收 {{ receivedAt }} · 检查 {{ checkedAt }} · 仅观察，不构成投资建议。</p>
    </details>
  </div>
</template>

<style scoped>
.trends-disclosure { margin-bottom: 12px; }
.venue-switch { display: inline-flex; padding: 3px; border-radius: 8px; background: var(--tr-surface-soft); border: 1px solid var(--tr-border); }
.venue-tab { padding: 3px 12px; border: 0; border-radius: 6px; background: transparent; color: var(--tr-text-muted); font-size: 12px; font-weight: 600; cursor: pointer; }
.venue-tab.active { background: var(--tr-surface, #fff); color: var(--tr-text); box-shadow: 0 1px 2px rgba(0, 0, 0, 0.08); }
.trends-tabs {
  display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 12px;
}
.trends-tab {
  display: inline-flex; align-items: center; gap: 6px;
  padding: 8px 16px; border: 1px solid #d7dee8; border-radius: 8px;
  background: #fff; color: #475569; font-size: 13px; cursor: pointer;
}
.trends-tab:hover { border-color: #93c5fd; color: #1d4ed8; }
.trends-tab.active { background: #2563eb; border-color: #2563eb; color: #fff; font-weight: 600; }
.tab-count {
  padding: 0 6px; border-radius: 999px; background: #eef2f7; color: #475569;
  font-size: 11px; line-height: 18px; font-variant-numeric: tabular-nums;
}
.trends-tab.active .tab-count { background: rgba(255, 255, 255, .22); color: #fff; }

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

.trends-account-strip {
  display: flex; flex-wrap: wrap; align-items: center; gap: 6px 18px;
  padding: 10px 16px; margin-bottom: 14px; font-size: 12px; color: #475569;
  font-variant-numeric: tabular-nums;
}
.trends-account-strip strong { color: #1e293b; }
.trends-account-strip small { margin-left: auto; font-size: 10px; color: #94a3b8; }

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
.trends-tab-alert { margin-bottom: 12px; }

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

.trends-more {
  display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px;
  margin-top: 10px; font-size: 11px; color: #64748b;
}
.trends-more-btn {
  padding: 4px 12px; border: 1px solid #bfdbfe; border-radius: 6px;
  background: #eff6ff; color: #1d4ed8; font-size: 12px; cursor: pointer;
}
.trends-more-btn:hover { background: #dbeafe; }

.leaderboard-modes {
  display: inline-flex; border: 1px solid #cbd5e1; border-radius: 6px; overflow: hidden; background: #f8fafc;
}
.leaderboard-stats {
  display: flex; flex-wrap: wrap; align-items: center; gap: 6px 16px; margin-bottom: 12px;
  font-size: 12px; color: #475569; font-variant-numeric: tabular-nums;
}
.leaderboard-stats strong { color: #1e293b; }
.leaderboard-stats .trends-more-btn { margin-left: auto; }
.leaderboard-table .metric-col { color: #1d4ed8; background: #f5f9ff; }
.leaderboard-table .top-row td { background: #fffdf5; }
.leaderboard-table .top-row.held-row td { background: #fffaf0; }
.leaderboard-table .top-row.active-row td { background: #eff6ff; }
.rank-badge {
  display: inline-flex; align-items: center; justify-content: center;
  min-width: 24px; height: 24px; padding: 0 6px; border-radius: 999px;
  font-size: 12px; font-weight: 700; font-variant-numeric: tabular-nums;
}
.rank-1 { background: #f59e0b; color: #fff; }
.rank-2 { background: #94a3b8; color: #fff; }
.rank-3 { background: #b45309; color: #fff; }
.rank-plain { background: #f1f5f9; color: #475569; }
.leaderboard-footnote { margin: 10px 0 0; font-size: 11px; color: #8793a5; }

.candidate-add { margin-bottom: 12px; }
.candidate-search { min-width: 300px; }
.candidate-suggestions {
  display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px;
}
.candidate-suggestion {
  display: inline-flex; align-items: center; gap: 5px;
  padding: 4px 10px; border: 1px solid #bfdbfe; border-radius: 6px;
  background: #eff6ff; color: #1d4ed8; font-size: 12px; cursor: pointer;
}
.candidate-suggestion:disabled { opacity: .55; cursor: default; }
.candidate-suggestion small { font-size: 11px; }
.candidate-hint { margin: 8px 0 0; font-size: 11px; color: #94a3b8; }

.trends-table { min-width: 1080px; }
.trends-table.positions-table { min-width: 1320px; }
.trends-table .price-cell { font-weight: 600; color: #263750; }
.trends-table th { white-space: nowrap; }
.trends-table .row-note { display: block; font-size: 10px; color: #b45309; }
.sort-btn {
  padding: 0; border: 0; background: transparent; color: inherit; font: inherit; cursor: pointer;
}
.sort-btn:hover { color: #2563eb; }
.leaderboard-sort { display: inline-flex; align-items: center; gap: 3px; }
.leaderboard-sort .sort-mark { font-size: 11px; opacity: .35; }
.leaderboard-sort:hover .sort-mark { opacity: .8; }
.leaderboard-sort.active { font-weight: 700; }
.leaderboard-sort.active .sort-mark { opacity: 1; }
.held-row td { background: #fffaf0; }
.active-row td { background: #eff6ff; }
.held-badge, .candidate-badge {
  display: inline-block; margin-left: 6px; padding: 1px 5px; border-radius: 3px;
  color: #fff; font-size: 10px; vertical-align: middle;
}
.held-badge { background: #f59e0b; }
.candidate-badge { background: #2563eb; }
.side-badge {
  display: inline-block; padding: 1px 6px; border-radius: 3px;
  color: #fff; font-size: 11px; font-weight: 600; margin-right: 4px;
}
.side-long { background: #d03050; }
.side-short { background: #16804a; }
.row-actions { display: flex; flex-wrap: wrap; gap: 4px; }
.kline-link {
  padding: 3px 9px; border: 1px solid #2f6fd0; border-radius: 3px;
  background: #fff; color: #2f6fd0; font-size: 11px; cursor: pointer;
}
.kline-link.active { background: #2f6fd0; color: #fff; }
.candidate-toggle {
  padding: 3px 9px; border: 1px solid #bfdbfe; border-radius: 3px;
  background: #fff; color: #1d4ed8; font-size: 11px; cursor: pointer; white-space: nowrap;
}
.candidate-toggle.active { background: #2563eb; border-color: #2563eb; color: #fff; }
.candidate-toggle:disabled { opacity: .55; cursor: default; }
.candidate-remove {
  padding: 3px 9px; border: 1px solid #fca5a5; border-radius: 3px;
  background: #fff; color: #b91c1c; font-size: 11px; cursor: pointer;
}
.candidate-remove:disabled { opacity: .55; cursor: default; }
.price-up { color: #d03050; font-weight: 600; }
.price-down { color: #16804a; font-weight: 600; }

.trends-drawer-mask {
  position: fixed; inset: 0; z-index: 60; background: rgba(15, 23, 42, .38);
  display: flex; justify-content: flex-end;
}
.trends-drawer {
  width: min(620px, 100vw); height: 100%; overflow-y: auto; background: #fff;
  box-shadow: -12px 0 32px rgba(15, 23, 42, .2); padding: 18px 20px 24px;
  display: flex; flex-direction: column; gap: 12px;
}
.trends-drawer-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
.trends-drawer-head h2 { margin: 4px 0 0; font-size: 17px; }
.trends-drawer-head h2 small { display: block; margin: 3px 0 0; font-size: 11px; color: #8793a5; font-weight: 400; }
.trends-drawer-close {
  padding: 5px 12px; border: 1px solid #cbd5e1; border-radius: 6px;
  background: #fff; color: #475569; font-size: 12px; cursor: pointer; white-space: nowrap;
}
.trends-drawer-close:hover { border-color: #93c5fd; color: #1d4ed8; }
.trends-drawer-chips {
  display: flex; flex-wrap: wrap; align-items: center; gap: 6px 14px;
  padding: 9px 12px; border: 1px solid #e2e8f0; border-radius: 8px;
  background: #f8fafc; font-size: 12px; color: #475569; font-variant-numeric: tabular-nums;
}
.trends-drawer-chips strong { color: #1e293b; }
.trends-drawer-chips strong.price-up { color: #d03050; }
.trends-drawer-chips strong.price-down { color: #16804a; }
.drawer-position { flex-basis: 100%; color: #64748b; }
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
  .candidate-search { min-width: 0; width: 100%; }
}
</style>
