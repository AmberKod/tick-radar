<script setup lang="ts">
import { beijingTime, decimalLabel } from '../composables/format'
import { beijingLedgerNow } from '../composables/useHistoricalLedger'
import { usePortfolioClose } from '../composables/usePortfolioClose'

const { cutoff, view, customKnownAt, knownAt, baseCurrency, result, loading, error, query } = usePortfolioClose()
const statusLabels = { EMPTY: '空组合', INCOMPLETE: '覆盖不完整', DATA_OBSERVED: '已观察到数据' }
const securityLabels = { CHECKED: '已检查', LIMIT_EXCEEDED: '超过证券上限，未覆盖', TIME_BUDGET_EXCEEDED: '超过时间预算，未覆盖', IDENTITY_INVALID: '证券身份无效' }
const previewLabels = { CALENDAR_UNKNOWN: '日历未覆盖', WAITING_CLOSE: '业务截止时尚未收市', HISTORY_DATE_UNAVAILABLE: '日线尚未开放', PRICE_MISSING: '缺少目标日收盘条目', SOURCE_UNAVAILABLE: '来源暂不可用', CLOSE_OBSERVED: '已观察到收盘条目' }
const fxLabels = { NOT_REQUIRED: '无需换汇', ARCHIVED_REFERENCE: '归档参考批次', MISSING: '缺少汇率归档批次' }
</script>

