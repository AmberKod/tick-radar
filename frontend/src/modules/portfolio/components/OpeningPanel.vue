<script setup lang="ts">
import { computed, ref } from 'vue'
import { errorMessage } from '../../../shared/api/client'
import { SecuritySearch, type SecurityDTO } from '../../securities'
import { createOpening } from '../api'
import { beijingNow } from '../composables/entryDraft'
import { decimalLabel } from '../composables/format'
import { newOpeningRow, openingPayload, openingPreview, openingRowError, type OpeningRow } from '../composables/openingDraft'
import type { PortfolioAccount, PortfolioOpeningResult } from '../types'

const props = defineProps<{ account: PortfolioAccount; busy: boolean }>()
const emit = defineEmits<{ (event: 'changed'): void; (event: 'busy', value: boolean): void }>()
const occurredAt = ref(beijingNow()), cash = ref('0'), note = ref(''), rows = ref<OpeningRow[]>([])
const error = ref(''), saving = ref(false), result = ref<PortfolioOpeningResult | null>(null)
let requestId = crypto.randomUUID()
const preview = computed(() => openingPreview(rows.value, cash.value))
const problems = computed(() => rows.value.map(row => openingRowError(row, props.account)))
const problemList = computed(() => problems.value.map((problem, index) => ({ problem, index })).filter(item => item.problem))
const disabled = computed(() => props.busy || saving.value || !props.account.is_active)
function add(security: SecurityDTO) {
  error.value = ''
  if (rows.value.some(row => row.security?.id === security.id)) { error.value = `${security.symbol} 已在清单中，请直接修改数量。`; return }
  rows.value = [...rows.value, newOpeningRow(security)]
}
function remove(key: string) { rows.value = rows.value.filter(row => row.key !== key) }
async function save() {
  error.value = ''
  saving.value = true
  emit('busy', true)
  try {
    const body = openingPayload(rows.value, cash.value, occurredAt.value, note.value, props.account, requestId)
    result.value = await createOpening(props.account.id, body)
    requestId = crypto.randomUUID()
    rows.value = []
    emit('changed')
  } catch (cause) { error.value = errorMessage(cause) } finally { saving.value = false; emit('busy', false) }
}
</script>
<template>
  <section class="panel portfolio-panel" data-testid="opening-panel">
    <h2>期初建仓</h2>
    <p class="muted">把券商里已持有的标的按股数和成本价一次搬进账本：系统自动反推入金金额（成本 + 费用 + 期初现金），不必补全历史流水。只能作为账户的第一笔事实；已有流水的账户请改用逐笔录入或导入 CSV。</p>
    <p v-if="!account.is_active" role="status">账户已停用，启用后才能建仓。</p>
    <div class="portfolio-security-picker"><p>添加标的（只列已登记的股票类证券）</p><SecuritySearch :disabled="disabled" @select="add" /></div>
    <form class="portfolio-form" @submit.prevent="save">
      <fieldset :disabled="disabled">
        <div class="portfolio-fields">
          <label>建仓时间（北京时间 UTC+08:00）<input v-model="occurredAt" aria-label="建仓时间" type="datetime-local" required /></label>
          <label>期初现金（{{ account.currency }}）<input v-model="cash" aria-label="期初现金" inputmode="decimal" /></label>
        </div>
        <div class="portfolio-scroll">
          <table>
            <thead><tr><th>标的</th><th>数量（股/份）</th><th>成本价（{{ account.currency }}）</th><th>手续费</th><th>税费</th><th>占用资金</th><th>操作</th></tr></thead>
            <tbody>
              <tr v-for="(row, index) in rows" :key="row.key" :data-testid="`opening-row-${index}`">
                <td>{{ row.security?.symbol }} {{ row.security?.name }}<small>{{ row.security?.currency }} · {{ row.security?.market }}</small></td>
                <td><input v-model="row.quantity" :aria-label="`数量${index + 1}`" inputmode="decimal" /></td>
                <td><input v-model="row.price" :aria-label="`成本价${index + 1}`" inputmode="decimal" /></td>
                <td><input v-model="row.fee" :aria-label="`手续费${index + 1}`" inputmode="decimal" /></td>
                <td><input v-model="row.tax" :aria-label="`税费${index + 1}`" inputmode="decimal" /></td>
                <td>{{ problems[index] ? '—' : decimalLabel(openingPreview([row], '0').total) }}</td>
                <td><button type="button" :aria-label="`删除第${index + 1}行`" @click="remove(row.key)">删除</button></td>
              </tr>
              <tr v-if="!rows.length"><td colspan="7">尚未添加标的。用上方的证券搜索逐个加入清单。</td></tr>
            </tbody>
          </table>
        </div>
        <p v-for="item in problemList" :key="`problem-${item.index}`" role="alert" class="portfolio-error">第{{ item.index + 1 }}行：{{ item.problem }}</p>
        <label>备注<input v-model="note" aria-label="建仓备注" maxlength="500" /></label>
        <div class="portfolio-metrics">
          <div><span>成本合计</span><strong>{{ decimalLabel(preview.cost) }}</strong></div>
          <div><span>费用合计</span><strong>{{ decimalLabel(preview.fee) }}</strong></div>
          <div><span>入金金额</span><strong>{{ decimalLabel(preview.total) }}</strong></div>
        </div>
        <p v-if="error" role="alert" class="portfolio-error">{{ error }}</p>
        <button :disabled="disabled || !rows.length">{{ saving ? '正在建仓…' : '确认建仓' }}</button>
      </fieldset>
    </form>
    <div v-if="result" data-testid="opening-result">
      <h3>已建仓：{{ result.position_count }} 个标的</h3>
      <p>入金 {{ decimalLabel(result.deposit_total) }} {{ result.currency }}（成本 {{ decimalLabel(result.cost_total) }} + 费用 {{ decimalLabel(result.fee_total) }} + 期初现金 {{ decimalLabel(result.cash) }}）{{ result.replayed ? '；该请求此前已建仓，本次为原样重放' : '' }}</p>
      <ul><li v-for="item in result.positions" :key="item.entry_id">{{ item.symbol }} {{ item.security_name }}：{{ decimalLabel(item.quantity) }} × {{ decimalLabel(item.price) }} = {{ decimalLabel(item.cost) }}</li></ul>
      <p class="muted">建仓不生成日终快照；下一次日终快照任务跑完后才有净值与 TWR 可算。</p>
    </div>
  </section>
</template>
