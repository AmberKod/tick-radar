<script setup lang="ts">
import { computed, ref } from 'vue'
import { NButton, NIcon, NInput, NInputNumber } from 'naive-ui'
import { Play, LineChart } from 'lucide-vue-next'
import { runBacktest, type BacktestResponse } from '../api'
import { decimalLabel } from '../../portfolio/composables/format'
import { ApiError, errorMessage } from '../../../shared/api/client'

// 与后端默认值保持一致；请求契约要求显式传，避免前后端默认值悄悄漂移。
const COST_DEFAULTS = { fee_rate: '0.0003', slippage_rate: '0.0005', initial_cash: '100000' }

const symbol = ref('CN:600519')
const limit = ref<number | null>(250)
const fast = ref<number | null>(5)
const slow = ref<number | null>(20)
const loading = ref(false)
const error = ref('')
const result = ref<BacktestResponse | null>(null)

const paramsValid = computed(() => {
  const f = fast.value
  const s = slow.value
  const l = limit.value
  if (f == null || s == null || l == null) return '窗口与样本上限必须填写'
  if (!Number.isInteger(f) || !Number.isInteger(s) || !Number.isInteger(l)) return '窗口与样本上限必须是整数'
  if (f < 2 || s < 3) return '快线至少 2 根、慢线至少 3 根'
  if (f >= s) return '快线窗口必须小于慢线窗口'
  if (s + 2 > l) return '样本上限必须大于慢线窗口 + 2'
  if (l < 60 || l > 640) return '样本上限需在 60–640 之间'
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

async function run() {
  if (loading.value) return
  error.value = ''
  const invalid = paramsValid.value
  if (invalid) {
    error.value = invalid
    return
  }
  loading.value = true
  try {
    result.value = await runBacktest({
      symbol: symbol.value.trim(),
      limit: Number(limit.value),
      adjustment: 'raw',
      fast: Number(fast.value),
      slow: Number(slow.value),
      ...COST_DEFAULTS,
    })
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
</script>

<template>
  <section class="panel business-panel bt-card" data-testid="backtest-panel">
    <header class="an-card-head">
      <div>
        <h2>历史回测（快慢均线）</h2>
        <p class="an-sub">信号取自第 t 根收盘、成交在第 t+1 根开盘，已计滑点与手续费；只做多、整数股全仓。费率 0.03% · 滑点 0.05% · 初始资金 10 万</p>
      </div>
      <span class="tr-pill neutral">观察研究 · 不构成建议</span>
    </header>

    <div class="bt-form">
      <label class="bt-field">
        <span>标的</span>
        <NInput v-model:value="symbol" placeholder="CN:600519" data-testid="backtest-symbol" />
      </label>
      <label class="bt-field narrow">
        <span>样本上限</span>
        <NInputNumber v-model:value="limit" :min="60" :max="640" :step="10" data-testid="backtest-limit" />
      </label>
      <label class="bt-field narrow">
        <span>快线</span>
        <NInputNumber v-model:value="fast" :min="2" :max="60" data-testid="backtest-fast" />
      </label>
      <label class="bt-field narrow">
        <span>慢线</span>
        <NInputNumber v-model:value="slow" :min="3" :max="250" data-testid="backtest-slow" />
      </label>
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
        <span>{{ result.symbol }} · {{ result.adjustment }} · {{ result.bars_used }} 根（{{ result.from_date }} → {{ result.to_date }}）</span>
        <span>交易 {{ result.metrics.trade_count }} 次</span>
        <span>胜率 {{ result.metrics.win_rate_pct == null ? '—' : `${result.metrics.win_rate_pct}%` }}</span>
        <span>持仓占比 {{ result.metrics.exposure_pct }}%</span>
        <span>期末权益 {{ decimalLabel(result.metrics.final_equity) }}</span>
      </div>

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