<template>
  <section class="panel portfolio-panel portfolio-close">
    <h2>组合预检</h2>
    <p class="muted">同一业务截止的只读观察，不输出历史 NAV，不生成或提交正式快照。</p>
    <p class="muted">元资料采用当前信息；账户范围为知悉时点前已录入的账户，停用账户仍纳入。最多 100 个账户、10 只去重证券；超过上限或时间预算的项目为未覆盖，不按 0 处理。</p>
    <p class="muted">各市场日期取统一业务截止时点在当地的日期；若截止时尚未收市，即使现在已收市仍阻塞。</p>
    <form class="portfolio-form" novalidate @submit.prevent="query">
      <div class="portfolio-fields">
        <label>业务截止（北京时间）<input v-model="cutoff" name="cutoff" type="datetime-local" step="1" min="1900-01-01T00:00:00" :max="beijingLedgerNow()" required /></label>
        <label>账本视图<select v-model="view" name="view"><option value="RECORDED">RECORDED · 当时已录入</option><option value="RESTATED">RESTATED · 最新纠错</option></select></label>
        <label>基准币<select v-model="baseCurrency" name="base_currency"><option>CNY</option><option>HKD</option><option>USD</option></select></label>
        <template v-if="view === 'RECORDED'">
          <label class="portfolio-checkbox"><input v-model="customKnownAt" name="custom_known_at" type="checkbox" />指定知悉截止（可选）</label>
          <label v-if="customKnownAt">知悉截止（北京时间）<input v-model="knownAt" name="known_at" type="datetime-local" step="1" :min="cutoff" :max="beijingLedgerNow()" required /></label>
        </template>
      </div>
      <p class="muted">RECORDED 未指定知悉截止时取业务截止；RESTATED 使用当前知悉范围，不发送 known_at。</p>
      <div><button type="submit" :disabled="loading">{{ loading ? '正在预检…' : '查询组合预检' }}</button></div>
    </form>
    <p v-if="error" class="portfolio-error" role="alert">{{ error }}</p>
    <section v-if="result" class="close-result" aria-label="组合预检结果">
      <div class="close-status"><strong role="status">{{ statusLabels[result.status] }} · {{ result.status }}</strong><span class="close-badge">正式快照条件未完成</span></div>
      <dl class="close-facts">
        <div><dt>业务截止（北京时间）</dt><dd>{{ beijingTime(result.cutoff) }}</dd></div>
        <div><dt>知悉截止（北京时间）</dt><dd>{{ beijingTime(result.known_at) }}</dd></div>
        <div><dt>视图 / 基准币</dt><dd>{{ result.view }} / {{ result.base_currency }}</dd></div>
        <div><dt>检验时点（北京时间）</dt><dd>{{ beijingTime(result.checked_at) }}</dd></div>
        <div><dt>数据覆盖</dt><dd>{{ result.data_complete ? '已覆盖（仅观察）' : '未完整覆盖' }}</dd></div>
        <div><dt>去重证券 / 已检查 / 上限</dt><dd>{{ result.total_securities }} / {{ result.checked_securities }} / {{ result.security_limit }}</dd></div>
        <div><dt>不在知悉范围的账户数</dt><dd>{{ result.excluded_account_count }}</dd></div>
      </dl>
      <section aria-label="账户原币账本">
        <h3>账户原币账本</h3>
        <p v-if="!result.accounts.length">无纳入账户。</p>
        <article v-for="item in result.accounts" :key="item.account.id" class="close-card">
          <h4>{{ item.account.name }} · {{ item.account.currency }}</h4>
          <p>{{ item.status === 'REPLAYED' ? '账本已重放' : '账本无效，余额和持仓未覆盖' }} · {{ item.status }}</p>
          <p v-if="item.reason || item.error_code" class="portfolio-error">{{ item.error_code }} {{ item.reason }}</p>
          <dl class="close-facts">
            <div><dt>原币现金</dt><dd>{{ decimalLabel(item.cash_balance) }} {{ item.account.currency }}</dd></div>
            <div><dt>原币成本</dt><dd>{{ decimalLabel(item.total_cost) }} {{ item.account.currency }}</dd></div>
          </dl>
          <small>纳入流水 {{ item.included_entry_count }} · 已冲销 {{ item.reversed_entry_count }} · 晚录排除 {{ item.excluded_late_entry_count }} · 已录入拆并股 {{ item.recorded_split_count }}</small>
          <ul v-if="item.positions?.length" aria-label="持仓数量和原币成本">
            <li v-for="position in item.positions" :key="position.security_id">{{ position.symbol }} {{ position.name }} · 数量 {{ decimalLabel(position.quantity) }} · 原币成本 {{ decimalLabel(position.total_cost) }} {{ position.currency }}</li>
          </ul>
          <small>账本审计 SHA-256：{{ item.audit_sha256 || '未覆盖' }}</small>
        </article>
      </section>
      <section aria-label="去重证券覆盖">
        <h3>去重证券覆盖</h3>
        <p v-if="!result.securities.length">无去重证券条目；未覆盖项目不按零价格计入。</p>
        <article v-for="security in result.securities" :key="security.security_id" class="close-card">
          <h4>{{ security.symbol }} · {{ security.exchange }} · {{ security.currency }}</h4>
          <p>{{ securityLabels[security.status] }} · {{ security.status }}</p>
          <p v-if="security.reason" class="portfolio-error">{{ security.reason }}</p>
          <template v-if="security.preview">
            <p>{{ previewLabels[security.preview.status] }} · {{ security.preview.status }}：{{ security.preview.reason }}</p>
            <dl class="close-facts">
              <div><dt>市场当地目标日期</dt><dd>{{ security.preview.valuation_date }}</dd></div>
              <div><dt>实际价格日期</dt><dd>{{ security.preview.price_date || '未覆盖' }}<span v-if="security.preview.carried_forward">（休市沿用）</span></dd></div>
              <div><dt>实际会话开市（北京时间）</dt><dd>{{ beijingTime(security.preview.session_open) }}</dd></div>
              <div><dt>实际会话收市（北京时间）</dt><dd>{{ beijingTime(security.preview.session_close) }}</dd></div>
              <div><dt>未复权收盘条目</dt><dd>{{ decimalLabel(security.preview.close) }} {{ security.preview.currency }}</dd></div>
              <div><dt>来源</dt><dd>{{ security.preview.source || '未覆盖' }}</dd></div>
              <div><dt>来源核对时点（北京时间）</dt><dd>{{ beijingTime(security.preview.source_checked_at) }}</dd></div>
              <div><dt>预检时点（北京时间）</dt><dd>{{ beijingTime(security.preview.checked_at) }}</dd></div>
              <div><dt>日历依据 / 版本</dt><dd>{{ security.preview.calendar_basis }} / {{ security.preview.calendar_version }}</dd></div>
            </dl>
            <details v-if="security.preview.warnings?.length" class="source-notes">
              <summary>查看来源与口径说明（{{ security.preview.warnings.length }} 项）</summary>
              <ul><li v-for="(warning, index) in security.preview.warnings" :key="index">{{ warning }}</li></ul>
            </details>
          </template>
          <p v-else>收盘条目与会话：未覆盖。</p>
        </article>
      </section>
      <section aria-label="汇率归档覆盖">
        <h3>汇率归档</h3>
        <p>{{ fxLabels[result.fx.status] }} · {{ result.fx.status }} · 所需币种：{{ result.fx.required_currencies?.join('、') || '无' }}</p>
        <p class="muted">按业务截止的 UTC 日期选择不晚于该日期、最多回溯 7 天且已在知悉截止前归档的参考批次；基准币仅用于判断汇率覆盖，不计算折算金额。</p>
        <dl v-if="result.fx.batch" class="close-facts">
          <div><dt>批次 ID / 参考日期</dt><dd>{{ result.fx.batch.id }} / {{ result.fx.batch.reference_date }}</dd></div>
          <div><dt>归档时点（北京时间）</dt><dd>{{ beijingTime(result.fx.batch.fetched_at) }}</dd></div>
          <div><dt>来源 / 枢轴币</dt><dd>{{ result.fx.batch.source }} / {{ result.fx.batch.pivot_currency }}</dd></div>
          <div><dt>来源地址</dt><dd>{{ result.fx.batch.source_url }}</dd></div>
        </dl>
        <p v-else>{{ result.fx.status === 'NOT_REQUIRED' ? '无需汇率批次。' : '汇率批次未覆盖。' }}</p>
      </section>
      <section aria-label="组合阻塞项">
        <h3>阻塞项</h3>
        <ul v-if="result.blockers.length"><li v-for="(blocker, index) in result.blockers" :key="index">{{ blocker.code }}：{{ blocker.reason }}<small v-if="blocker.account_id || blocker.security_id">账户 {{ blocker.account_id || '—' }} · 证券 {{ blocker.security_id || '—' }}</small></li></ul>
        <p v-else>无数据覆盖阻塞项；正式快照条件仍未完成。</p>
      </section>
      <details v-if="result.warnings?.length" class="source-notes">
        <summary>查看组合预检口径（{{ result.warnings.length }} 项）</summary>
        <ul aria-label="组合预检提示"><li v-for="(warning, index) in result.warnings" :key="index">{{ warning }}</li></ul>
      </details>
      <small>元资料依据 {{ result.metadata_basis }} · 账本政策 {{ result.ledger_policy }} · 会话政策 {{ result.session_policy }}</small>
      <small>输入 SHA-256：{{ result.input_sha256 }}</small>
    </section>
  </section>
</template>

<style scoped>
.portfolio-close,.close-result,.close-card{min-width:0;overflow-wrap:anywhere}.close-result{margin-top:24px;border-top:1px solid #e6ebf1;padding-top:16px}.close-result>section{margin-top:24px}.close-status{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center}.close-badge{border-radius:6px;padding:4px 8px;background:#fff4da;color:#69480f}.close-facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,240px),1fr));gap:12px}.close-facts>div,.close-card{padding:10px 12px;border:1px solid #e6ebf1;border-radius:6px}.close-card{margin-top:12px}.close-card h4{margin:4px 0}.close-facts dt{color:#52647b}.close-facts dd{margin:6px 0 0;font-variant-numeric:tabular-nums}.portfolio-close ul{padding-left:20px}.portfolio-close input,.portfolio-close select{min-width:0}.source-notes{margin-top:12px}.source-notes summary{cursor:pointer;color:#405671;padding:6px 0}.source-notes summary:focus-visible{outline:2px solid #345fe0;outline-offset:3px;border-radius:3px}@media(max-width:600px){.portfolio-close .portfolio-fields{grid-template-columns:minmax(0,1fr)}}
</style>
