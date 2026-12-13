<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { errorMessage } from '../../../shared/api/client'
import { backfillSnapshot, getBackfillCandidates, getPortfolioReturns } from '../api/snapshots'
import { useSnapshots, snapshotStatusLabel } from '../composables/useSnapshots'
import { beijingTime, decimalLabel } from '../composables/format'
import type { ConsolidatedCurrency } from '../types/consolidated'
const emit = defineEmits<{ busy: [value: boolean] }>()
const state = useSnapshots()
const { baseCurrency, list, detail, loading, detailBusy, saving, uncertain, busy, error, detailError, createError, note, confirmation, referenceDate, archiveBusy, archiveError, archiveResult, cooldown } = state
const backfillDate = ref(''), backfillNote = ref(''), backfillBusy = ref(false), backfillError = ref('')
const backfillResult = ref<import('../types/snapshots').ObservationSnapshot | null>(null)
const candidates = ref<import('../types/snapshots').BackfillCandidate[]>([])
// 补录只能追加在最新快照之后，所以快捷日期从早到晚排，点完一天后更晚的仍可点。
const orderedCandidates = computed(() => [...candidates.value].reverse())
async function loadCandidates() {
  try { candidates.value = (await getBackfillCandidates(baseCurrency.value, 5)).items }
  catch { candidates.value = [] }
}
async function submitBackfill() {
  backfillError.value = ''
  backfillBusy.value = true
  emit('busy', true)
  try {
    backfillResult.value = await backfillSnapshot({
      request_id: crypto.randomUUID(),
      base_currency: baseCurrency.value,
      trade_date: backfillDate.value,
      note: backfillNote.value.slice(0, 300),
    })
    await state.load()
    await loadReturns()
    await loadCandidates()
  } catch (cause) { backfillError.value = errorMessage(cause) } finally { backfillBusy.value = false; emit('busy', false) }
}
const returnsData = ref<import('../types/snapshots').PortfolioReturns | null>(null)
const returnsLoading = ref(false), returnsError = ref('')
let returnsController: AbortController | null = null
async function loadReturns() {
  returnsController?.abort()
  const controller = new AbortController()
  returnsController = controller
  returnsLoading.value = true
  returnsError.value = ''
  try {
    const value = await getPortfolioReturns(baseCurrency.value, { signal: controller.signal })
    if (!controller.signal.aborted) returnsData.value = value
  } catch (cause) { if (!controller.signal.aborted) { returnsData.value = null; returnsError.value = errorMessage(cause) } }
  finally { if (!controller.signal.aborted) returnsLoading.value = false }
}
function percentLabel(value: string | null) {
  if (value == null) return '未覆盖'
  const match = value.match(/^(-?)(\d+)(?:\.(\d+))?$/)
  if (!match) return '未覆盖'
  const factor = 100000000n
  const units = BigInt(match[2]!) * factor + BigInt((match[3] || '').slice(0, 8).padEnd(8, '0') || '0')
  const scaled = units * 100n
  const fraction = String(scaled % factor).padStart(8, '0').replace(/0+$/, '')
  const sign = match[1] && scaled !== 0n ? '-' : ''
  const formatted = `${sign}${scaled / factor}${fraction ? `.${fraction}` : ''}`
  return `${decimalLabel(formatted)}%`
}
const returnStatus = (status: string) => ({ AVAILABLE: '可计算', PARTIAL_COVERAGE: '部分区间可算，但存在覆盖缺口；不显示累计TWR', NO_EXACT_TWR_PERIODS: '端点快照不足以精确计算TWR', NO_CONTIGUOUS_COMPARABLE_PERIOD: '没有连续可比区间', NO_SNAPSHOTS: '尚无快照', INSUFFICIENT_SNAPSHOTS: '至少需要两个快照', EXTERNAL_FLOW_REQUIRES_INTERMEDIATE_VALUATION: '外部资金流期间缺少中间估值', MISSING_FLOW_FX: '外币资金流缺少历史汇率', LEDGER_REVISED: '期间账本已修订', INCOMPLETE_VALUATION: '估值覆盖不完整', SNAPSHOT_GAP: '快照链存在缺口', INVALID_TIME_ORDER: '快照时间顺序无效', INVALID_NAV: '净资产值无效', INTERVAL_PNL_MISSING: '快照区间差额缺失', XIRR_ROOT_NOT_FOUND: '未找到有效XIRR解', MULTIPLE_XIRR_ROOTS: '现金流存在多个XIRR解', NON_CONVENTIONAL_CASH_FLOWS: '资金流方向多次反转，XIRR不唯一', INSUFFICIENT_CASH_FLOW_SIGNS: '资金流缺少有效正负组合', INVALID_NAV_OR_CASH_FLOW: '净资产或资金流数值无效' }[status] || status)
const signed = (value: string | null | undefined) => value == null ? '未覆盖' : `${value.startsWith('-') || /^0(?:\.0+)?$/.test(value) ? '' : '+'}${decimalLabel(value)}`
const flowBasis = (value: string) => ({ IDENTITY: '同币种恒等', DAILY_REFERENCE: '历史日参考', MISSING: '缺少历史参考' }[value] || value)
watch(busy, value => emit('busy', value), { immediate: true, flush: 'sync' })
onMounted(() => { void state.load(); void loadReturns(); void loadCandidates() })
watch(baseCurrency, () => { void loadReturns(); void loadCandidates() })
onBeforeUnmount(() => returnsController?.abort())
</script>
<template>
  <section class="panel portfolio-panel snapshots-panel">
    <header><h2>观察快照</h2><p class="muted">在服务端当前时间冻结账本、异步观察报价和日参考汇率。区间差额受报价时点与参考汇率影响。</p></header>
    <div class="snapshot-controls">
      <label>基准币种<select aria-label="快照基准币种" :value="baseCurrency" :disabled="busy" @change="state.selectCurrency(($event.target as HTMLSelectElement).value as ConsolidatedCurrency)"><option>CNY</option><option>HKD</option><option>USD</option></select></label>
      <button :disabled="busy || loading" @click="state.load">刷新快照列表</button>
    </div>
    <form class="portfolio-form" @submit.prevent="state.preview">
      <label>备注（最多300字）<textarea :value="note" maxlength="300" :disabled="busy" @input="state.editNote(($event.target as HTMLTextAreaElement).value)" /></label>
      <button :disabled="busy" type="submit">生成当前观察快照</button>
    </form>
    <p v-if="createError" role="alert" class="portfolio-error">{{ createError }}</p>
    <form class="portfolio-form" data-testid="backfill-form" @submit.prevent="submitBackfill">
      <p class="muted">按某个已收市交易日的收盘价补录一条快照：用当日账本重放加当日不复权收盘估值，让净值序列在建仓当天就能起步。只能追加在该币种最新快照之后；不做历史汇率换算，跨币种账户会被拒绝。</p>
      <p v-if="orderedCandidates.length" class="muted">
        最近已收市交易日：
        <button v-for="item in orderedCandidates" :key="item.trade_date" type="button" :data-testid="`candidate-${item.trade_date}`" :disabled="busy || backfillBusy || item.already_covered" @click="backfillDate = item.trade_date">{{ item.trade_date }}{{ item.already_covered ? '（已被最新快照覆盖）' : '' }}</button>
      </p>
      <label>补录交易日<input v-model="backfillDate" aria-label="补录交易日" type="date" :disabled="busy || backfillBusy" required /></label>
      <label>补录备注（最多300字）<textarea v-model="backfillNote" aria-label="补录备注" maxlength="300" :disabled="busy || backfillBusy" /></label>
      <button :disabled="busy || backfillBusy || !backfillDate" type="submit">{{ backfillBusy ? '正在补录…' : '按历史收盘价补录快照' }}</button>
    </form>
    <p v-if="backfillError" role="alert" class="portfolio-error">{{ backfillError }}</p>
    <p v-if="backfillResult" data-testid="backfill-result">已补录 {{ beijingTime(backfillResult.generated_at) }} 的快照：净资产 {{ backfillResult.valuation.complete ? decimalLabel(backfillResult.valuation.net_asset_value) : '未覆盖' }}，{{ backfillResult.comparison.status === 'COMPARABLE' ? `与前一快照差额 ${signed(backfillResult.comparison.interval_pnl)}` : '为该币种首条快照' }}。</p>
    <div v-if="confirmation" class="portfolio-confirm">
      <strong>确认生成当前观察快照 · {{ confirmation.base_currency }}</strong>
      <p>确认后按服务端当前时间创建，不可指定历史时刻。报价来自不同市场的异步观察数据，汇率采用已归档日参考，并非实际成交汇率。冻结后历史快照不回写。</p>
      <p>备注：{{ confirmation.note || '无' }}</p>
      <p v-if="uncertain">提交结果尚不确定，表单已冻结。请重试同一请求以确认结果，避免重复创建。</p>
      <button :disabled="saving || archiveBusy" @click="state.confirmCreate">{{ saving ? '正在生成…' : uncertain ? '重试同一请求并确认结果' : '确认生成' }}</button>
      <button :disabled="busy" @click="state.cancelPreview">取消</button>
    </div>
    <p v-if="error" role="alert" class="portfolio-error">{{ error }}</p>
    <p v-if="loading">正在读取快照…</p>
    <p v-else-if="list && !list.items.length">当前基准币种尚无观察快照。</p>
    <template v-if="list">
      <div class="portfolio-scroll">
        <table>
          <thead><tr><th>生成时间（北京时间）</th><th>净资产总额</th><th>比较状态 / 区间差额</th><th>备注</th><th>详情</th></tr></thead><tbody>
            <tr v-for="item in list.items" :key="item.id"><td>{{ beijingTime(item.generated_at) }}<small>{{ item.kind === 'HISTORICAL_CLOSE_BACKFILL' ? '历史收盘补录' : '现时估值' }}</small><small>{{ item.id }}</small></td><td>{{ item.base_currency }} {{ item.complete ? decimalLabel(item.net_asset_value) : '未覆盖' }}<small v-if="!item.complete">已覆盖资产小计（非总资产） {{ decimalLabel(item.known_net_asset_value) }}</small></td><td>{{ snapshotStatusLabel(item.comparison_status) }}<small>{{ item.comparison_status === 'COMPARABLE' ? signed(item.interval_pnl) : '暂无可比差额' }}</small></td><td>{{ item.note || '无' }}</td><td><button :disabled="busy" @click="state.selectSnapshot(item.id)">查看冻结详情</button></td></tr>
          </tbody>
        </table>
      </div>
      <div class="snapshot-controls"><button :disabled="busy || loading || list.page <= 1" @click="state.changePage(list.page - 1)">上一页</button><span>第 {{ list.page }} 页，共 {{ list.total }} 条</span><button :disabled="busy || loading || list.page * list.page_size >= list.total" @click="state.changePage(list.page + 1)">下一页</button></div>
    </template>
    <p v-if="detailError" role="alert" class="portfolio-error">{{ detailError }}</p><p v-if="detailBusy">正在读取冻结详情…</p>
    <article v-if="detail" class="snapshot-detail">
      <h3>冻结详情 · {{ detail.base_currency }}</h3>
      <p>快照 {{ detail.id }}<small>生成时间（北京时间）{{ beijingTime(detail.generated_at) }} · UTC {{ detail.generated_at }}</small><small>估值核对时间（北京时间）{{ beijingTime(detail.valuation.checked_at) }}</small><small>备注 {{ detail.note || '无' }}</small></p>
      <div class="portfolio-metrics"><div>净资产总额<strong>{{ detail.valuation.complete ? decimalLabel(detail.valuation.net_asset_value) : '未覆盖' }}</strong></div><div>现金余额<strong>{{ decimalLabel(detail.valuation.cash_balance) }}</strong></div><div>市场价值<strong>{{ decimalLabel(detail.valuation.market_value) }}</strong></div></div>
      <p v-if="!detail.valuation.complete">已覆盖资产小计（非总资产）：现金 {{ decimalLabel(detail.valuation.known_cash_balance) }}；市值 {{ decimalLabel(detail.valuation.known_market_value) }}；净资产 {{ decimalLabel(detail.valuation.known_net_asset_value) }}</p>
      <p>账户覆盖 {{ detail.valuation.valued_accounts }} / {{ detail.valuation.total_accounts }}</p>
      <div class="snapshot-meta"><strong>冻结汇率状态 {{ detail.valuation.fx.status }}</strong><template v-if="detail.valuation.fx.batch"><span>批次 {{ detail.valuation.fx.batch.id }} · 参考日 {{ detail.valuation.fx.batch.reference_date }}</span><span>来源 {{ detail.valuation.fx.batch.source }} · {{ detail.valuation.fx.batch.source_url }}</span><span>抓取时间（UTC）{{ detail.valuation.fx.batch.fetched_at }} · 北京时间 {{ beijingTime(detail.valuation.fx.batch.fetched_at) }}</span><span>EUR 基准 CNY {{ decimalLabel(detail.valuation.fx.batch.eur_rates.CNY) }} · HKD {{ decimalLabel(detail.valuation.fx.batch.eur_rates.HKD) }} · USD {{ decimalLabel(detail.valuation.fx.batch.eur_rates.USD) }}</span></template><span v-else>无冻结汇率批次</span><span>冻结核对日龄 {{ detail.valuation.fx.age_days ?? '未知' }} 天</span><span v-for="warning in detail.valuation.fx.warnings" :key="warning">{{ warning }}</span></div>
      <div class="portfolio-scroll">
        <table>
          <thead><tr><th>账户</th><th>原币现金 / 市值 / 净资产</th><th>折算现金 / 市值 / 净资产</th><th>冻结汇率 / 覆盖</th><th>持仓与报价来源</th></tr></thead><tbody>
            <tr v-for="account in detail.valuation.accounts" :key="account.account_id">
              <td>{{ account.name }}<small>{{ account.account_id }} · {{ account.currency }} · {{ account.is_active ? '启用' : '已停用' }}</small></td><td>{{ decimalLabel(account.cash_balance) }} / {{ decimalLabel(account.market_value) }} / {{ decimalLabel(account.net_asset_value) }}<small>已知市值 {{ decimalLabel(account.known_market_value) }}</small></td><td>{{ decimalLabel(account.base_cash_balance) }} / {{ decimalLabel(account.base_market_value) }} / {{ decimalLabel(account.base_net_asset_value) }}<small>已知市值 {{ decimalLabel(account.base_known_market_value) }}</small></td><td>{{ account.fx_status }} · {{ decimalLabel(account.fx_rate_to_base) }}<small>{{ account.valued_positions }} / {{ account.total_positions }} · {{ account.complete ? '覆盖完整' : '覆盖不完整' }}</small><small v-for="warning in account.warnings" :key="warning">{{ warning }}</small></td>
              <td><div v-for="position in account.positions" :key="position.security_id" class="position"><strong>{{ position.symbol }} · {{ position.name }}</strong><small>原币 {{ position.currency }} · 数量 {{ decimalLabel(position.quantity) }} · 价格 {{ decimalLabel(position.price) }} · 市值 {{ decimalLabel(position.market_value) }}</small><small v-if="position.quote">冻结报价 {{ position.quote.source }} · {{ position.quote.quality_status }} · 延迟未知</small><details v-if="position.quote"><summary>冻结报价元数据</summary><pre>{{ JSON.stringify(position.quote, null, 2) }}</pre></details></div></td>
            </tr>
          </tbody>
        </table>
      </div>
      <h3>{{ snapshotStatusLabel(detail.comparison.status) }}</h3>
      <p v-if="detail.comparison.previous_snapshot_id">前一快照 <button :disabled="busy" @click="state.selectSnapshot(detail.comparison.previous_snapshot_id!)">{{ detail.comparison.previous_snapshot_id }}</button><small>点击读取同币种前一快照的冻结时间和详情。</small></p>
      <p v-if="detail.comparison.status === 'COMPARABLE'">区间观察差额 {{ detail.base_currency }} {{ signed(detail.comparison.interval_pnl) }} · 外部净资金流 {{ signed(detail.comparison.external_net_flow) }}</p><p v-else>暂无可比差额。</p>
      <p v-for="warning in [...(detail.warnings || []), ...(detail.valuation.warnings || []), ...(detail.comparison.warnings || [])]" :key="warning" class="muted">{{ warning }}</p>
      <div v-if="detail.comparison.flows?.length" class="portfolio-scroll"><table><thead><tr><th>资金流 / 账户</th><th>发生时间（北京时间）</th><th>带符号原币金额</th><th>带符号基准金额</th><th>汇率依据</th></tr></thead><tbody><tr v-for="flow in detail.comparison.flows" :key="flow.entry_id"><td>{{ flow.entry_id }}<small>{{ flow.account_id }}</small></td><td>{{ beijingTime(flow.occurred_at) }}</td><td>{{ flow.currency }} {{ signed(flow.native_amount) }}</td><td>{{ detail.base_currency }} {{ signed(flow.base_amount) }}</td><td>{{ flowBasis(flow.fx_basis) }}<small v-if="flow.fx_batch">批次 {{ flow.fx_batch.id }} · 参考日 {{ flow.fx_batch.reference_date }} · {{ flow.fx_batch.source }}<br>{{ flow.fx_batch.source_url }}<br>抓取时间（UTC）{{ flow.fx_batch.fetched_at }}</small></td></tr></tbody></table></div>
      <p v-if="detail.comparison.missing_fx_dates?.length">缺少历史参考日期（UTC）：<button v-for="date in detail.comparison.missing_fx_dates" :key="date" :disabled="busy" @click="referenceDate = date">{{ date }}</button></p>
      <small>冻结内容校验 {{ detail.payload_sha256 }}</small>
    </article>
    <section class="return-analysis" data-testid="portfolio-return-analysis">
      <h3>组合收益分析 · {{ baseCurrency }}</h3>
      <p class="muted">仅使用本币种完整、连续的手工观察快照；不是日终估值或正式业绩。TWR仅在区间内无外部入/出金时精确计算；MWR按冻结的入出金与快照净资产计算年化 XIRR。</p>
      <p v-if="returnsError" role="alert" class="portfolio-error">{{ returnsError }}</p>
      <p v-else-if="returnsLoading">正在计算观察区间收益…</p>
      <template v-else-if="returnsData">
        <div class="portfolio-metrics">
          <div>累计 TWR<strong>{{ returnsData.twr_status === 'AVAILABLE' ? percentLabel(returnsData.twr_cumulative) : returnStatus(returnsData.twr_status) }}</strong><small>{{ returnStatus(returnsData.twr_status) }}</small></div>
          <div>资金加权年化 MWR<strong>{{ returnsData.mwr_status === 'AVAILABLE' ? percentLabel(returnsData.mwr_annualized) : returnStatus(returnsData.mwr_status) }}</strong><small v-if="returnsData.mwr_from && returnsData.mwr_to">{{ beijingTime(returnsData.mwr_from) }} 至 {{ beijingTime(returnsData.mwr_to) }}</small></div>
          <div>纳入快照数<strong>{{ returnsData.snapshot_count }}</strong><small>按 {{ baseCurrency }} 分币种计算</small></div>
        </div>
        <div v-if="(returnsData.periods || []).length" class="portfolio-scroll">
          <table>
            <thead><tr><th>快照区间（北京时间）</th><th>区间盈亏</th><th>外部净流</th><th>TWR</th><th>状态</th></tr></thead>
            <tbody>
              <tr v-for="period in returnsData.periods || []" :key="period.to_snapshot_id"><td>{{ beijingTime(period.from_time) }} → {{ beijingTime(period.to_time) }}</td><td>{{ period.interval_pnl == null ? '未覆盖' : signed(period.interval_pnl) }}</td><td>{{ period.external_net_flow == null ? '未覆盖' : signed(period.external_net_flow) }}</td><td>{{ period.return_rate == null ? '—' : percentLabel(period.return_rate) }}</td><td>{{ returnStatus(period.status) }}</td></tr>
            </tbody>
          </table>
        </div>
        <p v-for="warning in returnsData.warnings" :key="warning" class="muted">{{ warning }}</p>
      </template>
    </section>
    <section class="snapshot-archive"><h3>历史日参考汇率归档</h3><p>显式获取指定 UTC 日期的日参考汇率。历史快照不回写，请创建新观察快照。</p><div class="snapshot-controls"><label>参考日期（UTC）<input v-model="referenceDate" type="date" min="1999-01-04" :max="new Date().toISOString().slice(0, 10)" :disabled="busy" /></label><button :disabled="busy || cooldown > 0 || !referenceDate" @click="state.archiveReference">{{ archiveBusy ? '正在归档…' : cooldown ? `获取历史日参考（${cooldown}s）` : '获取历史日参考并归档' }}</button></div><p v-if="archiveError" role="alert" class="portfolio-error">{{ archiveError }}</p><div v-if="archiveResult" class="snapshot-meta"><span>请求日期 {{ archiveResult.requested_date }} · 实际参考日 {{ archiveResult.batch.reference_date }} · 批次 {{ archiveResult.batch.id }}</span><span>来源 {{ archiveResult.batch.source }} · {{ archiveResult.batch.source_url }}</span><span>抓取时间（UTC）{{ archiveResult.batch.fetched_at }}</span><span v-for="warning in archiveResult.warnings" :key="warning">{{ warning }}</span><strong>历史快照不回写，请创建新观察快照。</strong></div></section>
  </section>
