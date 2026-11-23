<script setup lang="ts">
import { computed, onMounted } from 'vue'
import { decimalLabel, beijingTime } from '../composables/format'
import { useConsolidated } from '../composables/useConsolidated'
import type { ConsolidatedCurrency } from '../types/consolidated'

const state = useConsolidated()
const { baseCurrency, valuation, fx, history, historyOpen, valuationBusy, fxBusy, historyBusy, valuationError, fxError, historyError, fxCooldownRemaining } = state
const fxStatus = (status: string | undefined) => ({ REFERENCE: '日参考汇率', STALE: '已过期', UNAVAILABLE: '不可用' }[status || ''] || '不可用')
const accountFxStatus = (status: string) => ({ IDENTITY: '同币种恒等', REFERENCE: '日参考汇率', STALE: '汇率已过期', UNAVAILABLE: '不可用' }[status] || status)
const activeFx = computed(() => valuation.value?.fx || fx.value)
onMounted(() => { void state.refreshAll() })
</script>
<template>
  <section class="panel consolidated-panel portfolio-panel">
    <header class="consolidated-heading">
      <div><h2>统一币种观察估值</h2><p class="muted">当前时点参考折算；各市场数据异步，属于观察报价，非实时成交价。不展示累计收益、当日盈亏或汇兑损益。</p></div>
      <div class="consolidated-controls">
        <label>基准币种<select :value="baseCurrency" aria-label="估值基准币种" @change="state.selectCurrency(($event.target as HTMLSelectElement).value as ConsolidatedCurrency)"><option value="CNY">CNY</option><option value="HKD">HKD</option><option value="USD">USD</option></select></label>
        <button :disabled="valuationBusy" @click="state.refreshValuation">{{ valuationBusy ? '正在读取估值…' : '刷新估值' }}</button>
        <button :disabled="fxBusy || fxCooldownRemaining > 0" @click="state.fetchLatestFx">{{ fxBusy ? '正在获取日参考…' : fxCooldownRemaining ? `获取最新日参考汇率（${fxCooldownRemaining}s）` : '获取最新日参考汇率' }}</button>
      </div>
    </header>
    <p v-if="valuationError" role="alert" class="consolidated-error">估值读取失败：{{ valuationError }}</p>
    <p v-if="fxError" role="alert" class="consolidated-error">日参考汇率更新失败，保留此前已显示的数据：{{ fxError }}</p>
    <p v-if="valuationBusy && !valuation" class="small-empty">正在读取统一估值…</p>
    <template v-if="valuation">
      <div class="consolidated-metrics">
        <div><span>净资产总额 · {{ valuation.base_currency }}</span><strong>{{ valuation.complete ? decimalLabel(valuation.net_asset_value) : '未覆盖' }}</strong><small>{{ valuation.complete ? '覆盖完整' : '估值不完整，净资产总额未覆盖' }}</small></div>
        <div><span>现金余额</span><strong>{{ decimalLabel(valuation.cash_balance) }}</strong></div>
        <div><span>市场价值</span><strong>{{ decimalLabel(valuation.market_value) }}</strong></div>
        <div><span>账户覆盖</span><strong>{{ valuation.valued_accounts }} / {{ valuation.total_accounts }}</strong></div>
      </div>
      <p v-if="!valuation.complete" class="covered-subtotal">已覆盖资产小计（非总资产） · {{ valuation.base_currency }}：现金 {{ decimalLabel(valuation.known_cash_balance) }}；已知市值 {{ decimalLabel(valuation.known_market_value) }}；已知净资产 {{ decimalLabel(valuation.known_net_asset_value) }}</p>
      <p class="muted">估值核对时间 {{ beijingTime(valuation.checked_at) }} · 当前总额仅在所有账户完整覆盖时展示。</p>
      <p v-for="warning in valuation.warnings" :key="warning" class="consolidated-warning">{{ warning }}</p>
      <div class="fx-meta">
        <strong>汇率状态：{{ fxStatus(activeFx?.status) }}</strong>
        <template v-if="activeFx?.batch">
          <span>估值汇率批次 {{ activeFx.batch.id }}</span><span>参考日 {{ activeFx.batch.reference_date }}</span><span>抓取时间（UTC）{{ activeFx.batch.fetched_at }} · 北京时间 {{ beijingTime(activeFx.batch.fetched_at) }}</span><span>当前日龄 {{ activeFx.age_days ?? '未知' }} 天</span><span>来源 {{ activeFx.batch.source }}</span><span>来源地址 {{ activeFx.batch.source_url }}</span>
        </template>
        <template v-else><span>暂无汇率批次；可先查看同币种账户估值，再显式获取最新日参考汇率。</span></template>
        <span v-for="warning in activeFx?.warnings || []" :key="warning" class="consolidated-warning">{{ warning }}</span>
      </div>
      <details class="history" :open="historyOpen" @toggle="state.openHistory(($event.target as HTMLDetailsElement).open)">
        <summary>汇率历史批次</summary>
        <p v-if="historyError" role="alert" class="consolidated-error">{{ historyError }}</p>
        <p v-if="historyBusy">正在读取汇率历史…</p>
        <template v-if="history">
          <div v-for="batch in history.items" :key="batch.id" class="history-item"><strong>{{ batch.reference_date }}</strong><span>{{ batch.source }}<small>批次 {{ batch.id }}</small></span><span>抓取时间（UTC）{{ batch.fetched_at }}</span><span>EUR 基准汇率：CNY {{ decimalLabel(batch.eur_rates.CNY) }} · HKD {{ decimalLabel(batch.eur_rates.HKD) }} · USD {{ decimalLabel(batch.eur_rates.USD) }}</span></div>
          <div class="history-controls"><button :disabled="historyBusy || history.page <= 1" @click.prevent="state.loadHistory(history.page - 1)">上一页</button><span>第 {{ history.page }} 页，共 {{ history.total }} 条</span><button :disabled="historyBusy || history.page * history.page_size >= history.total" @click.prevent="state.loadHistory(history.page + 1)">下一页</button></div>
        </template>
      </details>
      <div class="portfolio-scroll consolidated-scroll">
        <table>
          <thead><tr><th>账户</th><th>原币现金 / 市值 / 净资产</th><th>折算现金 / 市值 / 净资产</th><th>折算汇率</th><th>覆盖持仓</th><th>账户状态</th></tr></thead>
          <tbody>
            <tr v-for="account in valuation.accounts" :key="account.account_id">
              <td>{{ account.name }}<small>{{ account.currency }} · {{ account.is_active ? '启用' : '已停用' }}</small></td>
              <td>现金 {{ decimalLabel(account.cash_balance) }}<small>市值 {{ decimalLabel(account.market_value) }}（已知 {{ decimalLabel(account.known_market_value) }}）</small><small>净资产 {{ decimalLabel(account.net_asset_value) }}</small></td>
              <td>{{ valuation.base_currency }} {{ decimalLabel(account.base_cash_balance) }}<small>市值 {{ decimalLabel(account.base_market_value) }}</small><small>净资产 {{ decimalLabel(account.base_net_asset_value) }}</small></td>
              <td>{{ accountFxStatus(account.fx_status) }}<small>{{ decimalLabel(account.fx_rate_to_base) }}</small></td>
              <td>{{ account.valued_positions }} / {{ account.total_positions }}<small>{{ account.complete ? '覆盖完整' : '覆盖不完整' }}</small></td>
              <td>{{ account.is_active ? '启用账户' : '停用账户（仍计入汇总）' }}<details v-if="account.warnings?.length || account.positions.length"><summary>估值说明与持仓</summary><p v-for="warning in account.warnings" :key="warning">{{ warning }}</p><div v-for="position in account.positions" :key="position.security_id" class="position-note">{{ position.symbol }} · {{ position.name }}<small>原币市值 {{ decimalLabel(position.market_value) }} · {{ position.currency }}</small><small v-if="position.quote">报价来源 {{ position.quote.source }} · {{ position.quote.quality_status }} · 延迟未知</small></div></details></td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="!valuation.accounts.length" class="small-empty">暂无账户估值。</p>
    </template>
    <p v-else-if="!valuationBusy && !valuationError" class="small-empty">尚未加载估值。选择基准币种并刷新；获取最新日参考汇率是独立操作。</p>
  </section>
