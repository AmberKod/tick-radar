<script setup lang="ts">
import { computed, ref } from 'vue'
import { NButton, NIcon, NInput, NInputNumber, NSelect } from 'naive-ui'
import { Play, LineChart, BookmarkPlus, Plus, Trash2, ShieldCheck } from 'lucide-vue-next'
import {
  runPortfolioBacktest,
  runPortfolioGrid,
  savePortfolioObservation,
  type PortfolioBacktestRequest,
  type PortfolioBacktestResponse,
  type PortfolioGridParams,
  type PortfolioGridRequest,
  type PortfolioGridResponse,
} from '../api'
import { decimalLabel } from '../../portfolio/composables/format'
import { ApiError, errorMessage } from '../../../shared/api/client'

// 与后端默认值保持一致；请求契约要求显式传，避免前后端默认值悄悄漂移。
const COST_DEFAULTS = { fee_rate: '0.0003', slippage_rate: '0.0005', initial_cash: '100000' }
const MAX_LEGS = 8

type StrategyKey = 'ma_cross' | 'rsi_reversal'
type WeightMode = 'signal' | 'static'
type RebalanceKey = 'none' | 'weekly' | 'monthly' | 'quarterly'

const STRATEGY_OPTIONS: { label: string; value: StrategyKey }[] = [
  { label: '快慢均线交叉', value: 'ma_cross' },
  { label: 'RSI 超卖反转', value: 'rsi_reversal' },
]

const STRATEGY_SHORT: Record<StrategyKey, string> = {
  ma_cross: '均线交叉',
  rsi_reversal: 'RSI 反转',
}

// 空串表示「跟随默认策略」：让默认策略只有一个来源，避免默认与逐标的各存一份而互相漂移。
const LEG_STRATEGY_OPTIONS: { label: string; value: StrategyKey | '' }[] = [
  { label: '跟随默认', value: '' },
  ...STRATEGY_OPTIONS,
]

const WEIGHT_MODE_OPTIONS: { label: string; value: WeightMode }[] = [
  { label: '信号驱动（信号为假则持有现金）', value: 'signal' },
  { label: '固定权重（不看信号）', value: 'static' },
]

const REBALANCE_OPTIONS: { label: string; value: RebalanceKey }[] = [
  { label: '仅建仓一次（权重随价格漂移）', value: 'none' },
  { label: '每周再平衡', value: 'weekly' },
  { label: '每月再平衡', value: 'monthly' },
  { label: '每季度再平衡', value: 'quarterly' },
]

type Leg = { symbol: string; weightPct: number | null; strategy: StrategyKey | '' }

const strategy = ref<StrategyKey>('ma_cross')
const weightMode = ref<WeightMode>('signal')
const rebalance = ref<RebalanceKey>('monthly')
const limit = ref<number | null>(400)
const fast = ref<number | null>(5)
const slow = ref<number | null>(20)
const rsiPeriod = ref<number | null>(14)
const oversold = ref<number | null>(30)
const overbought = ref<number | null>(70)
const legs = ref<Leg[]>([
  { symbol: 'CN:600519', weightPct: 30, strategy: '' },
  { symbol: 'CN:601318', weightPct: 30, strategy: '' },
])
const loading = ref(false)
const error = ref('')
const result = ref<PortfolioBacktestResponse | null>(null)
const label = ref('')
const saving = ref(false)
const saveError = ref('')
const savedHint = ref('')

// 保存的必须是「屏幕上这份结果」的口径，所以记下本次真正发出的请求体，
// 而不是保存时表单里的现值（否则改完参数没重跑，会把旧结果按新参数存进去）。
const lastRun = ref<PortfolioBacktestRequest | null>(null)

const emit = defineEmits<{ saved: [] }>()

const totalWeight = computed(() =>
  legs.value.reduce((sum, leg) => sum + (leg.weightPct ?? 0), 0),
)

// 实际会跑到的策略集合：默认策略 + 各标的的显式选择。参数校验与字段展示都跟着它走，
// 否则「只跑 RSI 的组合」会被非法的均线窗口挡住，或者反过来漏校验。
const usedStrategies = computed<StrategyKey[]>(() => {
  const set = new Set<StrategyKey>()
  for (const leg of legs.value) set.add(leg.strategy || strategy.value)
  return [...set]
})

const mixedStrategies = computed(() => usedStrategies.value.length > 1)

