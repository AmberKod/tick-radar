<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NAlert, NButton, NInput, NSelect } from 'naive-ui'
import { getHistory, getIndicators, getMinuteHistory, getMinuteIndicators } from '../api'
import { getGroups, getItems } from '../../watchlist/api'
import { ApiError } from '../../../shared/api/client'
import type { DailyIndicatorsResponse, IndicatorExtraParameters, IndicatorParameters, HistoryAdjustment, HistoryResponse, MinuteHistoryResponse, MinuteIndicatorsResponse } from '../types'
import HistoryChart from '../components/HistoryChart.vue'
import QuickPriceAlertModal from '../components/QuickPriceAlertModal.vue'
import IndicatorProfilePanel from '../../indicators/components/IndicatorProfilePanel.vue'
import { useAuthStore } from '../../auth/stores/auth'
const route = useRoute(), router = useRouter()
const symbol = ref(''), limit = ref(120), adjustment = ref<HistoryAdjustment>('raw')
const period = ref<'day' | 'm15'>(route.query.period === 'm15' ? 'm15' : 'day')
const title = computed(() => period.value === 'm15' ? '历史15分钟' : '历史日线')
const result = ref<HistoryResponse | MinuteHistoryResponse | null>(null), error = ref(''), loading = ref(false)
// 分钟线宽限期由服务端下发，前端不硬编码「15 分钟」，避免改配置后文案与行为不一致。
const minuteGraceText = computed(() => {
  const value = result.value
  const seconds = value && 'bar_grace_seconds' in value ? value.bar_grace_seconds : null
  if (seconds == null) return '15 分钟'
  if (seconds === 0) return '0 秒'
  if (seconds % 60 === 0) return `${seconds / 60} 分钟`
  return `${seconds} 秒`
})
const indicatorsEnabled = ref(route.query.indicators !== 'off'), indicators = ref<DailyIndicatorsResponse | MinuteIndicatorsResponse | null>(null)
const latest = computed(() => result.value && ('latest_timestamp' in result.value ? result.value.latest_timestamp ? time(result.value.latest_timestamp) : '暂无时间' : result.value.latest_date || '暂无日期'))
const earliest = computed(() => result.value && 'earliest_timestamp' in result.value && result.value.earliest_timestamp ? time(result.value.earliest_timestamp) : '')
function barKey(bar: { timestamp: string } | { date: string }) { return 'timestamp' in bar ? bar.timestamp : bar.date }
const importantWarnings = computed(() => indicators.value?.warnings.filter(warning => /预热不足|未达到|缺失/.test(warning)) || [])
const shortParameters: IndicatorParameters = { ma_period: 10, macd_fast: 6, macd_slow: 13, macd_signal: 5, kdj_lookback: 13, kdj_k: 5, kdj_d: 5, atr_period: 14 }
const standardParameters: IndicatorParameters = { ma_period: 20, macd_fast: 12, macd_slow: 26, macd_signal: 9, kdj_lookback: 9, kdj_k: 3, kdj_d: 3, atr_period: 14 }
const parameters = ref<IndicatorParameters>({ ...shortParameters })
// RSI/BOLL 仅随本次计算提交，不进入已保存的指标配置。
const defaultExtras: IndicatorExtraParameters = { rsi_period: 14, boll_period: 20, boll_multiplier: '2' }
const extrasEnabled = ref(false), extraParameters = ref<IndicatorExtraParameters>({ ...defaultExtras })
const auth = useAuthStore()
const profileMarket = computed(() => {
  const market = symbol.value.trim().toUpperCase().split(':')[0]
  return market === 'CN' || market === 'HK' || market === 'US' ? market : null
})
watch(() => auth.epoch, () => { parameters.value = { ...shortParameters }; extraParameters.value = { ...defaultExtras } }, { flush: 'sync' })
const parameterFields: { key: keyof IndicatorParameters; label: string; min: number; max: number }[] = [
  { key: 'ma_period', label: 'MA 周期', min: 2, max: 120 },
  { key: 'macd_fast', label: 'MACD 快线', min: 2, max: 60 }, { key: 'macd_slow', label: 'MACD 慢线', min: 3, max: 120 }, { key: 'macd_signal', label: 'MACD 信号周期', min: 2, max: 60 },
  { key: 'kdj_lookback', label: 'KDJ 回看周期', min: 2, max: 120 }, { key: 'kdj_k', label: 'K 平滑周期', min: 2, max: 60 }, { key: 'kdj_d', label: 'D 平滑周期', min: 2, max: 60 },
  { key: 'atr_period', label: 'ATR 周期', min: 2, max: 120 },
]
const parameterError = computed(() => {
  if (period.value === 'm15' && limit.value > 320) return '15分钟历史最多支持 320 根；请明确改选根数。'
  if (!indicatorsEnabled.value) return ''
  if (period.value === 'm15' && limit.value > 250) return '计算15分钟指标最多支持 250 根，以保留预热数据；请明确改选 250 根或关闭指标。'
  if (period.value === 'day' && limit.value > 500) return '计算日线指标最多支持 500 根，以保留预热数据；请明确改选 500 根或关闭指标。'
  if (parameterFields.some(field => !Number.isInteger(parameters.value[field.key]) || parameters.value[field.key] < field.min || parameters.value[field.key] > field.max)) return '指标参数必须为指定范围内的整数。'
  if (parameters.value.macd_fast >= parameters.value.macd_slow) return 'MACD 快线周期必须小于慢线周期。'
  if (!extrasEnabled.value) return ''
  const extra = extraParameters.value
  if (![extra.rsi_period, extra.boll_period].every(value => Number.isInteger(value) && value! >= 2 && value! <= 120)) return 'RSI 与 BOLL 周期必须为 2–120 的整数。'
  const multiplier = String(extra.boll_multiplier ?? '').trim()
  return /^[0-5](?:\.\d{1,2})?$/.test(multiplier) && Number(multiplier) >= 0.1 && Number(multiplier) <= 5 ? '' : 'BOLL 倍数须为 0.1–5 的十进制数字，最多两位小数。'
})
let revision = 0, controller: AbortController | undefined
const limits = computed(() => (period.value === 'm15' ? [60, 120, 250, 320] : [60, 120, 250, 500, 640]).map(value => ({ label: `${value} 根`, value })))
const periods = [{ label: '日线', value: 'day' }, { label: '15分钟', value: 'm15' }]
const minuteAdjustments = [{ label: '供应商原始口径（未经核验）', value: 'vendor_unverified' }]
const adjustments = [{ label: '不复权', value: 'raw' }, { label: '前复权', value: 'qfq' }, { label: '后复权', value: 'hfq' }]
const adjustmentLabels = { raw: '不复权', qfq: '前复权', hfq: '后复权' }
async function load(value: string) {
  const current = ++revision
  controller?.abort(); controller = new AbortController()
  result.value = null; indicators.value = null; error.value = ''; loading.value = false
  symbol.value = value.trim().toUpperCase()
  if (!symbol.value) return
  if (!/^(CN:\d{6}|HK:\d{5}|US:[A-Z][A-Z0-9.-]*)$/.test(symbol.value)) { error.value = '请输入标准证券代码，例如 CN:600519、HK:00700 或 US:AAPL。'; return }
  if (period.value === 'm15' && (symbol.value.startsWith('CN:') ? /^CN:(4|8|92)/.test(symbol.value) : !/^(HK|US):/.test(symbol.value))) { error.value = '15分钟历史支持沪深证券、港股与美股（CN:600519 / HK:00700 / US:AAPL）；北京BSE暂不支持（MINUTE_MARKET_UNSUPPORTED）。'; return }
  if (parameterError.value) { error.value = parameterError.value; return }
  const requestedSymbol = symbol.value, requestedAdjustment = adjustment.value, requestedPeriod = period.value
  loading.value = true
  try {
    const options = { signal: controller.signal }
    const extras = extrasEnabled.value ? { ...extraParameters.value, boll_multiplier: String(extraParameters.value.boll_multiplier ?? '').trim() } : null
    const calculated = indicatorsEnabled.value ? requestedPeriod === 'm15' ? await getMinuteIndicators(requestedSymbol, limit.value, { ...parameters.value }, options, extras) : await getIndicators(requestedSymbol, limit.value, requestedAdjustment, { ...parameters.value }, options, extras) : null
    const data = calculated ? calculated.history : requestedPeriod === 'm15' ? await getMinuteHistory(requestedSymbol, limit.value, options) : await getHistory(requestedSymbol, limit.value, requestedAdjustment, options)
    if (current !== revision) return
    const expectedMarket = requestedSymbol.split(':')[0]
    // 分钟线来源有三种（腾讯/Alpaca/通达信），复权口径随源不同：只校验取值合法，不硬编码单一来源。
    const minuteAdjustmentValid = ['raw', 'vendor_unverified'].includes(data.adjustment)
    if ((calculated || requestedPeriod === 'm15') && (data.symbol !== requestedSymbol || data.period !== requestedPeriod || data.market !== expectedMarket || (requestedPeriod === 'm15' ? !minuteAdjustmentValid : data.adjustment !== requestedAdjustment))) throw new Error('指标响应证券、周期或复权方式不匹配，请重新查询。')
    const valid = data.bars.every(bar => ('timestamp' in bar ? /^\d{4}-\d{2}-\d{2}T.*(?:Z|[+-]\d{2}:\d{2})$/.test(bar.timestamp) && Number.isFinite(Date.parse(bar.timestamp)) : /^\d{4}-\d{2}-\d{2}$/.test(bar.date)) && [bar.open, bar.high, bar.low, bar.close].every(value => value.trim() !== '' && Number.isFinite(Number(value)) && Number(value) > 0) && bar.volume.trim() !== '' && Number.isFinite(Number(bar.volume)) && Number(bar.volume) >= 0)
    const ordered = data.bars.every((bar, index) => index === 0 || ('timestamp' in bar ? Date.parse(bar.timestamp) > Date.parse(barKey(data.bars[index - 1]!)) : barKey(bar) > barKey(data.bars[index - 1]!)))
    if (!valid || !ordered) throw new Error('历史数据格式异常，无法绘制K线，请稍后重试。')
    if (calculated) {
      const values = ['ma', 'dif', 'dea', 'macd', 'k', 'd', 'j', 'atr'] as const
      if (calculated.points.length !== data.bars.length || !calculated.points.every((point, index) => barKey(point) === barKey(data.bars[index]!) && values.every(key => point[key] === null || (typeof point[key] === 'string' && point[key].trim() !== '' && Number.isFinite(Number(point[key])))))) throw new Error('指标数据格式异常或日期未对齐，无法绘图。')
      if (calculated.extras) {
        const extraValues = ['rsi', 'boll_mid', 'boll_upper', 'boll_lower'] as const
        if (calculated.extras.points.length !== data.bars.length || !calculated.extras.points.every((point, index) => barKey(point) === barKey(data.bars[index]!) && extraValues.every(key => point[key] === null || (typeof point[key] === 'string' && point[key].trim() !== '' && Number.isFinite(Number(point[key])))))) throw new Error('RSI/BOLL 数据格式异常或日期未对齐，无法绘图。')
      } else if (extras) throw new Error('已请求 RSI/BOLL，但响应未包含对应数据，请重新查询。')
      indicators.value = calculated
    }
    result.value = data
  } catch (cause) {
    if (current !== revision) return
    error.value = cause instanceof ApiError ? `${cause.message}（${cause.code}；请求 ID：${cause.requestId}）` : cause instanceof Error ? cause.message : '历史日线读取失败，请稍后重试。'
  } finally { if (current === revision) loading.value = false }
}
async function lookup(value = symbol.value) {
  const next = value.trim().toUpperCase()
  const query = { ...(next ? { symbol: next } : {}), ...(period.value === 'm15' ? { period: 'm15' } : {}), ...(!indicatorsEnabled.value ? { indicators: 'off' } : {}) }
  if (route.query.symbol !== next || route.query.period !== query.period || route.query.indicators !== query.indicators) await router.push({ path: '/market/history', query })
  else await load(next)
}
let skipIndicatorWatch = false
watch(indicatorsEnabled, () => {
  if (skipIndicatorWatch) { skipIndicatorWatch = false; return }
  if (symbol.value.trim()) void load(symbol.value)
})
watch(period, value => { if (value !== (route.query.period === 'm15' ? 'm15' : 'day')) void lookup() })
watch(() => [route.query.symbol, route.query.period, route.query.indicators], ([value, requestedPeriod, requestedIndicators]) => {
  period.value = requestedPeriod === 'm15' ? 'm15' : 'day'
  const desiredIndicators = requestedIndicators !== 'off'
  if (indicatorsEnabled.value !== desiredIndicators) {
    skipIndicatorWatch = true
    indicatorsEnabled.value = desiredIndicators
  }
  void load(typeof value === 'string' ? value : '')
}, { immediate: true })

