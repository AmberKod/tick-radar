<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { getRiskContribution, type RiskContributionResponse } from '../api'
import type { ConsolidatedCurrency } from '../../portfolio/types/consolidated'
import { errorMessage } from '../../../shared/api/client'

const props = defineProps<{ baseCurrency: ConsolidatedCurrency }>()

const WINDOWS = [60, 120, 250] as const

const loading = ref(false)
const error = ref('')
const data = ref<RiskContributionResponse | null>(null)
const window = ref<number>(120)

let revision = 0

const holdings = computed(() => data.value?.holdings || [])

function pct(value: string | null | undefined): string {
  return value == null ? '—' : `${value}%`
}

function barWidth(value: string | null | undefined): string {
  const n = Number(value ?? 0)
  if (!Number.isFinite(n)) return '0%'
  return `${Math.max(0, Math.min(100, n))}%`
}

const windowLabel = computed(() => {
  const w = data.value?.window
  if (!w?.from_date || !w?.to_date) return ''
  return `${w.from_date} → ${w.to_date}`
})

async function load() {
  const current = ++revision
  loading.value = true
  error.value = ''
  try {
    const result = await getRiskContribution(props.baseCurrency, window.value)
    if (current !== revision) return
    data.value = result
  } catch (cause) {
    if (current !== revision) return
    data.value = null
    error.value = errorMessage(cause)
  } finally {
    if (current === revision) loading.value = false
  }
}

function selectWindow(value: number) {
  if (window.value === value) return
  window.value = value
  void load()
}

onMounted(() => { void load() })
watch(() => props.baseCurrency, () => { void load() })
</script>

<template>
  <section class="panel business-panel an-card" data-testid="risk-contribution-panel">
    <header class="an-card-head">
      <div>
        <h2>波动率与风险贡献（样本口径）</h2>
        <p class="an-sub">
          用共同交易日的历史收盘价估计组合年化波动，并按「边际贡献」拆到每只持仓。
          各标的贡献占比合计恰为 100%，不含汇率风险，也不是风险预测。
        </p>
      </div>
      <div class="rc-window">
        <div class="rc-switch" role="group" aria-label="样本窗口">
          <button
            v-for="option in WINDOWS"
            :key="option"
            type="button"
            :class="{ active: window === option }"
            @click="selectWindow(option)"
          >
            {{ option }}日
          </button>
        </div>
        <span v-if="windowLabel" class="an-sub tr-num">{{ windowLabel }}</span>
      </div>
    </header>

    <p v-if="loading" class="an-sub">计算波动率中…</p>
    <p v-else-if="error" role="alert" class="an-error">波动率读取失败：{{ error }}</p>

    <template v-else-if="data && data.status !== 'unavailable'">
      <div class="rc-kpis tr-num">
        <div>
          <span class="an-sub">组合年化波动</span>
          <strong>{{ pct(data.portfolio.annualized_volatility_pct) }}</strong>
        </div>
        <div>
          <span class="an-sub">加权平均波动</span>
          <strong>{{ pct(data.portfolio.weighted_average_volatility_pct) }}</strong>
        </div>
        <div>
          <span class="an-sub">分散化比率</span>
          <strong>{{ data.portfolio.diversification_ratio ?? '—' }}</strong>
          <span class="rc-hint">大于 1 说明相关性带来分散效果</span>
        </div>
        <div>
          <span class="an-sub">权重覆盖</span>
          <strong>{{ pct(data.portfolio.coverage_weight_pct) }}</strong>
          <span class="rc-hint">
            {{ data.portfolio.holdings_included }}/{{ data.portfolio.holdings_total }} 只纳入
          </span>
        </div>
        <div>
          <span class="an-sub">样本交易日</span>
          <strong>{{ data.window.samples }}</strong>
          <span class="rc-hint">请求 {{ data.window.requested_bars }} 根</span>
        </div>
      </div>

      <table v-if="holdings.length" class="rc-table tr-num">
        <thead>
          <tr>
            <th>标的</th>
            <th>权重</th>
            <th>年化波动</th>
            <th>β</th>
            <th class="rc-contrib-head">风险贡献占比</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in holdings" :key="row.symbol" :class="{ 'is-excluded': !row.included }">
            <td>
              <strong>{{ row.symbol }}</strong>
              <span class="an-sub"> {{ row.name }}</span>
              <span v-if="!row.included && row.excluded_reason" class="rc-note">
                {{ row.excluded_reason }}
              </span>
            </td>
            <td>{{ pct(row.weight_pct) }}</td>
            <td>{{ row.included ? pct(row.annualized_volatility_pct) : '—' }}</td>
            <td>{{ row.included ? (row.beta ?? '—') : '—' }}</td>
            <td>
              <div v-if="row.included" class="rc-bar-cell">
                <span class="rc-bar"><i :style="{ width: barWidth(row.risk_contribution_pct) }" /></span>
                <span class="rc-bar-value">{{ pct(row.risk_contribution_pct) }}</span>
              </div>
              <span v-else class="an-sub">未纳入</span>
            </td>
          </tr>
        </tbody>
      </table>
      <p v-else class="an-sub">当前没有可计算的持仓。</p>

      <p class="an-sub">
        收益率按各自原币计算，汇率风险未计入（`fx_included = false`）；
        未纳入计算的权重不会被均摊到已覆盖标的，因此贡献占比只在覆盖范围内成立。
      </p>
    </template>

    <p v-else-if="data" class="an-sub">{{ data.reason }}</p>

    <p v-for="warning in data?.warnings || []" :key="warning" class="an-sub">{{ warning }}</p>
  </section>