</template>
<style scoped>
.consolidated-panel{display:grid;gap:16px;min-width:0}.consolidated-heading{display:flex;justify-content:space-between;align-items:flex-start;gap:18px;min-width:0}.consolidated-heading h2{margin:0}.consolidated-heading p{max-width:680px}.consolidated-controls{display:flex;align-items:end;justify-content:flex-end;flex-wrap:wrap;gap:8px;min-width:0}.consolidated-controls label{display:grid;gap:5px}.consolidated-controls select{min-width:90px}.consolidated-metrics{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}.consolidated-metrics>div{padding:14px;border:1px solid #e6ebf1;border-radius:8px;min-width:0}.consolidated-metrics span,.consolidated-metrics small{display:block;color:#64748b}.consolidated-metrics strong{display:block;font-size:20px;margin:8px 0;overflow-wrap:anywhere}.consolidated-metrics small{font-size:12px}.covered-subtotal{padding:12px;background:#f8fafc;border-radius:6px;overflow-wrap:anywhere}.consolidated-error{color:#a32432;overflow-wrap:anywhere}.consolidated-warning{color:#76571b;overflow-wrap:anywhere}.fx-meta{display:flex;flex-wrap:wrap;gap:8px 16px;padding:12px;background:#f8fafc;border-radius:6px;overflow-wrap:anywhere}.fx-meta>*{min-width:0}.history{padding:10px 0}.history-item{display:grid;grid-template-columns:120px 1fr 1fr 2fr;gap:8px;padding:9px 0;border-bottom:1px solid #e6ebf1;overflow-wrap:anywhere}.history-controls{display:flex;gap:12px;align-items:center;margin-top:10px}.consolidated-scroll{min-width:0}.consolidated-scroll table{min-width:940px}.consolidated-scroll td{min-width:110px;overflow-wrap:anywhere}.consolidated-scroll details{min-width:120px}.position-note{padding:8px 0;border-top:1px solid #e6ebf1;overflow-wrap:anywhere}.position-note small{display:block}.small-empty{color:#64748b}@media(max-width:760px){.consolidated-heading{display:grid}.consolidated-controls{justify-content:flex-start}.consolidated-metrics{grid-template-columns:repeat(2,minmax(0,1fr))}.history-item{grid-template-columns:1fr}.consolidated-panel{overflow:hidden}}
</style>
