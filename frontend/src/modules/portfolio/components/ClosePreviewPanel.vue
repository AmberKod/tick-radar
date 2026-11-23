<script setup lang="ts">
import { beijingTime, decimalLabel } from '../composables/format'
import { beijingToday, useClosePreview } from '../composables/useClosePreview'
import type { ClosePreviewExchange, ClosePreviewStatus } from '../types/closePreview'

const { symbol, exchange, valuationDate, result, loading, error, query } = useClosePreview()
const exchanges: ClosePreviewExchange[] = ['SSE', 'SZSE', 'BSE', 'HKEX', 'NASDAQ', 'NYSE', 'AMEX']
const statusLabels: Record<ClosePreviewStatus, string> = {
  CALENDAR_UNKNOWN: '日历未覆盖',
  WAITING_CLOSE: '尚未收市',
  HISTORY_DATE_UNAVAILABLE: '日线尚未开放',
  PRICE_MISSING: '缺少目标日收盘条目',
  SOURCE_UNAVAILABLE: '来源暂不可用',
  CLOSE_OBSERVED: '已观察到收盘条目',
}
const marketTimeZones: Record<ClosePreviewExchange, string> = {
  SSE: 'Asia/Shanghai',
  SZSE: 'Asia/Shanghai',
  BSE: 'Asia/Shanghai',
  HKEX: 'Asia/Hong_Kong',
  NASDAQ: 'America/New_York',
  NYSE: 'America/New_York',
  AMEX: 'America/New_York',
}

function marketTime(value: string | null | undefined, venue: ClosePreviewExchange): string {
  if (!value) return '未知'
  const date = new Date(value)
  if (!Number.isFinite(date.getTime())) return '未知'
  const timeZone = marketTimeZones[venue]
  const local = date.toLocaleString('zh-CN', { timeZone, hourCycle: 'h23' })
  const offset = new Intl.DateTimeFormat('en', { timeZone, timeZoneName: 'shortOffset' })
    .formatToParts(date).find(part => part.type === 'timeZoneName')?.value
  return offset ? `${local} ${offset}` : local
}
</script>

<template>
  <section class="panel portfolio-panel close-preview">
    <h2>日终预检</h2>
    <p class="muted">指定日期会话与未复权收盘条目核对；只读观察，不生成日终快照。</p>
    <form class="portfolio-form" novalidate @submit.prevent="query">
      <div class="portfolio-fields">
        <label>
          标准证券代码
          <input v-model="symbol" name="symbol" type="text" placeholder="CN:600519 / HK:00700 / US:AAPL" maxlength="40" autocomplete="off" required />
        </label>
        <label>
          估值日期（YYYY-MM-DD）
          <input v-model="valuationDate" name="valuation_date" type="date" min="1900-01-01" :max="beijingToday()" required />
        </label>
        <label>
          交易所（美股必选）
          <select v-model="exchange" name="exchange">
            <option value="">自动推断（仅 A 股、港股）</option>
            <option v-for="venue in exchanges" :key="venue" :value="venue">{{ venue }}</option>
          </select>
        </label>
      </div>
      <div><button type="submit" :disabled="loading">{{ loading ? '正在查询…' : '查询日终预检' }}</button></div>
    </form>

    <p v-if="error" role="alert" class="portfolio-error">{{ error }}</p>
    <p v-if="error" class="muted">未复权收盘价：未覆盖</p>
    <section v-if="result" class="close-result" aria-label="日终预检结果">
      <div class="close-status">
        <strong role="status">{{ statusLabels[result.status] }}</strong>
        <span v-if="result.formal_snapshot_ready === false" class="close-badge">正式快照条件未完成</span>
      </div>
      <p>{{ result.reason }}</p>
      <dl class="close-facts">
        <div><dt>证券</dt><dd>{{ result.symbol }}</dd></div>
        <div><dt>交易所</dt><dd>{{ result.exchange }}</dd></div>
        <div><dt>估值日期</dt><dd>{{ result.valuation_date }}</dd></div>
        <div><dt>实际价格日期</dt><dd>{{ result.price_date || '未覆盖' }}<span v-if="result.carried_forward">（休市沿用）</span></dd></div>
        <div><dt>未复权收盘价</dt><dd>{{ decimalLabel(result.close) }}</dd></div>
        <div><dt>币种</dt><dd>{{ result.currency }}</dd></div>
        <div>
          <dt>实际会话开市</dt>
          <dd>当地 {{ marketTime(result.session_open, result.exchange) }}<br />北京 {{ beijingTime(result.session_open) }}</dd>
        </div>
        <div>
          <dt>实际会话收市</dt>
          <dd>当地 {{ marketTime(result.session_close, result.exchange) }}<br />北京 {{ beijingTime(result.session_close) }}</dd>
        </div>
        <div><dt>日历依据</dt><dd>{{ result.calendar_basis }}</dd></div>
        <div><dt>日历版本</dt><dd>{{ result.calendar_version }}</dd></div>
        <div><dt>来源</dt><dd>{{ result.source || '未覆盖' }}</dd></div>
        <div><dt>来源查询时点（北京时间）</dt><dd>{{ beijingTime(result.source_checked_at) }}</dd></div>
        <div><dt>检验时点（北京时间）</dt><dd>{{ beijingTime(result.checked_at) }}</dd></div>
        <div><dt>输入 SHA-256</dt><dd>{{ result.input_sha256 || '未覆盖' }}</dd></div>
      </dl>
      <ul v-if="result.warnings?.length" aria-label="预检提示">
        <li v-for="(warning, index) in result.warnings" :key="index">{{ warning }}</li>
      </ul>
    </section>
  </section>
</template>

<style scoped>
.close-preview, .close-result { min-width: 0; overflow-wrap: anywhere; }
.close-result { margin-top: 24px; border-top: 1px solid #e6ebf1; padding-top: 16px; }
.close-status { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 12px; }
.close-badge { border-radius: 6px; padding: 4px 8px; background: #fff4da; color: #69480f; }
.close-facts { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 240px), 1fr)); gap: 12px; }
.close-facts > div { padding: 10px 12px; border: 1px solid #e6ebf1; border-radius: 6px; }
.close-facts dt { color: #52647b; }
.close-facts dd { margin: 6px 0 0; font-variant-numeric: tabular-nums; }
</style>