</template>

<style scoped>
.rc-window {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 6px;
  white-space: nowrap;
}

.rc-switch {
  display: inline-flex;
  border: 1px solid var(--tr-border);
  border-radius: 6px;
  overflow: hidden;
}

.rc-switch button {
  padding: 4px 10px;
  font-size: 12px;
  background: transparent;
  color: var(--tr-text-muted);
  border: 0;
  cursor: pointer;
}

.rc-switch button + button {
  border-left: 1px solid var(--tr-border);
}

.rc-switch button.active {
  background: var(--tr-surface-muted);
  color: var(--tr-text);
  font-weight: 600;
}

.rc-kpis {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 10px;
  margin-bottom: 14px;
}

.rc-kpis > div {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 12px;
  border: 1px solid var(--tr-border);
  border-radius: 8px;
  background: var(--tr-surface-muted);
}

.rc-kpis strong {
  font-size: 15px;
}

.rc-hint {
  font-size: 11px;
  color: var(--tr-text-muted);
  line-height: 1.4;
}

.rc-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}

.rc-table th {
  text-align: left;
  font-weight: 500;
  color: var(--tr-text-muted);
  padding: 6px 8px;
  border-bottom: 1px solid var(--tr-border);
  white-space: nowrap;
}

.rc-table td {
  padding: 6px 8px;
  border-bottom: 1px solid var(--tr-border);
  vertical-align: top;
}

.rc-table tr.is-excluded td {
  opacity: 0.7;
}

.rc-contrib-head {
  width: 34%;
}

.rc-bar-cell {
  display: flex;
  align-items: center;
  gap: 8px;
}

.rc-bar {
  flex: 1;
  height: 6px;
  min-width: 60px;
  border-radius: 3px;
  background: var(--tr-surface-muted);
  border: 1px solid var(--tr-border);
  overflow: hidden;
}

.rc-bar i {
  display: block;
  height: 100%;
  background: var(--tr-accent, #3b82f6);
}

.rc-bar-value {
  min-width: 52px;
  text-align: right;
}

.rc-note {
  display: block;
  font-size: 11px;
  color: var(--tr-text-muted);
  margin-top: 2px;
}
</style>
