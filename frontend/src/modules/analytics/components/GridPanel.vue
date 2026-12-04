<script setup lang="ts">
import { computed, ref } from 'vue'
import { NButton, NIcon, NInput, NInputNumber, NSelect } from 'naive-ui'
import { Grid3x3, Play, FlaskConical } from 'lucide-vue-next'
import { runBacktestGrid, type BacktestGridResponse, type GridCandidate } from '../api'
import { decimalLabel } from '../../portfolio/composables/format'
import { ApiError, errorMessage } from '../../../shared/api/client'

const COST_DEFAULTS = { fee_rate: '0.0003', slippage_rate: '0.0005', initial_cash: '100000' }
const MAX_COMBINATIONS = 120

type StrategyKey = 'ma_cross' | 'rsi_reversal'

const STRATEGY_OPTIONS: { label: string; value: StrategyKey }[] = [
  { label: '快慢均线交叉', value: 'ma_cross' },
  { label: 'RSI 超卖反转', value: 'rsi_reversal' },
]

const RANK_OPTIONS: { label: string; value: 'total_return' | 'sharpe' | 'calmar' }[] = [
  { label: '样本内总收益', value: 'total_return' },
  { label: '样本内夏普', value: 'sharpe' },
  { label: '样本内卡玛（年化/回撤）', value: 'calmar' },
]

const VERDICT_META: Record<string, { cls: string; text: string; hint: string }> = {
  positive: {
    cls: 'brand',
    text: '样本外为正',
    hint: '最优参数在样本外取得正收益，但单次切分不足以证明稳健。',
  },
  weaker: {
    cls: 'warn',
    text: '跑输买入持有',
    hint: '样本外虽为正，但没有跑赢同期买入持有，择时未创造超额收益。',
  },
  negative: {
    cls: 'up',
    text: '样本外亏损',
    hint: '样本内排名没有延续到样本外，这是典型的过拟合信号。',
  },
}

const strategy = ref<StrategyKey>('ma_cross')
const symbol = ref('CN:600519')
const limit = ref<number | null>(400)
const splitPct = ref<number | null>(70)
const rankBy = ref<'total_return' | 'sharpe' | 'calmar'>('total_return')
const fastText = ref('3,5,10,20')
const slowText = ref('20,30,60')
const periodText = ref('7,14,21')
const oversoldText = ref('20,30')
const overboughtText = ref('70,80')
const loading = ref(false)
const error = ref('')
const result = ref<BacktestGridResponse | null>(null)

/** 逗号/空格分隔的整数列表；返回 null 表示「有无法解析的项」，空数组表示「没填」。 */
function parseNumbers(text: string): number[] | null {
  const parts = text.split(/[,，\s]+/).filter(Boolean)
  if (!parts.length) return []
  const values = parts.map(part => Number(part))
  if (values.some(value => !Number.isFinite(value))) return null
  return Array.from(new Set(values))
}

const fastValues = computed(() => parseNumbers(fastText.value))
const slowValues = computed(() => parseNumbers(slowText.value))
const periodValues = computed(() => parseNumbers(periodText.value))
const oversoldValues = computed(() => parseNumbers(oversoldText.value))
const overboughtValues = computed(() => parseNumbers(overboughtText.value))

function outOfRange(values: number[], low: number, high: number): boolean {
  return values.some(value => value < low || value > high)
}

const combinations = computed(() => {
  if (strategy.value === 'ma_cross') {
    const fast = fastValues.value
    const slow = slowValues.value
    if (!fast || !slow) return null
    return fast.length * slow.length
  }
  const period = periodValues.value
  const low = oversoldValues.value
  const high = overboughtValues.value
  if (!period || !low || !high) return null
  return period.length * low.length * high.length
})