// 自选标的快捷切换条 + 键盘 ←/→ 极速切股 + 邻股静默预取（借鉴 all-stock-panel useListNav）。
const navSymbols = ref<string[]>([])
const quickAlertOpen = ref(false)
const quickAlertPrice = ref('')
const quickAlertNotice = ref('')
const prefetched = new Set<string>()
const currentNavIndex = computed(() => navSymbols.value.indexOf(symbol.value.trim().toUpperCase()))
let navController: AbortController | undefined

async function loadWatchlistNav() {
  navController?.abort()
  if (!auth.authenticated) { navSymbols.value = []; return }
  const request = new AbortController()
  navController = request
  const epoch = auth.epoch
  try {
    const res = await getGroups({ signal: request.signal })
    if (!auth.authenticated || auth.epoch !== epoch || request.signal.aborted) return
    const collected: string[] = []
    for (const group of res.groups.slice(0, 6)) {
      const items = await getItems(group.id, { signal: request.signal })
      if (!auth.authenticated || auth.epoch !== epoch || request.signal.aborted) return
      for (const item of items.items) {
        if (!collected.includes(item.security.symbol)) collected.push(item.security.symbol)
      }
    }
    navSymbols.value = collected
  } catch {
    if (!request.signal.aborted) navSymbols.value = []
  }
}