const paramsValid = computed(() => {
  const filled = legs.value.filter(leg => leg.symbol.trim())
  if (filled.length < 2) return '组合至少需要 2 个标的'
  if (legs.value.some(leg => !leg.symbol.trim())) return '存在空的标的代码'
  if (legs.value.some(leg => leg.weightPct == null || leg.weightPct <= 0))
    return '每个标的的目标权重必须大于 0'
  if (totalWeight.value > 100) return `目标权重合计 ${totalWeight.value}%，不能超过 100%（差额留作现金）`
  const l = limit.value
  if (l == null || !Number.isInteger(l) || l < 60 || l > 640) return '样本上限需为 60–640 的整数'
  if (usedStrategies.value.includes('ma_cross')) {
    const f = fast.value
    const s = slow.value
    if (f == null || s == null || !Number.isInteger(f) || !Number.isInteger(s))
      return '均线窗口必须填写整数'
    if (f < 2 || s < 3) return '快线至少 2 根、慢线至少 3 根'
    if (f >= s) return '快线窗口必须小于慢线窗口'
    if (s + 2 > l) return '样本上限必须大于慢线窗口 + 2'
  }
  if (usedStrategies.value.includes('rsi_reversal')) {
    const period = rsiPeriod.value
    const low = oversold.value
    const high = overbought.value
    if (period == null || low == null || high == null) return 'RSI 周期与阈值必须填写'
    if (!Number.isInteger(period) || period < 2 || period > 120) return 'RSI 周期需在 2–120 之间'
    if (low <= 0 || high >= 100) return 'RSI 阈值需在 0–100 之间'
    if (low >= high) return '超卖阈值必须小于超买阈值'
    if (period + 2 > l) return '样本上限必须大于 RSI 周期 + 2'
  }
  return ''
})

// 百分比 → 小数权重。用定点小数转换，避免 33.3/100 这类浮点尾巴进到请求里。
function pctToWeight(pct: number): string {
  return (pct / 100).toFixed(6).replace(/0+$/, '').replace(/\.$/, '')
}

function addLeg() {
  if (legs.value.length >= MAX_LEGS) return
  legs.value.push({ symbol: '', weightPct: 10, strategy: '' })
}

function removeLeg(index: number) {
  if (legs.value.length <= 2) return
  legs.value.splice(index, 1)
}

const totalReturn = computed(() => Number(result.value?.metrics.total_return_pct ?? 0))

const equityPath = computed(() => {
  const points = (result.value?.equity || []).map(item => Number(item.nav))
  if (points.length < 2) return null
  const width = 640
  const height = 150
  const padX = 12
  const padY = 14
  const min = Math.min(...points)
  const max = Math.max(...points)
  const span = max - min || 1
  const coords = points.map((value, index) => {
    const x = padX + (index / (points.length - 1)) * (width - padX * 2)
    const y = height - padY - ((value - min) / span) * (height - padY * 2)
    return `${Math.round(x * 10) / 10},${Math.round(y * 10) / 10}`
  })
  return { width, height, line: coords.join(' '), min, max, count: points.length }
})

const pnlClass = (value: number) => (value > 0 ? 'up-txt' : value < 0 ? 'down-txt' : '')

// 标的与权重是回测与样本外验证共用的同一份配置，抽出来避免两处各拼一份而悄悄漂移。
function legPayload() {
  return legs.value.map(leg => ({
    symbol: leg.symbol.trim(),
    weight: pctToWeight(Number(leg.weightPct)),
    // 空串表示跟随默认，契约里用 null 表达（服务端按「未指定」处理）。
    strategy: leg.strategy || null,
  }))
}

function buildBody(): PortfolioBacktestRequest {
  return {
    strategy: strategy.value,
    symbols: legPayload(),
    weight_mode: weightMode.value,
    rebalance: rebalance.value,
    limit: Number(limit.value),
    adjustment: 'raw',
    fast: Number(fast.value),
    slow: Number(slow.value),
    rsi_period: Number(rsiPeriod.value),
    oversold: String(oversold.value),
    overbought: String(overbought.value),
    ...COST_DEFAULTS,
  }
}

const paramsDrifted = computed(() => {
  if (!lastRun.value) return false
  return JSON.stringify(buildBody()) !== JSON.stringify(lastRun.value)
})

// 幂等键：优先用 Web Crypto，缺失时退化为 RFC 4122 v4 形状的随机串（仅测试/旧环境）。
function newRequestId(): string {
  const webCrypto = globalThis.crypto
  if (webCrypto && typeof webCrypto.randomUUID === 'function') return webCrypto.randomUUID()
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, char => {
    const random = (Math.random() * 16) | 0
    const value = char === 'x' ? random : (random & 0x3) | 0x8
    return value.toString(16)
  })
}