const formError = computed(() => {
  const l = limit.value
  if (l == null || !Number.isInteger(l)) return '样本上限必须填写整数'
  if (l < 120 || l > 640) return '网格寻优的样本上限需在 120–640 之间（要切得出样本外段）'
  const pct = splitPct.value
  if (pct == null || !Number.isFinite(pct)) return '样本内占比必须填写'
  if (pct <= 40 || pct >= 90) return '样本内占比需在 41%–89% 之间'

  if (strategy.value === 'ma_cross') {
    const fast = fastValues.value
    const slow = slowValues.value
    if (fast === null || slow === null) return '均线取值必须是逗号分隔的数字'
    if (!fast.length || !slow.length) return '快线与慢线至少各填一个取值'
    if (fast.length > 20 || slow.length > 20) return '每个参数最多 20 个取值'
    if (outOfRange(fast, 2, 60)) return '快线取值需在 2–60 之间'
    if (outOfRange(slow, 3, 250)) return '慢线取值需在 3–250 之间'
    if (!fast.some(f => slow.some(s => f < s))) return '网格里没有任何「快线 < 慢线」的组合'
  } else {
    const period = periodValues.value
    const low = oversoldValues.value
    const high = overboughtValues.value
    if (period === null || low === null || high === null) return 'RSI 取值必须是逗号分隔的数字'
    if (!period.length || !low.length || !high.length) return 'RSI 周期与阈值至少各填一个取值'
    if (period.length > 20 || low.length > 20 || high.length > 20) return '每个参数最多 20 个取值'
    if (outOfRange(period, 2, 120)) return 'RSI 周期需在 2–120 之间'
    if (outOfRange(low, 1, 99) || outOfRange(high, 1, 99)) return 'RSI 阈值需在 1–99 之间'
    if (!low.some(lo => high.some(hi => lo < hi))) return '网格里没有任何「超卖 < 超买」的组合'
  }
  const total = combinations.value
  if (total != null && total > MAX_COMBINATIONS) {
    return `参数组合数 ${total} 超过上限 ${MAX_COMBINATIONS}，请减少取值`
  }
  return ''
})

const verdict = computed(() => (result.value ? VERDICT_META[result.value.verdict] : null))
const best = computed(() => result.value?.best ?? null)

function paramsLabel(candidate: GridCandidate): string {
  const params = candidate.params
  if (params.strategy === 'rsi_reversal') {
    return `RSI(${params.rsi_period}) ${params.oversold}/${params.overbought}`
  }
  return `${params.fast}/${params.slow} 均线`
}

const pnlClass = (value: string | number) => {
  const num = Number(value)
  if (!Number.isFinite(num) || num === 0) return ''
  return num > 0 ? 'up-txt' : 'down-txt'
}

