<script setup lang="ts">
import type { PortfolioAccount } from '../types'
import { useHistoricalLedger } from '../composables/useHistoricalLedger'
import { beijingTime, decimalLabel } from '../composables/format'
const props = defineProps<{ accounts: PortfolioAccount[]; selected?: string }>()
const { accountId, cutoff, view, customKnownAt, knownAt, result, loading, error, query } = useHistoricalLedger(props)
const tone = (value: string) => /^-?0(?:\.0*)?$/.test(value) ? '' : value.startsWith('-') ? 'portfolio-loss' : 'portfolio-profit'
</script>
<template>
  <section class="panel portfolio-panel historical-ledger">
    <h2>历史账本</h2>
    <p class="muted">按业务时间与录入知悉时间重放原币账本，不加载市场价格，不计算历史净资产或浮动盈亏。</p>
    <p class="muted">账户名称、证券名称和启停状态为当前资料。</p>
    <p v-if="!accounts.length" class="small-empty">尚无账户，可在创建账户后查询历史账本。</p>
    <form v-else class="portfolio-form" @submit.prevent="query">
      <div class="portfolio-fields">
        <label>账户（含停用账户）<select v-model="accountId"><option v-for="account in accounts" :key="account.id" :value="account.id">{{ account.name }} · {{ account.currency }}{{ account.is_active ? '' : ' · 已停用' }}</option></select></label>
        <label>业务截止时间（北京时间 GMT+8）<input v-model="cutoff" type="datetime-local" step="1" required /></label>
        <label>历史视图<select v-model="view"><option value="RECORDED">截至当时已录入</option><option value="RESTATED">按最新纠错重述</option></select></label>
      </div>
      <template v-if="view === 'RECORDED'">
        <p class="muted">默认知悉截止时间与业务截止时间一致，仅纳入截至当时已录入的记录。</p>
        <label class="portfolio-checkbox"><input v-model="customKnownAt" type="checkbox" />另设知悉截止时间</label>
        <label v-if="customKnownAt">知悉截止时间（北京时间 GMT+8，不早于业务截止）<input v-model="knownAt" type="datetime-local" step="1" required /></label>
      </template>
      <p v-else class="muted">使用当前已知的最新纠错重述截止时点的账本，不代表当时未经修正的原始记录。</p>
      <div><button type="submit" :disabled="loading || !accountId">{{ loading ? '正在查询…' : '查询历史账本' }}</button></div>
    </form>
    <p v-if="error" role="alert" class="portfolio-error">{{ error }}</p>
    <section v-if="result" class="historical-result">
      <h3>{{ result.summary.account.name }} · {{ result.summary.account.currency }}原币账本</h3>
      <p>视图：{{ result.view === 'RECORDED' ? '截至当时已录入' : '按最新纠错重述' }}</p>
      <p>实际业务截止：{{ beijingTime(result.cutoff) }}<br />实际知悉截止：{{ beijingTime(result.known_at) }}<br />生成核对时间：{{ beijingTime(result.summary.checked_at) }}</p>
      <p>资料口径：当前资料（{{ result.metadata_basis }}）；账户名称、证券名称和启停状态为当前资料。</p>
      <div class="portfolio-metrics">
        <div>现金余额<strong>{{ decimalLabel(result.summary.cash_balance) }}</strong></div>
        <div>持仓成本<strong>{{ decimalLabel(result.summary.total_cost) }}</strong></div>
        <div>累计已实现盈亏<strong :class="tone(result.summary.realized_pnl)">{{ decimalLabel(result.summary.realized_pnl) }}</strong></div>
        <div>累计分红<strong>{{ decimalLabel(result.summary.dividend_income) }}</strong></div>
        <div>独立费用<strong>{{ decimalLabel(result.summary.standalone_fees) }}</strong></div>
        <div>外部净入金<strong>{{ decimalLabel(result.summary.external_net_flow) }}</strong></div>
        <div>内部净划入<strong>{{ decimalLabel(result.summary.internal_net_flow) }}</strong></div>
      </div>
      <p v-for="warning in result.warnings" :key="warning" role="status">{{ warning }}</p>
      <p v-for="warning in result.summary.warnings" :key="warning" role="status">{{ warning }}</p>
      <h3>截止时点持仓数量与成本</h3>
      <div class="portfolio-scroll"><table><thead><tr><th>证券（当前资料）</th><th>数量</th><th>成本</th><th>平均成本</th></tr></thead><tbody><tr v-for="position in result.summary.positions" :key="position.security_id"><td>{{ position.symbol }}<small>{{ position.name }} · {{ position.currency }}</small></td><td>{{ decimalLabel(position.quantity) }}</td><td>{{ decimalLabel(position.total_cost) }}</td><td>{{ decimalLabel(position.average_cost) }}</td></tr></tbody></table></div>
      <p v-if="!result.summary.positions.length">该截止条件下无持仓记录。</p>
      <h3>重放审计</h3>
      <p>纳入 {{ result.included_entry_ids.length }} 条 · 纠错排除 {{ result.reversed_entry_ids.length }} 条 · 晚录排除 {{ result.excluded_late_entry_count }} 条</p>
      <p class="audit-hash">SHA-256：{{ result.audit_sha256 }}</p><p>重放策略：{{ result.policy_version }}</p>
      <details><summary>查看纳入与纠错排除的记录 ID</summary><p>纳入：{{ result.included_entry_ids.join('、') || '无' }}</p><p>纠错排除：{{ result.reversed_entry_ids.join('、') || '无' }}</p></details>
    </section>
  </section>
</template>
<style scoped>
.historical-ledger,.historical-result{min-width:0}.historical-result{margin-top:24px}.audit-hash,details{overflow-wrap:anywhere}.portfolio-scroll{overflow-x:auto;max-width:100%}table{min-width:640px}.historical-ledger p{overflow-wrap:anywhere}
</style>
