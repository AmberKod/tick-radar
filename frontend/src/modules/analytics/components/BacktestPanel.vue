<script setup lang="ts">
import { computed, ref } from 'vue'
import { NButton, NIcon, NInput, NInputNumber, NSelect } from 'naive-ui'
import { Play, LineChart, BookmarkPlus } from 'lucide-vue-next'
import { runBacktest, saveObservation, type BacktestResponse } from '../api'
import { decimalLabel } from '../../portfolio/composables/format'
import { ApiError, errorMessage } from '../../../shared/api/client'

// 与后端默认值保持一致；请求契约要求显式传，避免前后端默认值悄悄漂移。
const COST_DEFAULTS = { fee_rate: '0.0003', slippage_rate: '0.0005', initial_cash: '100000' }

type StrategyKey = 'ma_cross' | 'rsi_reversal'

const STRATEGY_OPTIONS: { label: string; value: StrategyKey }[] = [
  { label: '快慢均线交叉', value: 'ma_cross' },
  { label: 'RSI 超卖反转', value: 'rsi_reversal' },
]

const STRATEGY_HINTS: Record<StrategyKey, string> = {
  ma_cross: '快线在慢线上方持有、跌破清仓；信号取 t 收盘、成交在 t+1 开盘。',
  rsi_reversal: 'RSI 跌破超卖后买入、升破超买后卖出；区间内维持原状态，不反复抖动。',
}

const emit = defineEmits<{ saved: [] }>()

const strategy = ref<StrategyKey>('ma_cross')
const symbol = ref('CN:600519')
const limit = ref<number | null>(250)
const fast = ref<number | null>(5)
const slow = ref<number | null>(20)
const rsiPeriod = ref<number | null>(14)
const oversold = ref<number | null>(30)
const overbought = ref<number | null>(70)
const loading = ref(false)
const error = ref('')
const result = ref<BacktestResponse | null>(null)
const label = ref('')
const saving = ref(false)
const saveError = ref('')
const savedHint = ref('')

type RunSnapshot = {
  strategy: StrategyKey
  symbol: string
  limit: number
  fast: number
  slow: number
  rsi_period: number
  oversold: number
  overbought: number
  adjustment: 'raw' | 'qfq' | 'hfq'
}

// 保存的必须是「屏幕上这份结果」的口径，所以记下本次运行真正发出的参数，
// 而不是保存时表单里的现值（否则改完参数没重跑，会把旧结果按新参数存进去）。
const lastRun = ref<RunSnapshot | null>(null)