async function run() {
  if (loading.value) return
  error.value = ''
  const invalid = formError.value
  if (invalid) {
    error.value = invalid
    return
  }
  loading.value = true
  try {
    result.value = await runBacktestGrid({
      strategy: strategy.value,
      symbol: symbol.value.trim(),
      limit: Number(limit.value),
      adjustment: 'raw',
      fast_values: strategy.value === 'ma_cross' ? (fastValues.value ?? []) : [5],
      slow_values: strategy.value === 'ma_cross' ? (slowValues.value ?? []) : [20],
      rsi_period_values: strategy.value === 'rsi_reversal' ? (periodValues.value ?? []) : [14],
      oversold_values: strategy.value === 'rsi_reversal'
        ? (oversoldValues.value ?? []).map(String)
        : ['30'],
      overbought_values: strategy.value === 'rsi_reversal'
        ? (overboughtValues.value ?? []).map(String)
        : ['70'],
      split_ratio: String((splitPct.value ?? 70) / 100),
      rank_by: rankBy.value,
      top_n: 10,
      ...COST_DEFAULTS,
    })
  } catch (cause) {
    result.value = null
    // 网格的 422 是业务口径（样本不足、组合超限），服务端 message 才是有用信息。
    error.value =
      cause instanceof ApiError
        ? `${cause.message}（${cause.code}；请求 ID：${cause.requestId}）`
        : errorMessage(cause)
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <section class="panel business-panel gd-card" data-testid="grid-panel">
    <header class="an-card-head">
      <div>
        <h2>参数网格寻优与样本外验证</h2>
        <p class="an-sub">
          先用样本内数据选参数、再拿样本外数据检验；排序只看样本内指标，样本外只做检验。
          一次请求只取一次历史日线，不落库、不改账本。
        </p>
      </div>
      <span class="tr-pill neutral">观察研究 · 不构成建议</span>
    </header>

    <div class="gd-form">
      <label class="gd-field">
        <span>策略</span>
        <NSelect v-model:value="strategy" size="small" :options="STRATEGY_OPTIONS" data-testid="grid-strategy" />
      </label>
      <label class="gd-field">
        <span>标的</span>
        <NInput v-model:value="symbol" placeholder="CN:600519" data-testid="grid-symbol" />
      </label>
      <label class="gd-field narrow">
        <span>样本上限</span>
        <NInputNumber v-model:value="limit" :min="120" :max="640" :step="20" data-testid="grid-limit" />
      </label>
      <label class="gd-field narrow">
        <span>样本内占比 %</span>
        <NInputNumber v-model:value="splitPct" :min="41" :max="89" :step="5" data-testid="grid-split" />
      </label>
      <label class="gd-field wide">
        <span>排序依据（仅样本内）</span>
        <NSelect v-model:value="rankBy" size="small" :options="RANK_OPTIONS" data-testid="grid-rank" />
      </label>
    </div>

    <div class="gd-form">
      <template v-if="strategy === 'ma_cross'">
        <label class="gd-field wide">
          <span>快线取值（逗号分隔）</span>
          <NInput v-model:value="fastText" placeholder="3,5,10,20" data-testid="grid-fast" />
        </label>
        <label class="gd-field wide">
          <span>慢线取值（逗号分隔）</span>
          <NInput v-model:value="slowText" placeholder="20,30,60" data-testid="grid-slow" />
        </label>
      </template>
      <template v-else>
        <label class="gd-field">
          <span>RSI 周期</span>
          <NInput v-model:value="periodText" placeholder="7,14,21" data-testid="grid-period" />
        </label>
        <label class="gd-field narrow">
          <span>超卖取值</span>
          <NInput v-model:value="oversoldText" placeholder="20,30" data-testid="grid-oversold" />
        </label>
        <label class="gd-field narrow">
          <span>超买取值</span>
          <NInput v-model:value="overboughtText" placeholder="70,80" data-testid="grid-overbought" />
        </label>
      </template>
      <NButton type="primary" size="small" :loading="loading" data-testid="grid-run" @click="run">
        <template #icon><NIcon :component="Play" /></template>
        运行网格
      </NButton>
    </div>

    <p class="an-sub">
      当前网格：{{ combinations == null ? '待填写' : `${combinations} 组组合（上限 ${MAX_COMBINATIONS}）` }}
      · 排名取样本内前 10 名进入样本外检验
    </p>
    <p v-if="formError" class="gd-hint">{{ formError }}</p>
    <p v-if="error" role="alert" class="an-error">网格寻优失败：{{ error }}</p>

    <template v-if="result && best && verdict">
      <div class="gd-verdict" :class="`is-${result.verdict}`" data-testid="grid-verdict">
        <div class="gd-verdict-head">
          <span class="tr-pill" :class="verdict.cls">{{ verdict.text }}</span>
          <strong class="tr-num">{{ paramsLabel(best) }}</strong>
          <span class="an-sub">{{ result.symbol }} · {{ result.adjustment }} · {{ result.data_source }}</span>
        </div>
        <p>{{ verdict.hint }}</p>
      </div>

      <div class="gd-split tr-num">
        <span>
          样本内 {{ result.split.in_sample_bars }} 根（{{ result.split.in_sample_from }} → {{ result.split.in_sample_to }}）
        </span>
        <span>
          样本外 {{ result.split.out_sample_bars }} 根（{{ result.split.out_sample_from }} → {{ result.split.out_sample_to }}）
        </span>
        <span>样本内占比 {{ result.split.ratio_pct }}%</span>
        <span>评估 {{ result.grid.evaluated }}/{{ result.grid.combinations }} 组 · 剔除 {{ result.grid.rejected }}</span>
      </div>

      <div class="gd-compare">
        <article class="gd-col">
          <h3>样本内（用于选参）</h3>
          <div class="gd-metrics">
            <div><span>总收益</span><strong :class="pnlClass(best.in_sample.total_return_pct)">{{ best.in_sample.total_return_pct }}%</strong></div>
            <div><span>年化</span><strong>{{ best.in_sample.annualized_return_pct == null ? '—' : `${best.in_sample.annualized_return_pct}%` }}</strong></div>
            <div><span>最大回撤</span><strong class="down-txt">-{{ best.in_sample.max_drawdown_pct }}%</strong></div>
            <div><span>夏普</span><strong>{{ best.in_sample.sharpe ?? '—' }}</strong></div>
            <div><span>成交</span><strong>{{ best.in_sample.trade_count }} 次</strong></div>
            <div><span>期末权益</span><strong>{{ decimalLabel(best.in_sample.final_equity) }}</strong></div>
          </div>
        </article>
        <article class="gd-col is-out">
          <h3>样本外（只做检验）</h3>
          <div class="gd-metrics">
            <div><span>总收益</span><strong :class="pnlClass(best.out_sample.total_return_pct)">{{ best.out_sample.total_return_pct }}%</strong></div>
            <div><span>年化</span><strong>{{ best.out_sample.annualized_return_pct == null ? '—' : `${best.out_sample.annualized_return_pct}%` }}</strong></div>
            <div><span>最大回撤</span><strong class="down-txt">-{{ best.out_sample.max_drawdown_pct }}%</strong></div>
            <div><span>夏普</span><strong>{{ best.out_sample.sharpe ?? '—' }}</strong></div>
            <div><span>成交</span><strong>{{ best.out_sample.trade_count }} 次</strong></div>
            <div><span>期末权益</span><strong>{{ decimalLabel(best.out_sample.final_equity) }}</strong></div>
          </div>
        </article>
      </div>

      <div class="gd-bench tr-num">
        <span>
          衰减（样本内 − 样本外，正数=样本外更差）
          <strong>{{ best.return_decay_pct }}%</strong>
        </span>
        <span>样本外超额（相对买入持有）<strong :class="pnlClass(best.out_sample_excess_pct)">{{ best.out_sample_excess_pct }}%</strong></span>
        <span>买入持有：样本内 {{ result.benchmark.in_sample_return_pct }}% · 样本外 {{ result.benchmark.out_sample_return_pct }}%</span>
      </div>

      <div class="table-scroll">
        <table class="data-table gd-table">
          <thead>
            <tr>
              <th>#</th>
              <th>参数</th>
              <th>样本内收益</th>
              <th>样本外收益</th>
              <th>衰减（正=更差）</th>
              <th>样本外超额</th>
              <th>样本外成交</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in result.candidates" :key="item.rank" :class="{ 'is-best': item.rank === 1 }">
              <td class="tr-num">{{ item.rank }}</td>
              <td><strong>{{ paramsLabel(item) }}</strong></td>
              <td class="tr-num" :class="pnlClass(item.in_sample.total_return_pct)">{{ item.in_sample.total_return_pct }}%</td>
              <td class="tr-num" :class="pnlClass(item.out_sample.total_return_pct)">{{ item.out_sample.total_return_pct }}%</td>
              <td class="tr-num">{{ item.return_decay_pct }}%</td>
              <td class="tr-num" :class="pnlClass(item.out_sample_excess_pct)">{{ item.out_sample_excess_pct }}%</td>
              <td class="tr-num">{{ item.out_sample.trade_count }} 次</td>
            </tr>
          </tbody>
        </table>
      </div>

      <details v-if="result.grid.rejected_reasons.length" class="tr-disclosure-fold">
        <summary>被剔除的组合（{{ result.grid.rejected }} 组）</summary>
        <p v-for="reason in result.grid.rejected_reasons" :key="reason">{{ reason }}</p>
      </details>

      <details class="tr-disclosure-fold">
        <summary>口径与限制（{{ result.warnings.length }} 条）</summary>
        <p>{{ result.lookahead_guard }}</p>
        <p>{{ result.benchmark.note }}</p>
        <p v-for="warning in result.warnings" :key="warning">{{ warning }}</p>
      </details>
    </template>
    <p v-else class="an-empty">
      <NIcon :component="Grid3x3" size="16" />
      填好网格后运行：系统会在样本内枚举全部组合、按选定指标排序，再把前 10 名拿到样本外重跑。
      样本外亏钱或跑输买入持有，说明样本内的排名没有延续，属于过拟合信号。
    </p>
    <p v-if="!result" class="an-sub">
      <NIcon :component="FlaskConical" size="14" /> 提示：样本外段建议不少于 60 根日线；切分比例改动会同时改变两段区间。
    </p>
  </section>
</template>

<style scoped>
.gd-card { display: grid; gap: 14px; align-content: start; }
.gd-form { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 10px; }
.gd-field { display: grid; gap: 4px; font-size: 12px; color: var(--tr-text-secondary); min-width: 150px; }
.gd-field.narrow { min-width: 108px; width: 108px; }
.gd-field.wide { min-width: 180px; }
.gd-hint { font-size: 12px; color: var(--tr-warn); }
.gd-verdict { padding: 12px 14px; border-radius: 10px; border: 1px solid var(--tr-border); background: var(--tr-surface-soft); display: grid; gap: 8px; }
.gd-verdict.is-negative { border-color: #fecaca; background: var(--tr-up-soft); }
.gd-verdict.is-weaker { border-color: #fde68a; background: var(--tr-warn-soft); }
.gd-verdict-head { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.gd-verdict-head strong { font-size: 14px; color: var(--tr-text); }
.gd-verdict p { font-size: 12px; line-height: 1.6; color: var(--tr-text-secondary); }
.gd-split { display: flex; flex-wrap: wrap; gap: 6px 16px; font-size: 12px; color: var(--tr-text-secondary); }
.gd-compare { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.gd-col { padding: 12px 14px; border-radius: 10px; border: 1px solid var(--tr-border); background: var(--tr-surface-soft); display: grid; gap: 10px; }
.gd-col.is-out { border-style: dashed; }
.gd-col h3 { font-size: 12px; font-weight: 700; color: var(--tr-text-secondary); }
.gd-metrics { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
.gd-metrics div { display: grid; gap: 4px; }
.gd-metrics span { font-size: 11px; color: var(--tr-text-muted); }
.gd-metrics strong { font-size: 15px; font-weight: 700; color: var(--tr-text); }
.gd-bench { display: flex; flex-wrap: wrap; gap: 6px 18px; font-size: 12px; color: var(--tr-text-secondary); }
.gd-bench strong { margin-left: 4px; }
.gd-table tr.is-best { background: var(--tr-surface-soft); }
.up-txt { color: var(--tr-up) !important; }
.down-txt { color: var(--tr-down) !important; }
@media (max-width: 900px) {
  .gd-compare { grid-template-columns: 1fr; }
}
@media (max-width: 640px) {
  .gd-metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .gd-field, .gd-field.narrow, .gd-field.wide { width: 100%; min-width: 0; }
}
</style>