async function run() {
  if (loading.value) return
  error.value = ''
  savedHint.value = ''
  saveError.value = ''
  const invalid = paramsValid.value
  if (invalid) {
    error.value = invalid
    return
  }
  loading.value = true
  try {
    const body = buildBody()
    result.value = await runPortfolioBacktest(body)
    lastRun.value = body
  } catch (cause) {
    result.value = null
    lastRun.value = null
    // 组合回测的 422 是业务口径（混币种、样本不足、无共同交易日），
    // 服务端 message 才是有用信息，不能被表单式通用文案覆盖。
    error.value =
      cause instanceof ApiError
        ? `${cause.message}（${cause.code}；请求 ID：${cause.requestId}）`
        : errorMessage(cause)
  } finally {
    loading.value = false
  }
}

// 保存按「本次运行的口径」落库：请求体直接复用 lastRun，不再从表单现值重新拼。
async function save() {
  const run = lastRun.value
  if (!result.value || !run || saving.value) return
  saving.value = true
  saveError.value = ''
  savedHint.value = ''
  try {
    const saved = await savePortfolioObservation({
      ...run,
      request_id: newRequestId(),
      label: label.value.trim(),
      note: '',
    })
    savedHint.value = `已保存组合观察：${saved.legs
      .map(leg => `${leg.symbol} ${Math.round(Number(leg.weight) * 100)}%`)
      .join(' / ')}（${saved.from_date} → ${saved.to_date}）`
    emit('saved')
  } catch (cause) {
    saveError.value =
      cause instanceof ApiError
        ? `${cause.message}（${cause.code}；请求 ID：${cause.requestId}）`
        : errorMessage(cause)
  } finally {
    saving.value = false
  }
}

// ---------- 样本外验证 ----------
const splitPct = ref<number | null>(70)
const rankBy = ref<'total_return' | 'sharpe' | 'calmar'>('total_return')
const topN = ref<number | null>(5)
const fastList = ref('3,5,10,20')
const slowList = ref('20,30,60')
const rsiList = ref('7,14,21')
const oversoldList = ref('20,30')
const overboughtList = ref('70,80')
const gridLoading = ref(false)
const gridError = ref('')
const gridResult = ref<PortfolioGridResponse | null>(null)
// 与「保存为观察」同样的道理：结果对应的是上一次真正发出的请求，不是表单现值。
const lastGridBody = ref<PortfolioGridRequest | null>(null)

const MAX_COMBINATIONS = 120

const RANK_OPTIONS = [
  { label: '样本内总收益', value: 'total_return' },
  { label: '样本内夏普', value: 'sharpe' },
  { label: '样本内 Calmar（年化/回撤）', value: 'calmar' },
]

const VERDICT_LABELS: Record<string, string> = {
  positive: '样本外为正且跑赢等权基准',
  weaker: '样本外为正但跑输等权基准',
  negative: '样本外亏损',
}

// 逗号/空格分隔的整数列表；有任何一项不是整数就返回 null，由调用方给出提示。
function parseInts(raw: string): number[] | null {
  const parts = raw.split(/[,，\s]+/).filter(Boolean)
  if (!parts.length) return null
  const values = parts.map(Number)
  return values.every(value => Number.isInteger(value)) ? values : null
}

function gridBody(): PortfolioGridRequest | null {
  // 名字不能叫 fast/slow：外层已有同名的单值 ref，遮蔽后会取错值。
  const fastValues = parseInts(fastList.value)
  const slowValues = parseInts(slowList.value)
  const periodValues = parseInts(rsiList.value)
  const lowValues = parseInts(oversoldList.value)
  const highValues = parseInts(overboughtList.value)
  if (usedStrategies.value.includes('ma_cross') && (!fastValues || !slowValues)) return null
  if (usedStrategies.value.includes('rsi_reversal') && (!periodValues || !lowValues || !highValues))
    return null
  return {
    strategy: strategy.value,
    symbols: legPayload(),
    weight_mode: weightMode.value,
    rebalance: rebalance.value,
    limit: Number(limit.value),
    adjustment: 'raw',
    fast_values: fastValues ?? [Number(fast.value)],
    slow_values: slowValues ?? [Number(slow.value)],
    rsi_period_values: periodValues ?? [Number(rsiPeriod.value)],
    oversold_values: (lowValues ?? [Number(oversold.value)]).map(String),
    overbought_values: (highValues ?? [Number(overbought.value)]).map(String),
    split_ratio: (Number(splitPct.value ?? 70) / 100).toFixed(2),
    rank_by: rankBy.value,
    top_n: Number(topN.value ?? 5),
    ...COST_DEFAULTS,
  }
}