function prefetchNeighbor(target: string) {
  if (period.value !== 'day' || !target) return
  const key = `${target}:${limit.value}:${adjustment.value}`
  if (prefetched.has(key)) return
  prefetched.add(key)
  void getHistory(target, limit.value, adjustment.value).catch(() => { prefetched.delete(key) })
}

watch([currentNavIndex, navSymbols, period], ([idx, list, p]) => {
  if (p !== 'day' || idx < 0 || list.length < 2) return
  const prev = list[(idx - 1 + list.length) % list.length]
  const next = list[(idx + 1) % list.length]
  if (prev && prev !== symbol.value) prefetchNeighbor(prev)
  if (next && next !== symbol.value) prefetchNeighbor(next)
})

function stepWatchlist(delta: -1 | 1) {
  const list = navSymbols.value
  if (list.length < 2) return
  const idx = currentNavIndex.value
  const nextIndex = idx < 0 ? 0 : (idx + delta + list.length) % list.length
  const target = list[nextIndex]
  if (target) void lookup(target)
}

function onKeydown(event: KeyboardEvent) {
  if (quickAlertOpen.value || navSymbols.value.length < 2) return
  const target = event.target as HTMLElement | null
  if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.tagName === 'SELECT' || target.isContentEditable)) return
  if (event.key === 'ArrowLeft') { event.preventDefault(); stepWatchlist(-1) }
  else if (event.key === 'ArrowRight') { event.preventDefault(); stepWatchlist(1) }
}

