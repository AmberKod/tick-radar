<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { NIcon } from 'naive-ui'
import { Compass } from 'lucide-vue-next'
import { marketStateLabels, type QuoteDTO } from '../../market/types'
import { nextActionFor, CHANGE_ALERT_PCT } from '../nextAction'

const props = defineProps<{ quotes: QuoteDTO[]; ruleCounts?: Record<string, number> }>()

const qualityLabels: Record<string, string> = {
  MARKET_CLOSED: '休市报价',
  STALE: '数据滞后',
  UNAVAILABLE: '报价不可用',
  INVALID: '报价无效',
  UNKNOWN: '时效未知',
}

const rows = computed(() =>
  props.quotes.map(quote => ({
    quote,
    action: nextActionFor(quote, props.ruleCounts?.[quote.symbol] ?? 0),
  })),
)

const blockedCount = computed(() => rows.value.filter(row => row.action.tone === 'blocked').length)
const actionCount = computed(() => rows.value.filter(row => row.action.tone === 'action').length)

function changeText(quote: QuoteDTO) {
  const pct = Number(quote.change_percent)
  if (!Number.isFinite(pct)) return '—'
  return `${pct > 0 ? '+' : ''}${quote.change_percent}%`
}

function changeClass(quote: QuoteDTO) {
  const pct = Number(quote.change_percent)
  if (!Number.isFinite(pct) || pct === 0) return ''
  return pct > 0 ? 'price-up' : 'price-down'
}
</script>

<template>
  <section class="panel business-panel na-board" data-testid="watchlist-next-action">
    <header class="na-head">
      <div class="na-title">
        <NIcon :component="Compass" size="16" class="na-icon" />
        <div>
          <h3>观察摘要：变化 · 状态 · 下一步</h3>
          <p class="na-sub">
            只根据报价时效与涨跌幅映射产品内动作，不预测涨跌、不构成买卖建议；异动观察阈值 {{ CHANGE_ALERT_PCT }}%。
          </p>
        </div>
      </div>
      <div class="na-counts">
        <span class="tr-pill" :class="actionCount ? 'warn' : 'neutral'">需复核 {{ actionCount }}</span>
        <span class="tr-pill" :class="blockedCount ? 'up' : 'neutral'">数据受阻 {{ blockedCount }}</span>
      </div>
    </header>

    <div class="table-scroll">
      <table class="data-table na-table">
        <thead>
          <tr>
            <th>标的</th>
            <th>变化（今日）</th>
            <th>状态</th>
            <th>下一步</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in rows" :key="row.quote.symbol" :data-testid="`next-action-${row.quote.symbol}`">
            <td>
              <strong>{{ row.quote.symbol }}</strong>
              <small>{{ row.quote.name || '—' }}</small>
            </td>
            <td class="tr-num" :class="changeClass(row.quote)">
              <strong>{{ changeText(row.quote) }}</strong>
              <small>{{ row.quote.price ?? '—' }} {{ row.quote.currency }}</small>
            </td>
            <td>
              <span>{{ marketStateLabels[row.quote.market_state || 'UNKNOWN'] }}</span>
              <small>{{ qualityLabels[row.quote.quality_status] || row.quote.quality_status }}</small>
            </td>
            <td>
              <span class="na-action" :class="`tone-${row.action.tone}`">{{ row.action.text }}</span>
              <small class="na-hint">{{ row.action.hint }}</small>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-if="!rows.length" class="small-empty">添加证券后，这里会给出「变化 / 状态 / 下一步」三段观察摘要。</p>
    <p class="na-foot">
      需要更细的阈值与冷却设置？前往
      <RouterLink to="/alerts">预警与通知</RouterLink>
      配置价格穿越、涨跌幅、指标信号或复合规则。
    </p>
  </section>
</template>

<style scoped>
.na-board { display: grid; gap: 12px; }
.na-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap; }
.na-title { display: flex; gap: 8px; align-items: flex-start; }
.na-icon { color: var(--tr-brand); margin-top: 2px; }
.na-head h3 { margin: 0; font-size: 14px; }
.na-sub { font-size: 12px; color: var(--tr-text-muted); margin-top: 3px; line-height: 1.6; }
.na-counts { display: flex; gap: 8px; flex-wrap: wrap; }
.na-table td { vertical-align: top; }
.na-table small { display: block; font-size: 11px; color: var(--tr-text-muted); margin-top: 2px; }
.price-up strong { color: var(--tr-up); }
.price-down strong { color: var(--tr-down); }
.na-action { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; font-weight: 600; }
.na-action.tone-action { background: var(--tr-warn-soft); color: var(--tr-warn); }
.na-action.tone-wait { background: var(--tr-brand-soft); color: var(--tr-brand); }
.na-action.tone-blocked { background: var(--tr-up-soft); color: var(--tr-up); }
.na-hint { max-width: 420px; line-height: 1.55; }
.na-foot { font-size: 12px; color: var(--tr-text-secondary); }
.na-foot a { color: var(--tr-brand); }
</style>