// 组合数按「实际用到的策略」相乘，与后端同一口径；超上限就本地拦住，不发注定 422 的请求。
const gridComboCount = computed(() => {
  const fast = parseInts(fastList.value)?.length ?? 0
  const slow = parseInts(slowList.value)?.length ?? 0
  const periods = parseInts(rsiList.value)?.length ?? 0
  const low = parseInts(oversoldList.value)?.length ?? 0
  const high = parseInts(overboughtList.value)?.length ?? 0
  let total = 1
  if (usedStrategies.value.includes('ma_cross')) total *= fast * slow
  if (usedStrategies.value.includes('rsi_reversal')) total *= periods * low * high
  return total
})

const gridTooLarge = computed(() => gridComboCount.value > MAX_COMBINATIONS)

const gridDrifted = computed(() => {
  if (!lastGridBody.value) return false
  return JSON.stringify(gridBody()) !== JSON.stringify(lastGridBody.value)
})

async function runGrid() {
  if (gridLoading.value) return
  gridError.value = ''
  const invalid = paramsValid.value
  if (invalid) {
    gridError.value = invalid
    return
  }
  const body = gridBody()
  if (!body) {
    gridError.value = '窗口候选需为逗号分隔的整数，例如 3,5,10,20'
    return
  }
  const pct = Number(splitPct.value ?? 0)
  if (!(pct > 40 && pct < 90)) {
    gridError.value = '样本内占比需在 40%–90% 之间'
    return
  }
  if (gridTooLarge.value) {
    gridError.value = `参数组合数 ${gridComboCount.value} 超过上限 ${MAX_COMBINATIONS}，请减少候选值`
    return
  }
  gridLoading.value = true
  try {
    gridResult.value = await runPortfolioGrid(body)
    lastGridBody.value = body
  } catch (cause) {
    gridResult.value = null
    lastGridBody.value = null
    gridError.value =
      cause instanceof ApiError
        ? `${cause.message}（${cause.code}；请求 ID：${cause.requestId}）`
        : errorMessage(cause)
  } finally {
    gridLoading.value = false
  }
}

function gridParamsText(params: PortfolioGridParams) {
  const parts: string[] = []
  if (params.fast != null && params.slow != null) parts.push(`MA ${params.fast}/${params.slow}`)
  if (params.rsi_period != null)
    parts.push(`RSI ${params.rsi_period}（${params.oversold}/${params.overbought}）`)
  return parts.join(' · ') || '—'
}

const verdictClass = (verdict: string) =>
  verdict === 'positive' ? 'up-txt' : verdict === 'negative' ? 'down-txt' : 'warn-txt'
</script>

