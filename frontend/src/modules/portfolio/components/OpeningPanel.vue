<script setup lang="ts">
import { computed, ref } from 'vue'
import { errorMessage } from '../../../shared/api/client'
import { getSparklines } from '../../market/api'
import { SecuritySearch, type SecurityDTO } from '../../securities'
import { createOpening } from '../api'
import { backfillSnapshot, getBackfillCandidates } from '../api/snapshots'
import { beijingNow } from '../composables/entryDraft'
import { decimalLabel } from '../composables/format'
import { newOpeningRow, openingPayload, openingPreview, openingRowError, type OpeningRow } from '../composables/openingDraft'
import type { PortfolioAccount, PortfolioOpeningResult } from '../types'
import type { BackfillCandidate } from '../types/snapshots'
import type { ConsolidatedCurrency } from '../types/consolidated'

const props = defineProps<{ account: PortfolioAccount; busy: boolean }>()
const emit = defineEmits<{ (event: 'changed'): void; (event: 'busy', value: boolean): void }>()
const occurredAt = ref(beijingNow()), cash = ref('0'), note = ref(''), rows = ref<OpeningRow[]>([])
const error = ref(''), saving = ref(false), result = ref<PortfolioOpeningResult | null>(null)
// 建仓成功后引导「补录昨日快照」：否则要等下一次日终任务才有净值与 TWR。
const candidates = ref<BackfillCandidate[]>([]), candidatesError = ref('')
const backfilling = ref(''), backfillError = ref('')
const backfillResult = ref<{ trade_date: string; net_asset_value: string | null; pnl: string | null } | null>(null)
// 补录只能追加在最新快照之后，所以必须从早到晚点：反序展示，点完一天后更晚的仍然可点。
const orderedCandidates = computed(() => [...candidates.value].reverse())
const currency = computed(() => props.account.currency as ConsolidatedCurrency)
let requestId = crypto.randomUUID()
// 成本价不知道时按最近收盘价填入：等于从今天开始跟踪，不还原历史盈亏。
const prefillBusy = ref(false), prefillError = ref('')
const prefillNote = ref<Record<string, string>>({})
const SPARKLINE_LIMIT = 20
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
async function prefillPrices() {
  prefillError.value = ''
  const targets = rows.value.filter(row => row.security !== null)
  if (!targets.length) { prefillError.value = '请先添加标的，再按最近收盘价填入成本价。'; return }
  prefillBusy.value = true
  emit('busy', true)
  try {
    const notes: Record<string, string> = {}
    const missing: string[] = []
    // 走势接口单次最多 20 个标的，超出按批取。
    for (let start = 0; start < targets.length; start += SPARKLINE_LIMIT) {
      const chunk = targets.slice(start, start + SPARKLINE_LIMIT)
      const response = await getSparklines(chunk.map(row => (row.security as SecurityDTO).symbol), 5)
      for (const item of response.items) {
        const row = chunk.find(candidate => candidate.security?.symbol === item.symbol)
        if (!row) continue
        if (item.error || !item.last_close) { missing.push(item.symbol); continue }
        row.price = item.last_close
        const day = item.points?.at(-1)?.date
        notes[row.key] = day ? `按 ${day} 收盘 ${item.last_close} 填入` : `按最近收盘 ${item.last_close} 填入`
      }
    }
    prefillNote.value = { ...prefillNote.value, ...notes }
    if (missing.length) prefillError.value = `${missing.join('、')} 取不到最近收盘价，请手动填写成本价。`
  } catch (cause) { prefillError.value = errorMessage(cause) } finally { prefillBusy.value = false; emit('busy', false) }
}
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
    await loadCandidates()
  } catch (cause) { error.value = errorMessage(cause) } finally { saving.value = false; emit('busy', false) }
}
async function loadCandidates() {
  candidatesError.value = ''
  try {
    candidates.value = (await getBackfillCandidates(currency.value, 3)).items
  } catch (cause) { candidatesError.value = errorMessage(cause) }
}
async function backfill(candidate: BackfillCandidate) {
  backfillError.value = ''
  backfilling.value = candidate.trade_date
  emit('busy', true)
  try {
    const snapshot = await backfillSnapshot({
      request_id: crypto.randomUUID(),
      base_currency: currency.value,
      trade_date: candidate.trade_date,
      note: `建仓后补录 ${candidate.trade_date}`,
    })
    backfillResult.value = {
      trade_date: candidate.trade_date,
      net_asset_value: snapshot.valuation.net_asset_value,
      pnl: snapshot.comparison.status === 'COMPARABLE' ? (snapshot.comparison.interval_pnl ?? null) : null,
    }
    await loadCandidates()
    emit('changed')
  } catch (cause) { backfillError.value = errorMessage(cause) } finally { backfilling.value = ''; emit('busy', false) }
}
</script>
<template>
  <section class="panel portfolio-panel" data-testid="opening-panel">
    <h2>期初建仓</h2>
    <p class="muted">把券商里已持有的标的按股数和成本价一次搬进账本：系统自动反推入金金额（成本 + 费用 + 期初现金），不必补全历史流水。只能作为账户的第一笔事实；已有流水的账户请改用逐笔录入或导入 CSV。</p>
    <p v-if="!account.is_active" role="status">账户已停用，启用后才能建仓。</p>
    <div class="portfolio-security-picker">
      <p>添加标的（只列已登记的股票类证券）</p>
      <SecuritySearch :disabled="disabled" @select="add" />
      <p><button type="button" data-testid="prefill-prices" :disabled="disabled || prefillBusy || !rows.length" @click="prefillPrices">{{ prefillBusy ? '正在取最近收盘…' : '全部按最近收盘价填入成本价' }}</button></p>
      <p class="muted">不知道历史成本时用最近收盘价当基准：盈亏从今天起算，不还原过去的涨跌；已知成本请手动填写。</p>
      <p v-if="prefillError" role="alert" class="portfolio-error">{{ prefillError }}</p>
    </div>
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
                <td><input v-model="row.price" :aria-label="`成本价${index + 1}`" inputmode="decimal" @input="delete prefillNote[row.key]" /><small v-if="prefillNote[row.key]">{{ prefillNote[row.key] }}</small></td>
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
      <div data-testid="opening-backfill">
        <h3>立刻补一条收盘快照（可选）</h3>
        <p class="muted">用已收市交易日的收盘价，按当日账本重放估值，不必等次日日终任务。补录只能追加在最新快照之后，所以请<strong>从早到晚</strong>依次点：补满两个交易日，区间收益与 TWR 就能算出来。跨币种账户会被拒绝（需要历史汇率）。</p>
        <p v-if="candidatesError" role="alert" class="portfolio-error">{{ candidatesError }}</p>
        <p v-else-if="!candidates.length" class="muted">暂无可补录的已收市交易日（交易日历或行情源暂不可用）。</p>
        <p v-for="item in orderedCandidates" :key="item.trade_date">
          <button type="button" :data-testid="`backfill-${item.trade_date}`" :disabled="item.already_covered || backfilling !== '' || busy" @click="backfill(item)">
            {{ item.already_covered ? `已有 ${item.trade_date} 收盘后的快照` : backfilling === item.trade_date ? '正在补录…' : `补录 ${item.trade_date} 收盘快照` }}
          </button>
        </p>
        <p v-if="backfillError" role="alert" class="portfolio-error">{{ backfillError }}</p>
        <p v-if="backfillResult" data-testid="opening-backfill-result">
          已补录 {{ backfillResult.trade_date }} 收盘快照：净资产 {{ decimalLabel(backfillResult.net_asset_value) }} {{ account.currency }}{{ backfillResult.pnl ? `，与前一快照差额 ${decimalLabel(backfillResult.pnl)}` : '（该币种首条快照）' }}。
        </p>
      </div>
    </div>
  </section>
</template>
