<script setup lang="ts">
import { computed, ref } from 'vue'
import { errorMessage } from '../../../shared/api/client'
import { getSparklines } from '../../market/api'
import { SecuritySearch, type SecurityDTO } from '../../securities'
import { createBatchEntries } from '../api'
import { batchKinds, batchPayload, needsSecurity, newBatchRow, type BatchRow } from '../composables/batchDraft'
import { beijingNow, kinds, type EntryKind } from '../composables/entryDraft'
import { decimalLabel } from '../composables/format'
import type { PortfolioAccount, PortfolioBatchResult } from '../types'

const props = defineProps<{ account: PortfolioAccount; busy: boolean }>()
const emit = defineEmits<{ (event: 'changed'): void; (event: 'busy', value: boolean): void }>()
const occurredAt = ref(beijingNow()), rows = ref<BatchRow[]>([]), pendingKind = ref<EntryKind>('BUY')
const pendingSecurity = ref<SecurityDTO | null>(null), error = ref(''), saving = ref(false)
const result = ref<PortfolioBatchResult | null>(null)
// 价格预填：只补空白行，已手填的价格不覆盖，避免把真实成交价冲掉。
const prefillBusy = ref(false), prefillError = ref(''), prefillSummary = ref('')
const prefillNote = ref<Record<string, string>>({})
const SPARKLINE_LIMIT = 20
let requestId = crypto.randomUUID()
const trade = (row: BatchRow) => row.kind === 'BUY' || row.kind === 'SELL'
const disabled = computed(() => props.busy || saving.value || !props.account.is_active)
const canAdd = computed(() => !needsSecurity(pendingKind.value) || !!pendingSecurity.value)
function add() {
  error.value = ''
  if (!canAdd.value) { error.value = '该类型需要先选择证券。'; return }
  rows.value = [...rows.value, newBatchRow(pendingKind.value, needsSecurity(pendingKind.value) ? pendingSecurity.value : null)]
  pendingSecurity.value = null
}
function remove(key: string) { rows.value = rows.value.filter(row => row.key !== key) }
async function prefillPrices() {
  prefillError.value = ''
  prefillSummary.value = ''
  const targets = rows.value.filter(row => trade(row) && row.security && !row.price.trim())
  if (!targets.length) { prefillError.value = '没有待填价格的买入/卖出行：价格已填，或该行还没有证券。'; return }
  prefillBusy.value = true
  emit('busy', true)
  try {
    const notes: Record<string, string> = {}
    const missing: string[] = []
    for (let start = 0; start < targets.length; start += SPARKLINE_LIMIT) {
      const chunk = targets.slice(start, start + SPARKLINE_LIMIT)
      const symbols = [...new Set(chunk.map(row => (row.security as SecurityDTO).symbol))]
      const response = await getSparklines(symbols, 5)
      for (const item of response.items) {
        if (item.error || !item.last_close) { missing.push(item.symbol); continue }
        const day = item.points?.at(-1)?.date
        for (const row of chunk.filter(candidate => candidate.security?.symbol === item.symbol)) {
          row.price = item.last_close
          notes[row.key] = day ? `按 ${day} 收盘 ${item.last_close} 填入` : `按最近收盘 ${item.last_close} 填入`
        }
      }
    }
    prefillNote.value = { ...prefillNote.value, ...notes }
    const filled = Object.keys(notes).length
    prefillSummary.value = filled ? `已按最近收盘价填入 ${filled} 行，请核对后再提交。` : ''
    if (missing.length) prefillError.value = `${missing.join('、')} 取不到最近收盘价，请手动填写成交价。`
  } catch (cause) { prefillError.value = errorMessage(cause) } finally { prefillBusy.value = false; emit('busy', false) }
}
async function save() {
  error.value = ''
  saving.value = true
  emit('busy', true)
  try {
    const body = batchPayload(rows.value, occurredAt.value, props.account, requestId)
    result.value = await createBatchEntries(props.account.id, body)
    requestId = crypto.randomUUID()
    rows.value = []
    emit('changed')
  } catch (cause) { error.value = errorMessage(cause) } finally { saving.value = false; emit('busy', false) }
}
</script>
<template>
  <section class="panel portfolio-panel" data-testid="batch-panel">
    <h2>批量记账</h2>
    <p class="muted">同一天的多笔成交、出入金和分红一次提交：整批要么全进账本，要么全部不落。请求ID 由服务端按行号派生，网络失败后原样重试不会重复记账。拆并股请用逐笔录入。</p>
    <p v-if="!account.is_active" role="status">账户已停用，启用后才能记账。</p>
    <div class="portfolio-fields">
      <label>发生时间（北京时间 UTC+08:00）<input v-model="occurredAt" aria-label="批量发生时间" type="datetime-local" required /></label>
      <label>行类型<select v-model="pendingKind" aria-label="待添加行类型"><option v-for="kind in batchKinds" :key="kind" :value="kind">{{ kinds[kind] }}</option></select></label>
    </div>
    <div v-if="needsSecurity(pendingKind)" class="portfolio-security-picker">
      <p>选择证券：{{ pendingSecurity ? `${pendingSecurity.symbol} ${pendingSecurity.name}` : '尚未选择' }}</p>
      <SecuritySearch :disabled="disabled" @select="pendingSecurity = $event" />
    </div>
    <button type="button" :disabled="disabled || !canAdd" @click="add">添加一行</button>
    <button type="button" data-testid="prefill-batch-prices" :disabled="disabled || prefillBusy || !rows.length" @click="prefillPrices">{{ prefillBusy ? '正在取最近收盘…' : '按最近收盘价填入空白价格' }}</button>
    <p v-if="prefillSummary" class="muted">{{ prefillSummary }}</p>
    <p v-if="prefillError" role="alert" class="portfolio-error">{{ prefillError }}</p>
    <form class="portfolio-form" @submit.prevent="save">
      <fieldset :disabled="disabled">
        <div class="portfolio-scroll">
          <table>
            <thead><tr><th>类型</th><th>标的</th><th>数量</th><th>价格 / 金额</th><th>手续费</th><th>税费</th><th>备注</th><th>操作</th></tr></thead>
            <tbody>
              <tr v-for="(row, index) in rows" :key="row.key" :data-testid="`batch-row-${index}`">
                <td>{{ kinds[row.kind] }}</td>
                <td>{{ row.security ? `${row.security.symbol} ${row.security.name}` : '—' }}</td>
                <td><input v-if="trade(row)" v-model="row.quantity" :aria-label="`数量${index + 1}`" inputmode="decimal" /><span v-else>—</span></td>
                <td>
                  <template v-if="trade(row)">
                    <input v-model="row.price" :aria-label="`价格${index + 1}`" inputmode="decimal" @input="delete prefillNote[row.key]" />
                    <small v-if="prefillNote[row.key]">{{ prefillNote[row.key] }}</small>
                  </template>
                  <input v-else v-model="row.amount" :aria-label="`金额${index + 1}`" inputmode="decimal" />
                </td>
                <td><input v-if="trade(row) || row.kind === 'DIVIDEND'" v-model="row.fee" :aria-label="`手续费${index + 1}`" inputmode="decimal" /><span v-else>—</span></td>
                <td><input v-if="trade(row) || row.kind === 'DIVIDEND'" v-model="row.tax" :aria-label="`税费${index + 1}`" inputmode="decimal" /><span v-else>—</span></td>
                <td><input v-model="row.note" :aria-label="`备注${index + 1}`" maxlength="2000" /></td>
                <td><button type="button" :aria-label="`删除第${index + 1}行`" @click="remove(row.key)">删除</button></td>
              </tr>
              <tr v-if="!rows.length"><td colspan="8">尚未添加流水。选择类型（交易还需选证券）后点「添加一行」。</td></tr>
            </tbody>
          </table>
        </div>
        <p v-if="error" role="alert" class="portfolio-error">{{ error }}</p>
        <button :disabled="disabled || !rows.length">{{ saving ? '正在提交…' : `提交 ${rows.length} 笔流水` }}</button>
      </fieldset>
    </form>
    <div v-if="result" data-testid="batch-result">
      <h3>已提交 {{ result.count }} 笔流水</h3>
      <p>{{ result.replayed ? '该请求此前已提交，本次为原样重放，未重复记账。' : '全部写入成功。' }}</p>
      <ul><li v-for="item in result.entries" :key="item.id">#{{ item.sequence }} {{ kinds[item.kind as EntryKind] ?? item.kind }}{{ item.symbol ? ` ${item.symbol}` : '' }}{{ item.quantity !== '0.00000000' ? ` ${decimalLabel(item.quantity)} 股` : '' }} 现金变动 {{ decimalLabel(item.cash_delta) }}</li></ul>
    </div>
  </section>
</template>