const paramsDrifted = computed(() => {
  const run = lastRun.value
  if (!run) return false
  return (
    run.strategy !== strategy.value ||
    run.symbol !== symbol.value.trim() ||
    run.limit !== limit.value ||
    run.fast !== fast.value ||
    run.slow !== slow.value ||
    run.rsi_period !== rsiPeriod.value ||
    run.oversold !== oversold.value ||
    run.overbought !== overbought.value
  )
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

const paramsValid = computed(() => {
  const l = limit.value
  if (l == null || !Number.isInteger(l)) return '样本上限必须填写整数'
  if (l < 60 || l > 640) return '样本上限需在 60–640 之间'
  if (strategy.value === 'ma_cross') {
    const f = fast.value
    const s = slow.value
    if (f == null || s == null) return '均线窗口必须填写'
    if (!Number.isInteger(f) || !Number.isInteger(s)) return '均线窗口必须是整数'
    if (f < 2 || s < 3) return '快线至少 2 根、慢线至少 3 根'
    if (f >= s) return '快线窗口必须小于慢线窗口'
    if (s + 2 > l) return '样本上限必须大于慢线窗口 + 2'
    return ''
  }
  const period = rsiPeriod.value
  const low = oversold.value
  const high = overbought.value
  if (period == null || low == null || high == null) return 'RSI 周期与阈值必须填写'
  if (!Number.isInteger(period)) return 'RSI 周期必须是整数'
  if (period < 2 || period > 120) return 'RSI 周期需在 2–120 之间'
  if (low <= 0 || high >= 100) return 'RSI 阈值需在 0–100 之间'
  if (low >= high) return '超卖阈值必须小于超买阈值'
  if (period + 2 > l) return '样本上限必须大于 RSI 周期 + 2'
  return ''
})

const totalReturn = computed(() => Number(result.value?.metrics.total_return_pct ?? 0))
const equityPath = computed(() => {
  const points = (result.value?.equity || []).map(item => Number(item.equity))
  if (points.length < 2) return null
  const width = 640, height = 150, padX = 12, padY = 14
  const min = Math.min(...points), max = Math.max(...points)
  const span = max - min || 1
  const coords = points.map((value, index) => {
    const x = padX + (index / (points.length - 1)) * (width - padX * 2)
    const y = height - padY - ((value - min) / span) * (height - padY * 2)
    return `${Math.round(x * 10) / 10},${Math.round(y * 10) / 10}`
  })
  return { width, height, line: coords.join(' '), min, max, count: points.length }
})
const recentTrades = computed(() => (result.value?.trades || []).slice(-8).reverse())

const pnlClass = (value: number) => (value > 0 ? 'up-txt' : value < 0 ? 'down-txt' : '')
const strategyLabel = (key: StrategyKey) =>
  STRATEGY_OPTIONS.find(option => option.value === key)?.label ?? key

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
    const request = {
      strategy: strategy.value,
      symbol: symbol.value.trim(),
      limit: Number(limit.value),
      adjustment: 'raw' as const,
      fast: Number(fast.value),
      slow: Number(slow.value),
      rsi_period: Number(rsiPeriod.value),
      oversold: String(oversold.value),
      overbought: String(overbought.value),
      ...COST_DEFAULTS,
    }
    result.value = await runBacktest(request)
    lastRun.value = {
      strategy: request.strategy,
      symbol: request.symbol,
      limit: request.limit,
      fast: request.fast,
      slow: request.slow,
      rsi_period: request.rsi_period,
      oversold: Number(oversold.value),
      overbought: Number(overbought.value),
      adjustment: request.adjustment,
    }
  } catch (cause) {
    result.value = null
    // 回测的 422 是业务口径（样本不足/参数不合法），服务端 message 才是有用信息，
    // 不能用表单式的通用 422 文案覆盖掉。
    error.value =
      cause instanceof ApiError
        ? `${cause.message}（${cause.code}；请求 ID：${cause.requestId}）`
        : errorMessage(cause)
  } finally {
    loading.value = false
  }
}