</template>
<style scoped>
.snapshots-panel,.snapshot-detail,.snapshot-archive,.return-analysis{display:grid;gap:14px;min-width:0}.return-analysis{border-top:1px solid #e6ebf1;padding-top:18px}.return-analysis h3,.return-analysis p{margin:0}.return-analysis td{overflow-wrap:anywhere}.snapshot-controls{display:flex;align-items:end;flex-wrap:wrap;gap:10px}.snapshot-controls label{min-width:100px}.snapshots-panel h2,.snapshots-panel h3,.snapshots-panel p{margin:0}.snapshot-detail,.snapshot-archive{border-top:1px solid #e6ebf1;padding-top:18px}.snapshot-meta{display:grid;gap:6px;background:#f8fafc;padding:12px;border-radius:6px;overflow-wrap:anywhere}.snapshots-panel td{overflow-wrap:anywhere;min-width:110px}.snapshots-panel small{display:block;overflow-wrap:anywhere}.position{padding:8px 0;border-bottom:1px solid #e6ebf1}.snapshots-panel pre{white-space:pre-wrap;overflow-wrap:anywhere;max-width:320px}.snapshots-panel .portfolio-confirm{display:grid;gap:10px}@media(max-width:600px){.snapshots-panel .portfolio-metrics{grid-template-columns:1fr}.snapshot-controls{align-items:stretch}.snapshot-controls label{flex:1}.snapshots-panel{padding:14px}}
</style>