function openQuickAlert(price: string) {
  quickAlertPrice.value = price
  quickAlertOpen.value = true
}

function onQuickAlertCreated(message: string) {
  quickAlertNotice.value = message
}

watch(() => auth.epoch, () => { navController?.abort(); navSymbols.value = []; quickAlertOpen.value = false; quickAlertNotice.value = ''; prefetched.clear() })
onMounted(() => { void loadWatchlistNav(); window.addEventListener('keydown', onKeydown) })
onBeforeUnmount(() => { ++revision; controller?.abort(); navController?.abort(); window.removeEventListener('keydown', onKeydown) })
function time(value: string) {
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? value : `${parsed.toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })} GMT+8`
}
</script>
<template>
  <div class="business-page history-page">
    <section class="page-heading"><div><h1>{{ title }}</h1></div></section>
    <section class="panel business-panel">
      <form class="toolbar history-form" @submit.prevent="lookup()">
        <NInput v-model:value="symbol" placeholder="CN:600519、HK:00700、US:AAPL" aria-label="历史证券代码" />
        <NSelect v-model:value="limit" :options="limits" aria-label="历史根数" />
        <NSelect v-model:value="period" :options="periods" aria-label="周期" />
        <NSelect v-if="period === 'day'" v-model:value="adjustment" :options="adjustments" aria-label="复权方式" />
        <NSelect v-else value="vendor_unverified" :options="minuteAdjustments" disabled aria-label="复权方式" />
        <NButton type="primary" attr-type="submit" :loading="loading" :disabled="!symbol.trim() || !!parameterError">{{ period === 'm15' ? '查询15分钟K线' : '查询历史日线' }}</NButton>
      </form>
      <label class="indicator-toggle"><input v-model="indicatorsEnabled" type="checkbox" /> 显示技术指标</label><span class="indicator-hint">默认显示 MA 与 MACD，图中可切换 KDJ / ATR；RSI 与 BOLL 需在指标参数中勾选；开关自动更新</span>
      <details v-if="indicatorsEnabled" class="indicator-settings">
        <summary>指标参数（编辑或载入后，点击查询应用）</summary>
        <div class="sample-actions"><NButton @click="parameters = { ...shortParameters }">短周期观察</NButton><NButton @click="parameters = { ...standardParameters }">标准参数</NButton></div>
        <div class="parameter-grid"><label v-for="field in parameterFields" :key="field.key">{{ field.label }}<input v-model.number="parameters[field.key]" type="number" :min="field.min" :max="field.max" step="1" :aria-label="field.label" /></label></div>
        <label class="indicator-toggle"><input v-model="extrasEnabled" type="checkbox" aria-label="同时计算 RSI 与 BOLL" /> 同时计算 RSI 与 BOLL（不随指标配置保存，点击查询应用）</label>
        <div v-if="extrasEnabled" class="parameter-grid"><label>RSI 周期<input v-model.number="extraParameters.rsi_period" type="number" min="2" max="120" step="1" aria-label="RSI 周期" /></label><label>BOLL 周期<input v-model.number="extraParameters.boll_period" type="number" min="2" max="120" step="1" aria-label="BOLL 周期" /></label><label>BOLL 倍数<input v-model="extraParameters.boll_multiplier" inputmode="decimal" aria-label="BOLL 倍数" /></label></div>
        <IndicatorProfilePanel :parameters="parameters" :timeframe="period" :adjustment="period === 'm15' ? 'vendor_unverified' : adjustment" :market="profileMarket" @load="parameters = { ...$event }" />
      </details>
      <p v-if="parameterError" role="alert" class="parameter-error">{{ parameterError }}</p>
      <div class="sample-actions"><span>示例代码</span><NButton v-for="sample in ['CN:600519', 'CN:000001', 'HK:00700', 'US:AAPL']" :key="sample" text @click="lookup(sample)">{{ sample }}</NButton></div>
      <div v-if="navSymbols.length" class="watchlist-nav-bar" data-testid="watchlist-nav-bar">
        <span class="nav-label">自选快切</span>
        <NButton v-if="navSymbols.length > 1" size="tiny" data-testid="watchlist-prev-btn" @click="stepWatchlist(-1)">← 上一只</NButton>
        <button v-for="item in navSymbols" :key="item" type="button" class="nav-chip" :class="{ active: item === symbol }" @click="lookup(item)">{{ item }}</button>
        <NButton v-if="navSymbols.length > 1" size="tiny" data-testid="watchlist-next-btn" @click="stepWatchlist(1)">下一只 →</NButton>
        <span v-if="navSymbols.length > 1" class="nav-shortcut-hint">支持键盘 ← / → 切换</span>
      </div>
      <p v-if="period === 'day'" class="muted">周期：日线 · 排除交易所当地日期为今天的 Bar · 成交量保留原始口径 · 美股暂不支持后复权</p>
      <p v-else class="muted">周期：15分钟 · 沪深走腾讯、美股优先 Alpaca、港股与未配 Alpaca 的美股走通达信扩展行情（≤700 根、近 1–3 个交易日）· 仅呈现时间标签不晚于当前时间减 {{ minuteGraceText }}的 Bar（上游标签为区间结束时刻）；不代表历史连续性，不自动刷新。</p>
    </section>
    <NAlert v-if="quickAlertNotice" type="success" closable data-testid="quick-alert-notice" @close="quickAlertNotice = ''">{{ quickAlertNotice }}</NAlert>
    <NAlert v-if="error" type="error" :title="`${title}读取失败`" role="alert">{{ error }}</NAlert>
    <p v-if="loading" class="small-empty" role="status">正在读取{{ title }}…</p>
    <section v-if="result" class="panel business-panel">
      <h2>{{ result.symbol }} · {{ title }}</h2>
      <div class="history-meta"><span>历史截至 {{ latest }}</span><span>实际 {{ result.actual_count }} 根 / 请求 {{ result.requested_limit }} 根</span><span>来源 {{ result.source }}</span><span>{{ result.adjustment === 'vendor_unverified' ? '供应商原始口径（未经核验）' : adjustmentLabels[result.adjustment] }} · {{ result.market }} · {{ result.currency }}</span><span>采集时间 {{ time(result.checked_at) }}</span><span>数据截至 {{ result.data_as_of ? period === 'm15' ? time(result.data_as_of) : result.data_as_of : '暂无日期' }}</span><span v-if="earliest">历史起点 {{ earliest }}</span></div>
      <NAlert v-if="!result.history_complete || result.actual_count < result.requested_limit" type="warning">历史覆盖不足：{{ result.coverage_reason || '数据源返回的历史根数少于请求根数。' }}</NAlert>
      <details class="history-source-details"><summary>数据来源与口径说明</summary><p v-for="warning in result.warnings || []" :key="warning">{{ warning }}</p></details>
      <section v-if="indicators" class="indicator-metadata">
        <h3>{{ period === 'm15' ? '15分钟指标' : '已计算指标' }} · {{ indicators.algorithm_version }}</h3>
        <p>数据截至 {{ indicators.as_of ? period === 'm15' ? time(indicators.as_of) : indicators.as_of : '暂无日期' }} · 计算时间 {{ time(indicators.calculated_at) }}</p>
        <p>来源 {{ indicators.source_bars }} 根 · 实际预热 {{ indicators.warmup_bars }} 根 / 请求预热 {{ indicators.warmup_requested }} 根 · 展示 {{ indicators.visible_bars }} 根</p>
        <p>实际参数：MA {{ indicators.parameters.ma_period }}；MACD {{ indicators.parameters.macd_fast }}/{{ indicators.parameters.macd_slow }}/{{ indicators.parameters.macd_signal }}；KDJ {{ indicators.parameters.kdj_lookback }}/{{ indicators.parameters.kdj_k }}/{{ indicators.parameters.kdj_d }}；ATR {{ indicators.parameters.atr_period }}</p>
        <p v-if="indicators.extras" data-testid="extras-metadata">RSI {{ indicators.extras.parameters.rsi_period }}；BOLL {{ indicators.extras.parameters.boll_period }} / {{ indicators.extras.parameters.boll_multiplier }} · {{ indicators.extras.algorithm_version }} · 请求预热 {{ indicators.extras.warmup_requested }} 根</p>
        <NAlert v-for="warning in importantWarnings" :key="warning" type="warning">{{ warning }}</NAlert>
        <details class="indicator-notes"><summary>指标公式与计算口径</summary><p class="parameter-hash">参数摘要 {{ indicators.parameter_hash }}</p><p v-for="note in indicators.formula_notes" :key="note">{{ note }}</p><template v-if="indicators.extras"><p class="parameter-hash">RSI/BOLL 参数摘要 {{ indicators.extras.parameter_hash }}</p><p v-for="note in indicators.extras.formula_notes" :key="note">{{ note }}</p></template><p v-for="warning in indicators.warnings" :key="warning">{{ warning }}</p></details>
        <p>仅用于观察，不提供买卖信号。</p>
      </section>
      <HistoryChart v-if="result.bars.length" :key="`${result.symbol}-${result.adjustment}-${result.requested_limit}-${result.checked_at}-${indicators?.parameter_hash || ''}-${indicators?.extras?.parameter_hash || ''}-${indicators?.calculated_at || ''}`" :symbol="result.symbol" :period="period" :bars="result.bars" :points="indicators?.points" :parameters="indicators?.parameters" :extra-points="indicators?.extras?.points" :extra-parameters="indicators?.extras?.parameters" @quick-alert="openQuickAlert" />
      <p v-else class="small-empty">暂无可用{{ title }}，请更换标的或稍后重试。</p>
      <p class="muted">仅用于观察。历史数据不是实时行情，不拼接当前报价。</p>
    </section>
    <p v-else-if="!loading && !error" class="small-empty">输入标准证券代码或点击示例，查询{{ title }}。</p>
    <QuickPriceAlertModal
      v-model:show="quickAlertOpen"
      :symbol="result?.symbol || symbol"
      :suggested-price="quickAlertPrice"
      :reference-close="result?.bars.at(-1)?.close ?? null"
      @created="onQuickAlertCreated"
    />
  </div>