<template>
  <section class="panel business-panel pb-card" data-testid="portfolio-backtest-panel">
    <header class="an-card-head">
      <div>
        <h2>组合回测（多标的 · 再平衡）</h2>
        <p class="an-sub">
          按目标权重分配资金、定期把漂移的权重拉回目标；信号为假的标的权重归零、资金回现金。
          每个标的可以单独选策略（A 跑均线、B 跑 RSI），但均线窗口与 RSI 参数仍是同一套。
          再平衡只在所有标的当日均可交易时发生，缺 Bar 不交易、估值沿用最后收盘。
          费率 0.03% · 滑点 0.05% · 初始资金 10 万
        </p>
      </div>
      <span class="tr-pill neutral">观察研究 · 不构成建议</span>
    </header>

    <div class="pb-legs">
      <div class="pb-leg-head tr-num">
        <span>标的</span>
        <span>目标权重 %</span>
        <span>策略</span>
        <span />
      </div>
      <div v-for="(leg, index) in legs" :key="index" class="pb-leg">
        <NInput
          v-model:value="leg.symbol"
          size="small"
          placeholder="CN:600519"
          :data-testid="`portfolio-symbol-${index}`"
        />
        <NInputNumber
          v-model:value="leg.weightPct"
          size="small"
          :min="0.01"
          :max="100"
          :step="1"
          :data-testid="`portfolio-weight-${index}`"
        />
        <NSelect
          v-model:value="leg.strategy"
          size="small"
          :options="LEG_STRATEGY_OPTIONS"
          :data-testid="`portfolio-leg-strategy-${index}`"
        />
        <NButton
          size="small"
          quaternary
          :disabled="legs.length <= 2"
          :data-testid="`portfolio-remove-${index}`"
          @click="removeLeg(index)"
        >
          <template #icon><NIcon :component="Trash2" /></template>
        </NButton>
      </div>
      <div class="pb-leg-foot">
        <NButton size="tiny" :disabled="legs.length >= MAX_LEGS" data-testid="portfolio-add" @click="addLeg">
          <template #icon><NIcon :component="Plus" /></template>
          添加标的（最多 {{ MAX_LEGS }} 个）
        </NButton>
        <span class="tr-num" :class="totalWeight > 100 ? 'down-txt' : ''">
          权重合计 {{ totalWeight }}%，其余 {{ Math.max(0, 100 - totalWeight) }}% 留作现金
        </span>
      </div>
      <p v-if="mixedStrategies" class="pb-hint" data-testid="portfolio-mixed-hint">
        本组合会同时用到 {{ usedStrategies.map(key => STRATEGY_SHORT[key]).join(' 与 ') }}：
        信号驱动模式下要等每个标的按各自策略预热完成才建仓。
      </p>
    </div>

    <div class="pb-form">
      <label class="pb-field">
        <span>默认策略</span>
        <NSelect v-model:value="strategy" size="small" :options="STRATEGY_OPTIONS" data-testid="portfolio-strategy" />
      </label>
      <label class="pb-field wide">
        <span>权重模式</span>
        <NSelect v-model:value="weightMode" size="small" :options="WEIGHT_MODE_OPTIONS" data-testid="portfolio-weight-mode" />
      </label>
      <label class="pb-field wide">
        <span>再平衡</span>
        <NSelect v-model:value="rebalance" size="small" :options="REBALANCE_OPTIONS" data-testid="portfolio-rebalance" />
      </label>
      <label class="pb-field narrow">
        <span>样本上限</span>
        <NInputNumber v-model:value="limit" :min="60" :max="640" :step="10" size="small" data-testid="portfolio-limit" />
      </label>
      <template v-if="usedStrategies.includes('ma_cross')">
        <label class="pb-field narrow">
          <span>快线</span>
          <NInputNumber v-model:value="fast" :min="2" :max="60" size="small" data-testid="portfolio-fast" />
        </label>
        <label class="pb-field narrow">
          <span>慢线</span>
          <NInputNumber v-model:value="slow" :min="3" :max="250" size="small" data-testid="portfolio-slow" />
        </label>
      </template>
      <template v-if="usedStrategies.includes('rsi_reversal')">
        <label class="pb-field narrow">
          <span>RSI 周期</span>
          <NInputNumber v-model:value="rsiPeriod" :min="2" :max="120" size="small" data-testid="portfolio-rsi-period" />
        </label>
        <label class="pb-field narrow">
          <span>超卖</span>
          <NInputNumber v-model:value="oversold" :min="1" :max="99" size="small" data-testid="portfolio-oversold" />
        </label>
        <label class="pb-field narrow">
          <span>超买</span>
          <NInputNumber v-model:value="overbought" :min="1" :max="99" size="small" data-testid="portfolio-overbought" />
        </label>
      </template>
      <NButton type="primary" size="small" :loading="loading" data-testid="portfolio-run" @click="run">
        <template #icon><NIcon :component="Play" /></template>
        运行组合回测
      </NButton>
    </div>

    <p v-if="paramsValid" class="pb-hint">{{ paramsValid }}</p>
    <p v-if="error" role="alert" class="an-error">组合回测失败：{{ error }}</p>

    <template v-if="result">
      <div class="pb-metrics">
        <div class="pb-metric">
          <span>组合总收益</span>
          <strong :class="pnlClass(totalReturn)">{{ result.metrics.total_return_pct }}%</strong>
        </div>
        <div class="pb-metric">
          <span>年化收益</span>
          <strong>
            {{ result.metrics.annualized_return_pct == null ? '—' : `${result.metrics.annualized_return_pct}%` }}
          </strong>
        </div>
        <div class="pb-metric">
          <span>最大回撤</span>
          <strong class="down-txt">-{{ result.metrics.max_drawdown_pct }}%</strong>
        </div>
        <div class="pb-metric">
          <span>夏普</span>
          <strong>{{ result.metrics.sharpe ?? '—' }}</strong>
        </div>
        <div class="pb-metric">
          <span>年化波动</span>
          <strong>{{ result.metrics.volatility_pct == null ? '—' : `${result.metrics.volatility_pct}%` }}</strong>
        </div>
        <div class="pb-metric">
          <span>换手率</span>
          <strong>{{ result.metrics.turnover_pct == null ? '—' : `${result.metrics.turnover_pct}%` }}</strong>
        </div>
      </div>

      <div class="pb-facts tr-num">
        <span>
          {{ result.start_date }} → {{ result.end_date }} · {{ result.trading_days }} 个交易日 ·
          {{ result.currency }}
        </span>
        <span>再平衡 {{ result.metrics.rebalance_count }} 次</span>
        <span>跳过 {{ result.metrics.skipped_rebalances }} 个周期</span>
        <span>平均现金占比 {{ result.metrics.cash_weight_avg_pct }}%</span>
        <span>期末权益 {{ decimalLabel(result.metrics.final_equity) }}</span>
      </div>

      <div class="pb-benchmark">
        <span>{{ result.benchmark.label }}</span>
        <strong :class="pnlClass(Number(result.benchmark.total_return_pct))">
          {{ result.benchmark.total_return_pct }}%
        </strong>
        <span class="tr-num">
          超额
          <b :class="pnlClass(Number(result.benchmark.excess_pct))">{{ result.benchmark.excess_pct }}%</b>
        </span>
      </div>

      <div class="pb-save">
        <NInput
          v-model:value="label"
          size="small"
          placeholder="观察名（可留空，默认用标的与再平衡频率）"
          maxlength="80"
          data-testid="portfolio-label"
        />
        <NButton size="small" :loading="saving" data-testid="portfolio-save" @click="save">
          <template #icon><NIcon :component="BookmarkPlus" /></template>
          保存为观察
        </NButton>
      </div>
      <p v-if="paramsDrifted" class="pb-hint">
        参数已改动，但保存的仍是上一次运行的口径；要按新参数存档请先重新运行回测。
      </p>
      <p v-if="saveError" role="alert" class="an-error">保存失败：{{ saveError }}</p>
      <p v-if="savedHint" class="pb-saved" data-testid="portfolio-saved">{{ savedHint }}</p>

      <div v-if="equityPath" class="pb-chart">
        <svg
          :viewBox="`0 0 ${equityPath.width} ${equityPath.height}`"
          class="pb-svg"
          role="img"
          aria-label="组合净值曲线"
        >
          <polyline
            :points="equityPath.line"
            fill="none"
            :stroke="totalReturn >= 0 ? '#d03050' : '#16804a'"
            stroke-width="2"
            stroke-linejoin="round"
            stroke-linecap="round"
          />
        </svg>
        <div class="pb-chart-foot tr-num">
          <span>低 {{ decimalLabel(equityPath.min.toFixed(2)) }}</span>
          <span>高 {{ decimalLabel(equityPath.max.toFixed(2)) }}</span>
          <span>{{ equityPath.count }} 个估值日</span>
        </div>
      </div>

      <div class="table-scroll">
        <table class="data-table pb-table">
          <thead>
            <tr>
              <th>标的</th>
              <th>策略</th>
              <th>目标权重</th>
              <th>贡献</th>
              <th>成交</th>
              <th>期末市值</th>
              <th>陈旧估值</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="asset in result.assets" :key="asset.symbol">
              <td>
                {{ asset.symbol }}
                <small>{{ asset.market }} · {{ asset.currency }} · {{ asset.bars }} 根</small>
              </td>
              <td>
                {{ STRATEGY_SHORT[asset.strategy] }}
                <small v-if="asset.strategy !== result.strategy">单独指定</small>
              </td>
              <td class="tr-num">{{ asset.target_weight_pct }}%</td>
              <td class="tr-num" :class="pnlClass(Number(asset.contribution_pct))">
                {{ asset.contribution_pct }}%
              </td>
              <td class="tr-num">{{ asset.trade_count }} 次</td>
              <td class="tr-num">{{ decimalLabel(asset.final_value) }}</td>
              <td class="tr-num">
                {{ asset.stale_days }} 天
                <small v-if="asset.max_stale_streak">最长连续 {{ asset.max_stale_streak }}</small>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <details class="tr-disclosure-fold">
        <summary>口径与限制（{{ result.warnings.length }} 条）</summary>
        <p>{{ result.lookahead_guard }}</p>
        <p v-for="warning in result.warnings" :key="warning">{{ warning }}</p>
      </details>
    </template>
    <p v-else class="an-empty">
      <NIcon :component="LineChart" size="16" />
      填入 2–8 个标的与目标权重后运行，即可看到组合净值、逐标的贡献与等权买入持有基准。组合回测只读历史日线，不改动账本与预警。
    </p>

    <details class="pb-grid" data-testid="portfolio-grid-section">
      <summary>样本外验证：切分历史，样本内选参、样本外检验</summary>
      <p class="pb-grid-note">
        用当前标的与权重，在样本内搜索参数、<strong>只按样本内指标排序</strong>，
        再把选出的前几组拿到没参与挑选的样本外段重跑。切点按各标的共同可交易日取，
        样本外资金从切点重新起算。再平衡频率与权重模式不参与寻优。
      </p>
      <div class="pb-form">
        <label class="pb-field narrow">
          <span>样本内占比 %</span>
          <NInputNumber
            v-model:value="splitPct"
            :min="45"
            :max="85"
            :step="5"
            size="small"
            data-testid="portfolio-grid-split"
          />
        </label>
        <label class="pb-field wide">
          <span>排序依据</span>
          <NSelect
            v-model:value="rankBy"
            size="small"
            :options="RANK_OPTIONS"
            data-testid="portfolio-grid-rank"
          />
        </label>
        <label class="pb-field narrow">
          <span>保留前 N</span>
          <NInputNumber
            v-model:value="topN"
            :min="1"
            :max="20"
            size="small"
            data-testid="portfolio-grid-topn"
          />
        </label>
        <template v-if="usedStrategies.includes('ma_cross')">
          <label class="pb-field">
            <span>快线候选</span>
            <NInput v-model:value="fastList" size="small" placeholder="3,5,10,20" data-testid="portfolio-grid-fast" />
          </label>
          <label class="pb-field">
            <span>慢线候选</span>
            <NInput v-model:value="slowList" size="small" placeholder="20,30,60" data-testid="portfolio-grid-slow" />
          </label>
        </template>
        <template v-if="usedStrategies.includes('rsi_reversal')">
          <label class="pb-field">
            <span>RSI 周期候选</span>
            <NInput v-model:value="rsiList" size="small" placeholder="7,14,21" data-testid="portfolio-grid-rsi" />
          </label>
          <label class="pb-field narrow">
            <span>超卖候选</span>
            <NInput v-model:value="oversoldList" size="small" data-testid="portfolio-grid-oversold" />
          </label>
          <label class="pb-field narrow">
            <span>超买候选</span>
            <NInput v-model:value="overboughtList" size="small" data-testid="portfolio-grid-overbought" />
          </label>
        </template>
        <NButton
          type="primary"
          size="small"
          :loading="gridLoading"
          :disabled="gridTooLarge"
          data-testid="portfolio-grid-run"
          @click="runGrid"
        >
          <template #icon><NIcon :component="ShieldCheck" /></template>
          运行样本外验证
        </NButton>
      </div>
      <p
        class="pb-hint"
        :class="gridTooLarge ? 'down-txt' : ''"
        data-testid="portfolio-grid-combos"
      >
        预计 {{ gridComboCount }} 组参数（上限 {{ MAX_COMBINATIONS
        }}{{ gridTooLarge ? '，请减少候选值' : '' }}）
      </p>

      <p v-if="gridError" role="alert" class="an-error">样本外验证失败：{{ gridError }}</p>

      <template v-if="gridResult">
        <div class="pb-facts tr-num">
          <span>
            样本内 {{ gridResult.split.in_sample_from }} → {{ gridResult.split.in_sample_to }}
            （{{ gridResult.split.in_sample_bars }} 天）
          </span>
          <span>
            样本外 {{ gridResult.split.out_sample_from }} → {{ gridResult.split.out_sample_to }}
            （{{ gridResult.split.out_sample_bars }} 天）
          </span>
          <span>评估 {{ gridResult.grid.evaluated }} 组 / 剔除 {{ gridResult.grid.rejected }} 组</span>
        </div>

        <div class="pb-benchmark">
          <span>{{ gridResult.benchmark.note }}</span>
          <span class="tr-num">样本内 <b>{{ gridResult.benchmark.in_sample_return_pct }}%</b></span>
          <span class="tr-num">样本外 <b>{{ gridResult.benchmark.out_sample_return_pct }}%</b></span>
        </div>

        <p
          class="pb-verdict"
          :class="verdictClass(gridResult.verdict)"
          data-testid="portfolio-grid-verdict"
        >
          最优参数 {{ gridParamsText(gridResult.best.params) }}：样本内
          {{ gridResult.best.in_sample.total_return_pct }}% → 样本外
          {{ gridResult.best.out_sample.total_return_pct }}% ·
          {{ VERDICT_LABELS[gridResult.verdict] }}
        </p>

        <p class="pb-grid-note tr-num" data-testid="portfolio-grid-contrib">
          样本外逐标的贡献：
          <span
            v-for="asset in gridResult.best_out_sample_assets"
            :key="asset.symbol"
            :class="pnlClass(Number(asset.contribution_pct))"
          >
            {{ asset.symbol }} {{ asset.contribution_pct }}%
          </span>
        </p>

        <div class="table-scroll">
          <table class="data-table pb-table">
            <thead>
              <tr>
                <th>排名</th>
                <th>参数</th>
                <th>样本内</th>
                <th>样本外</th>
                <th>衰减</th>
                <th>样本外超额</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in gridResult.candidates" :key="item.rank">
                <td class="tr-num">{{ item.rank }}</td>
                <td>{{ gridParamsText(item.params) }}</td>
                <td class="tr-num" :class="pnlClass(Number(item.in_sample.total_return_pct))">
                  {{ item.in_sample.total_return_pct }}%
                  <small>回撤 {{ item.in_sample.max_drawdown_pct }}%</small>
                </td>
                <td class="tr-num" :class="pnlClass(Number(item.out_sample.total_return_pct))">
                  {{ item.out_sample.total_return_pct }}%
                  <small>回撤 {{ item.out_sample.max_drawdown_pct }}%</small>
                </td>
                <td class="tr-num">{{ item.return_decay_pct }}%</td>
                <td class="tr-num" :class="pnlClass(Number(item.out_sample_excess_pct))">
                  {{ item.out_sample_excess_pct }}%
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <p v-if="gridDrifted" class="pb-hint">
          配置已改动，下方结果对应上一次验证的配置；要按新配置验证请重新运行。
        </p>

        <details class="tr-disclosure-fold">
          <summary>样本外口径与限制（{{ gridResult.warnings.length }} 条）</summary>
          <p v-for="warning in gridResult.warnings" :key="warning">{{ warning }}</p>
        </details>
      </template>
    </details>
  </section>