// 保存按「本次运行的口径」重跑一次再落库；表单现值即使被改乱也不影响已跑出的结果。
async function save() {
  const run = lastRun.value
  if (!result.value || !run || saving.value) return
  saving.value = true
  saveError.value = ''
  savedHint.value = ''
  try {
    const saved = await saveObservation({
      request_id: newRequestId(),
      strategy: run.strategy,
      symbol: run.symbol,
      limit: run.limit,
      adjustment: run.adjustment,
      fast: run.fast,
      slow: run.slow,
      rsi_period: run.rsi_period,
      oversold: String(run.oversold),
      overbought: String(run.overbought),
      ...COST_DEFAULTS,
      label: label.value.trim(),
      note: '',
    })
    const descriptor =
      saved.strategy === 'rsi_reversal'
        ? `RSI(${saved.params.rsi_period}) ${saved.params.oversold}/${saved.params.overbought}`
        : `${saved.params.fast}/${saved.params.slow} 均线`
    savedHint.value = `已保存观察：${saved.symbol} · ${descriptor}（${saved.from_date} → ${saved.to_date}）`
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
</script>

<template>
  <section class="panel business-panel bt-card" data-testid="backtest-panel">
    <header class="an-card-head">
      <div>
        <h2>历史回测（多策略）</h2>
        <p class="an-sub">{{ STRATEGY_HINTS[strategy] }} 已计滑点与手续费；只做多、全仓。A 股按 100 股整手与涨跌停（开盘价判定）成交，港股/美股按 1 股。费率 0.03% · 滑点 0.05% · 初始资金 10 万</p>
      </div>
      <span class="tr-pill neutral">观察研究 · 不构成建议</span>
    </header>

    <div class="bt-form">
      <label class="bt-field">
        <span>策略</span>
        <NSelect
          v-model:value="strategy"
          size="small"
          :options="STRATEGY_OPTIONS"
          data-testid="backtest-strategy"
        />
      </label>
      <label class="bt-field">
        <span>标的</span>
        <NInput v-model:value="symbol" placeholder="CN:600519" data-testid="backtest-symbol" />
      </label>
      <label class="bt-field narrow">
        <span>样本上限</span>
        <NInputNumber v-model:value="limit" :min="60" :max="640" :step="10" data-testid="backtest-limit" />
      </label>
      <template v-if="strategy === 'ma_cross'">
        <label class="bt-field narrow">
          <span>快线</span>
          <NInputNumber v-model:value="fast" :min="2" :max="60" data-testid="backtest-fast" />
        </label>
        <label class="bt-field narrow">
          <span>慢线</span>
          <NInputNumber v-model:value="slow" :min="3" :max="250" data-testid="backtest-slow" />
        </label>
      </template>
      <template v-else>
        <label class="bt-field narrow">
          <span>RSI 周期</span>
          <NInputNumber v-model:value="rsiPeriod" :min="2" :max="120" data-testid="backtest-rsi-period" />
        </label>
        <label class="bt-field narrow">
          <span>超卖</span>
          <NInputNumber v-model:value="oversold" :min="1" :max="99" data-testid="backtest-oversold" />
        </label>
        <label class="bt-field narrow">
          <span>超买</span>
          <NInputNumber v-model:value="overbought" :min="1" :max="99" data-testid="backtest-overbought" />
        </label>
      </template>
      <NButton type="primary" size="small" :loading="loading" data-testid="backtest-run" @click="run">
        <template #icon><NIcon :component="Play" /></template>
        运行回测
      </NButton>
    </div>

    <p v-if="paramsValid" class="bt-hint">{{ paramsValid }}</p>
    <p v-if="error" role="alert" class="an-error">回测失败：{{ error }}</p>

    <template v-if="result">
      <div class="bt-metrics">
        <div class="bt-metric">
          <span>总收益</span>
          <strong :class="pnlClass(totalReturn)">{{ result.metrics.total_return_pct }}%</strong>
        </div>
        <div class="bt-metric">
          <span>年化收益</span>
          <strong>{{ result.metrics.annualized_return_pct == null ? '—' : `${result.metrics.annualized_return_pct}%` }}</strong>
        </div>
        <div class="bt-metric">
          <span>最大回撤</span>
          <strong class="down-txt">-{{ result.metrics.max_drawdown_pct }}%</strong>
        </div>
        <div class="bt-metric">
          <span>夏普</span>
          <strong>{{ result.metrics.sharpe ?? '—' }}</strong>
        </div>
      </div>

      <div class="bt-facts tr-num">
        <span>{{ result.symbol }} · {{ strategyLabel(result.strategy) }} · {{ result.adjustment }} · {{ result.bars_used }} 根（{{ result.from_date }} → {{ result.to_date }}）</span>
        <span>交易 {{ result.metrics.trade_count }} 次</span>
        <span>胜率 {{ result.metrics.win_rate_pct == null ? '—' : `${result.metrics.win_rate_pct}%` }}</span>
        <span>持仓占比 {{ result.metrics.exposure_pct }}%</span>
        <span>期末权益 {{ decimalLabel(result.metrics.final_equity) }}</span>
      </div>

      <div class="bt-save">
        <NInput
          v-model:value="label"
          size="small"
          placeholder="观察名（可留空，默认用标的与均线窗口）"
          maxlength="80"
          data-testid="backtest-label"
        />
        <NButton size="small" :loading="saving" data-testid="backtest-save" @click="save">
          <template #icon><NIcon :component="BookmarkPlus" /></template>
          保存为观察
        </NButton>
      </div>
      <p v-if="paramsDrifted" class="bt-hint">
        参数已改动，但保存的仍是上一次运行的口径；要按新参数存档请先重新运行回测。
      </p>
      <p v-if="saveError" role="alert" class="an-error">保存失败：{{ saveError }}</p>
      <p v-if="savedHint" class="bt-saved" data-testid="backtest-saved">{{ savedHint }}</p>

      <div v-if="equityPath" class="bt-chart">
        <svg :viewBox="`0 0 ${equityPath.width} ${equityPath.height}`" class="bt-svg" role="img" aria-label="回测净值曲线">
          <polyline
            :points="equityPath.line"
            fill="none"
            :stroke="totalReturn >= 0 ? '#d03050' : '#16804a'"
            stroke-width="2"
            stroke-linejoin="round"
            stroke-linecap="round"
          />
        </svg>
        <div class="bt-chart-foot tr-num">
          <span>低 {{ decimalLabel(equityPath.min.toFixed(2)) }}</span>
          <span>高 {{ decimalLabel(equityPath.max.toFixed(2)) }}</span>
          <span>{{ equityPath.count }} 个交易日</span>
        </div>
      </div>

      <div v-if="recentTrades.length" class="table-scroll">
        <table class="data-table bt-table">
          <thead>
            <tr><th>入场</th><th>出场</th><th>持有</th><th>收益</th></tr>
          </thead>
          <tbody>
            <tr v-for="trade in recentTrades" :key="`${trade.entry_date}-${trade.exit_date}`">
              <td>{{ trade.entry_date }}<small>{{ decimalLabel(trade.entry_price) }}</small></td>
              <td>{{ trade.exit_date }}<small>{{ decimalLabel(trade.exit_price) }}</small></td>
              <td>{{ trade.holding_bars }} 根</td>
              <td class="tr-num" :class="pnlClass(Number(trade.return_pct))">{{ trade.return_pct }}%</td>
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
      选择标的与均线窗口后运行，即可看到净值曲线、回撤与逐笔交易。回测只读历史日线，不改动账本与预警。
    </p>
  </section>
</template>

<style scoped>
.bt-card { display: grid; gap: 14px; align-content: start; }
.bt-form { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 10px; }
.bt-field { display: grid; gap: 4px; font-size: 12px; color: var(--tr-text-secondary); min-width: 150px; }
.bt-field.narrow { min-width: 92px; width: 92px; }
.bt-hint { font-size: 12px; color: var(--tr-warn); }
.bt-metrics { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
.bt-metric { padding: 12px 14px; border-radius: 10px; background: var(--tr-surface-soft); border: 1px solid var(--tr-border); display: grid; gap: 6px; }
.bt-metric span { font-size: 12px; color: var(--tr-text-secondary); }
.bt-metric strong { font-size: 19px; font-weight: 700; color: var(--tr-text); }
.up-txt { color: var(--tr-up) !important; }
.down-txt { color: var(--tr-down) !important; }
.bt-facts { display: flex; flex-wrap: wrap; gap: 6px 16px; font-size: 12px; color: var(--tr-text-secondary); }
.bt-save { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.bt-save > :first-child { flex: 1 1 220px; min-width: 180px; }
.bt-saved { font-size: 12px; color: var(--tr-ok, var(--tr-text-secondary)); }
.bt-chart { display: grid; gap: 8px; }
.bt-svg { width: 100%; height: auto; max-height: 170px; background: var(--tr-surface-soft); border: 1px solid var(--tr-border); border-radius: 10px; }
.bt-chart-foot { display: flex; justify-content: space-between; gap: 10px; font-size: 12px; color: var(--tr-text-secondary); }
.bt-table small { display: block; font-size: 11px; color: var(--tr-text-muted); }
@media (max-width: 900px) {
  .bt-metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 640px) {
  .bt-metrics { grid-template-columns: 1fr; }
  .bt-field, .bt-field.narrow { width: 100%; min-width: 0; }
}
</style>