</template>
<style scoped>
.indicator-toggle { display: inline-flex; align-items: center; gap: 6px; margin: 16px 0; }
.indicator-settings summary { cursor: pointer; }
.indicator-hint { display: inline-block; margin-left: 12px; font-size: 12px; color: #596579; line-height: 1.8; }
.parameter-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(145px, 1fr)); gap: 12px; margin: 12px 0; }
.parameter-grid label { display: grid; gap: 6px; }
.parameter-grid input { width: 100%; box-sizing: border-box; padding: 8px; border: 1px solid #cbd5e1; border-radius: 6px; }
.parameter-error { color: #d03050; }
.indicator-metadata { font-size: 13px; line-height: 1.8; }
.parameter-hash { overflow-wrap: anywhere; }
.history-form { display: grid; grid-template-columns: minmax(200px, 1fr) 110px 110px minmax(160px, auto) auto; }
.history-meta { display: flex; flex-wrap: wrap; gap: 10px 24px; margin: 16px 0; color: #596579; font-size: 13px; }
.history-source-details { margin: 12px 0 18px; color: #596579; font-size: 12px; line-height: 1.8; }
.history-source-details summary { cursor: pointer; }
.history-source-details p { margin: 6px 0; }
.watchlist-nav-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin: 10px 0 6px; padding: 8px 10px; border-radius: 8px; background: #f8fafd; border: 1px solid #e4eaf3; font-size: 12px; }
.nav-label { color: #64748b; font-weight: 600; margin-right: 2px; }
.nav-chip { border: 1px solid #cbd5e1; background: #fff; color: #334155; border-radius: 999px; padding: 2px 10px; font-size: 12px; cursor: pointer; font-variant-numeric: tabular-nums; }
.nav-chip.active { border-color: #2563eb; background: #2563eb; color: #fff; font-weight: 600; }
.nav-shortcut-hint { margin-left: auto; color: #94a3b8; font-size: 11px; }
@media (max-width: 760px) { .history-form { grid-template-columns: 1fr 1fr; } .history-form > :first-child { grid-column: 1 / -1; } }
</style>