</template>

<style scoped>
.pb-card { display: grid; gap: 14px; align-content: start; }
.pb-legs { display: grid; gap: 8px; }
.pb-leg-head,
.pb-leg { display: grid; grid-template-columns: minmax(0, 1fr) 110px 130px 40px; gap: 8px; align-items: center; }
.pb-leg-head { font-size: 12px; color: var(--tr-text-secondary); }
.pb-leg-foot { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; font-size: 12px; color: var(--tr-text-secondary); }
.pb-form { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 10px; }
.pb-field { display: grid; gap: 4px; font-size: 12px; color: var(--tr-text-secondary); min-width: 130px; }
.pb-field.wide { min-width: 200px; }
.pb-field.narrow { min-width: 92px; width: 92px; }
.pb-hint { font-size: 12px; color: var(--tr-warn); }
.pb-metrics { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 12px; }
.pb-metric { padding: 12px 14px; border-radius: 10px; background: var(--tr-surface-soft); border: 1px solid var(--tr-border); display: grid; gap: 6px; }
.pb-metric span { font-size: 12px; color: var(--tr-text-secondary); }
.pb-metric strong { font-size: 18px; font-weight: 700; color: var(--tr-text); }
.up-txt { color: var(--tr-up) !important; }
.down-txt { color: var(--tr-down) !important; }
.pb-facts { display: flex; flex-wrap: wrap; gap: 6px 16px; font-size: 12px; color: var(--tr-text-secondary); }
.pb-benchmark { display: flex; flex-wrap: wrap; align-items: baseline; gap: 10px; font-size: 13px; color: var(--tr-text-secondary); }
.pb-benchmark strong { font-size: 16px; }
.pb-save { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.pb-save > :first-child { flex: 1 1 220px; min-width: 180px; }
.pb-saved { font-size: 12px; color: var(--tr-ok, var(--tr-text-secondary)); }
.pb-chart { display: grid; gap: 8px; }
.pb-svg { width: 100%; height: auto; max-height: 170px; background: var(--tr-surface-soft); border: 1px solid var(--tr-border); border-radius: 10px; }
.pb-chart-foot { display: flex; justify-content: space-between; gap: 10px; font-size: 12px; color: var(--tr-text-secondary); }
.pb-table small { display: block; font-size: 11px; color: var(--tr-text-muted); }
.pb-grid { display: grid; gap: 10px; padding: 12px 14px; border-radius: 10px; border: 1px dashed var(--tr-border); }
.pb-grid > summary { cursor: pointer; font-size: 13px; font-weight: 600; color: var(--tr-text); }
.pb-grid-note { font-size: 12px; color: var(--tr-text-secondary); display: flex; flex-wrap: wrap; gap: 8px; }
.pb-verdict { font-size: 13px; font-weight: 600; }
.warn-txt { color: var(--tr-warn) !important; }
@media (max-width: 1100px) {
  .pb-metrics { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@media (max-width: 900px) {
  .pb-metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 640px) {
  .pb-metrics { grid-template-columns: 1fr; }
  .pb-field, .pb-field.narrow, .pb-field.wide { width: 100%; min-width: 0; }
  .pb-leg-head { display: none; }
  .pb-leg { grid-template-columns: 1fr; }
}
</style>
