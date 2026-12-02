<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { getAttribution, type AttributionResponse } from '../api'
import { decimalLabel } from '../../portfolio/composables/format'
import type { ConsolidatedCurrency } from '../../portfolio/types/consolidated'
import { errorMessage } from '../../../shared/api/client'

const props = defineProps<{ baseCurrency: ConsolidatedCurrency }>()

const loading = ref(false)
const error = ref('')
const data = ref<AttributionResponse | null>(null)

let revision = 0

const currencySymbol: Record<ConsolidatedCurrency, string> = { CNY: '¥', HKD: 'HK$', USD: '$' }

function fmtMoney(value: string | null | undefined): string {
  if (value == null) return '未覆盖'
  const sign = value.startsWith('-') ? '-' : ''
  const abs = sign ? value.slice(1) : value
  return `${sign}${currencySymbol[props.baseCurrency]}${decimalLabel(abs)}`
}

function fmtSigned(value: string | null | undefined): string {
  if (value == null) return '未覆盖'
  const n = Number(value)
  if (!Number.isFinite(n)) return '—'
  if (n === 0) return `${currencySymbol[props.baseCurrency]}0`
  return `${n > 0 ? '+' : '-'}${currencySymbol[props.baseCurrency]}${decimalLabel(value.replace('-', ''))}`
}

const toneOf = (value: string | null | undefined) => {
  const n = Number(value ?? 0)
  return n > 0 ? 'up-txt' : n < 0 ? 'down-txt' : ''
}

const breakdownRows = computed(() => {
  const b = data.value?.breakdown
  if (!b) return []
  return [
    { key: 'price', label: '价格贡献', value: b.price_effect, hint: '存量持仓的价格变动' },
    { key: 'trade', label: '换手', value: b.trade_effect, hint: '加仓/减仓/清仓与新建仓' },
    { key: 'cash', label: '现金变动', value: b.cash_effect, hint: '出入金、费用、分红、已实现盈亏' },
    { key: 'fx', label: '汇率影响', value: b.fx_effect, hint: '汇率变动对期末原币净资产的重估' },
    { key: 'residual', label: '未解释残差', value: b.residual, hint: '估值不完整账户或四舍五入' },
  ]
})

const contributions = computed(() => data.value?.contributions || [])

