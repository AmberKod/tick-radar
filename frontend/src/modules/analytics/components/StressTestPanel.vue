<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { getStressTest, type StressTestResponse } from '../api'
import { decimalLabel } from '../../portfolio/composables/format'
import type { ConsolidatedCurrency } from '../../portfolio/types/consolidated'
import { errorMessage } from '../../../shared/api/client'

const props = defineProps<{ baseCurrency: ConsolidatedCurrency }>()

const CONFIDENCES = ['95', '99'] as const

const loading = ref(false)
const error = ref('')
const data = ref<StressTestResponse | null>(null)
const confidence = ref<'95' | '99'>('95')

let revision = 0

const currencySymbol: Record<ConsolidatedCurrency, string> = { CNY: '¥', HKD: 'HK$', USD: '$' }

function fmtMoney(value: string | null | undefined): string {
  if (value == null) return '—'
  const sign = value.startsWith('-') ? '-' : ''
  const abs = sign ? value.slice(1) : value
  return `${sign}${currencySymbol[props.baseCurrency]}${decimalLabel(abs)}`
}

function fmtPct(value: string | null | undefined): string {
  return value == null ? '—' : `${value}%`
}

const scenarios = computed(() => data.value?.scenarios || [])
const varBlock = computed(() => data.value?.var ?? null)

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
    const result = await getStressTest(props.baseCurrency, confidence.value)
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

function selectConfidence(value: '95' | '99') {
  if (confidence.value === value) return
  confidence.value = value
  void load()
}

onMounted(() => { void load() })
watch(() => props.baseCurrency, () => { void load() })
</script>

<template>
  <section class="panel business-panel an-card" data-testid="stress-test-panel">
    <header class="an-card-head">
      <div>
        <h2>VaR 与情景压力测试（样本口径）</h2>
        <p class="an-sub">
          历史模拟法估计单日尾部损失，再用线性冲击算「如果整体跌 X%」会少多少钱。
          都是样本统计与算术推演，不是风险预测，也不含汇率与流动性。
        </p>
      </div>
      <div class="st-window">
        <div class="st-switch" role="group" aria-label="置信度">
          <button
            v-for="option in CONFIDENCES"
            :key="option"
            type="button"
            :class="{ active: confidence === option }"
            @click="selectConfidence(option)"
          >
            {{ option }}%
          </button>
        </div>
        <span v-if="windowLabel" class="an-sub tr-num">{{ windowLabel }}</span>
      </div>
    </header>

    <p v-if="loading" class="an-sub">估计风险中…</p>
    <p v-else-if="error" role="alert" class="an-error">压力测试读取失败：{{ error }}</p>

    <template v-else-if="data && data.status !== 'unavailable' && varBlock">
      <div class="st-kpis tr-num">
        <div>
          <span class="an-sub">VaR（{{ varBlock.confidence_pct }}% 单日）</span>
          <strong class="st-loss">{{ fmtMoney(varBlock.var_loss_amount) }}</strong>
          <span class="st-hint">分位数收益 {{ fmtPct(varBlock.var_return_pct) }}</span>
        </div>
        <div>
          <span class="an-sub">CVaR（尾部均值）</span>
          <strong class="st-loss">{{ fmtMoney(varBlock.cvar_loss_amount) }}</strong>
          <span class="st-hint">
            覆盖最差 {{ varBlock.tail_days }} 个交易日，{{ fmtPct(varBlock.cvar_return_pct) }}
          </span>
        </div>
        <div>
          <span class="an-sub">样本内最差单日</span>
          <strong class="st-loss">{{ fmtPct(varBlock.worst_return_pct) }}</strong>
          <span class="st-hint">{{ varBlock.worst_date }}</span>
        </div>
        <div>
          <span class="an-sub">持仓市值</span>
          <strong>{{ fmtMoney(data.market_value) }}</strong>
          <span class="st-hint">覆盖权重 {{ fmtPct(data.coverage_weight_pct) }}</span>
        </div>
        <div>
          <span class="an-sub">样本交易日</span>
          <strong>{{ data.window.samples }}</strong>
          <span class="st-hint">请求 {{ data.window.requested_bars }} 根</span>
        </div>
      </div>

      <table v-if="scenarios.length" class="st-table tr-num">
        <thead>
          <tr>
            <th>情景</th>
            <th>冲击</th>
            <th>影响金额</th>
            <th>占持仓市值</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in scenarios" :key="row.key">
            <td>
              <strong>{{ row.label }}</strong>
              <span class="st-note">{{ row.description }}</span>
            </td>
            <td>{{ fmtPct(row.shock_pct) }}</td>
            <td class="st-loss">{{ fmtMoney(row.impact_amount) }}</td>
            <td class="st-loss">{{ fmtPct(row.impact_pct_of_market_value) }}</td>
          </tr>
        </tbody>
      </table>
      <p v-else class="an-sub">当前没有可计算的情景。</p>

      <p class="an-sub">
        情景是线性算术冲击：直接按百分比乘当期市值，不含相关性变化、流动性折价与汇率波动；
        VaR 只描述样本内分位数，不保证未来损失不超过该值。
      </p>
    </template>

    <p v-else-if="data" class="an-sub">{{ data.reason }}</p>

    <p v-for="warning in data?.warnings || []" :key="warning" class="an-sub">{{ warning }}</p>
  </section>
</template>

<style scoped>
.st-window {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 6px;
  white-space: nowrap;
}

.st-switch {
  display: inline-flex;
  border: 1px solid var(--tr-border);
  border-radius: 6px;
  overflow: hidden;
}

.st-switch button {
  padding: 4px 10px;
  font-size: 12px;
  background: transparent;
  color: var(--tr-text-muted);
  border: 0;
  cursor: pointer;
}

.st-switch button + button {
  border-left: 1px solid var(--tr-border);
}

.st-switch button.active {
  background: var(--tr-surface-muted);
  color: var(--tr-text);
  font-weight: 600;
}

.st-kpis {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 10px;
  margin-bottom: 14px;
}

.st-kpis > div {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 12px;
  border: 1px solid var(--tr-border);
  border-radius: 8px;
  background: var(--tr-surface-muted);
}

.st-kpis strong {
  font-size: 15px;
}

.st-hint {
  font-size: 11px;
  color: var(--tr-text-muted);
  line-height: 1.4;
}

.st-loss {
  color: var(--tr-down);
}

.st-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}

.st-table th {
  text-align: left;
  font-weight: 500;
  color: var(--tr-text-muted);
  padding: 6px 8px;
  border-bottom: 1px solid var(--tr-border);
  white-space: nowrap;
}

.st-table td {
  padding: 6px 8px;
  border-bottom: 1px solid var(--tr-border);
  vertical-align: top;
}

.st-note {
  display: block;
  font-size: 11px;
  color: var(--tr-text-muted);
  margin-top: 2px;
  line-height: 1.4;
}
</style>