async function load() {
  const current = ++revision
  loading.value = true
  error.value = ''
  try {
    const result = await getAttribution(props.baseCurrency, 60)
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

onMounted(() => { void load() })
watch(() => props.baseCurrency, () => { void load() })
</script>

<template>
  <section class="panel business-panel an-card" data-testid="attribution-panel">
    <header class="an-card-head">
      <div>
        <h2>收益归因（快照口径）</h2>
        <p class="an-sub">
          只回答「这段时间净资产的变化从哪来」：价格、换手、现金、汇率各自贡献多少，
          对不上的部分单独列为残差，不做均摊。观察值口径，非日终正式收益归因。
        </p>
      </div>
      <div v-if="data?.window" class="attribution-window tr-num">
        <span>{{ data.window.start_generated_at.slice(0, 10) }} → {{ data.window.end_generated_at.slice(0, 10) }}</span>
        <span class="an-sub">观察收益 {{ fmtSigned(data.window.observed_return) }}</span>
      </div>
    </header>

    <p v-if="loading" class="an-sub">读取归因中…</p>
    <p v-else-if="error" role="alert" class="an-error">收益归因读取失败：{{ error }}</p>

    <template v-else-if="data && data.status === 'ok'">
      <div class="attribution-kpis tr-num">
        <div>
          <span class="an-sub">期初净资产</span>
          <strong>{{ fmtMoney(data.window?.start_nav) }}</strong>
        </div>
        <div>
          <span class="an-sub">期末净资产</span>
          <strong>{{ fmtMoney(data.window?.end_nav) }}</strong>
        </div>
        <div>
          <span class="an-sub">净资产变化</span>
          <strong :class="toneOf(data.window?.nav_change)">{{ fmtSigned(data.window?.nav_change) }}</strong>
        </div>
        <div>
          <span class="an-sub">外部净流入</span>
          <strong>{{ fmtSigned(data.window?.external_net_flow) }}</strong>
        </div>
        <div>
          <span class="an-sub">观察收益</span>
          <strong :class="toneOf(data.window?.observed_return)">
            {{ fmtSigned(data.window?.observed_return) }}
            <em v-if="data.window?.observed_return_pct != null">{{ data.window.observed_return_pct }}%</em>
          </strong>
        </div>
      </div>

      <div class="attribution-buckets">
        <article
          v-for="row in breakdownRows"
          :key="row.key"
          class="attribution-bucket"
          :class="{ 'is-residual': row.key === 'residual' }"
          :data-testid="`attribution-bucket-${row.key}`"
        >
          <span class="an-sub">{{ row.label }}</span>
          <strong class="tr-num" :class="toneOf(row.value)">{{ fmtSigned(row.value) }}</strong>
          <span class="attribution-hint">{{ row.hint }}</span>
        </article>
      </div>

      <table v-if="contributions.length" class="attribution-table tr-num">
        <thead>
          <tr>
            <th>标的</th>
            <th>价格贡献</th>
            <th>换手</th>
            <th>合计变化</th>
            <th>占期初净资产</th>
            <th>区间涨跌</th>
            <th>期末持仓</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in contributions" :key="row.symbol">
            <td>
              <strong>{{ row.symbol }}</strong>
              <span class="an-sub"> {{ row.name }}</span>
              <span v-if="row.note" class="attribution-note">{{ row.note }}</span>
            </td>
            <td :class="toneOf(row.price_effect)">{{ fmtSigned(row.price_effect) }}</td>
            <td :class="toneOf(row.trade_effect)">{{ fmtSigned(row.trade_effect) }}</td>
            <td :class="toneOf(row.base_change)">{{ fmtSigned(row.base_change) }}</td>
            <td>{{ row.weight_pct != null ? `${row.weight_pct}%` : '—' }}</td>
            <td>{{ row.price_change_pct != null ? `${row.price_change_pct}%` : '—' }}</td>
            <td>{{ row.still_held ? '持有' : '已清仓' }}</td>
          </tr>
        </tbody>
      </table>
      <p v-else class="an-sub">窗口内没有持仓变化可归因。</p>

      <p v-if="data.coverage" class="an-sub">
        归因覆盖账户 {{ data.coverage.accounts_attributed }}/{{ data.coverage.accounts_total }}、
        标的 {{ data.coverage.symbols_attributed }}/{{ data.coverage.symbols_total }}；
        未覆盖部分全部计入「未解释残差」，不会被悄悄摊进价格贡献。
      </p>
    </template>

    <p v-else-if="data" class="an-sub">{{ data.reason }}</p>

    <p v-for="warning in data?.warnings || []" :key="warning" class="an-sub">{{ warning }}</p>
  </section>
</template>

<style scoped>
.attribution-window {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 2px;
  font-size: 12px;
  white-space: nowrap;
}

.attribution-kpis {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 10px;
  margin-bottom: 14px;
}

.attribution-kpis > div {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 12px;
  border: 1px solid var(--tr-border);
  border-radius: 8px;
  background: var(--tr-surface-muted);
}

.attribution-kpis strong {
  font-size: 15px;
}

.attribution-kpis em {
  font-style: normal;
  font-size: 12px;
  margin-left: 4px;
  opacity: 0.75;
}

.attribution-buckets {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 10px;
  margin-bottom: 14px;
}

.attribution-bucket {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 12px;
  border: 1px solid var(--tr-border);
  border-radius: 8px;
}

.attribution-bucket.is-residual {
  border-style: dashed;
  background: var(--tr-surface-muted);
}

.attribution-bucket strong {
  font-size: 14px;
}

.attribution-hint {
  font-size: 11px;
  color: var(--tr-text-muted);
  line-height: 1.4;
}

.attribution-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}

.attribution-table th {
  text-align: left;
  font-weight: 500;
  color: var(--tr-text-muted);
  padding: 6px 8px;
  border-bottom: 1px solid var(--tr-border);
  white-space: nowrap;
}

.attribution-table td {
  padding: 6px 8px;
  border-bottom: 1px solid var(--tr-border);
  vertical-align: top;
}

.up-txt { color: var(--tr-up) !important; }
.down-txt { color: var(--tr-down) !important; }

.attribution-note {
  display: block;
  font-size: 11px;
  color: var(--tr-text-muted);
  margin-top: 2px;
}
</style>
