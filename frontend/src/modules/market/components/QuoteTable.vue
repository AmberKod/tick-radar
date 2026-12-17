<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { marketStateLabels, type QuoteDTO, type SparklineItem, type SparklinePoint } from '../types'
import { collectionAgeLabel, sourceAgeLabel, sourceStatusLabel, sourceTimeText, type QuoteFreshnessFields } from '../quoteFreshness'
import QuoteSparkline from './QuoteSparkline.vue'
const props = defineProps<{ quotes: QuoteDTO[]; emptyText?: string; sparklines?: Record<string, SparklineItem>; sparklinePoints?: number }>()
function sparklineFor(symbol: string) { return props.sparklines?.[symbol] }
function sparklinePointsOf(symbol: string): SparklinePoint[] { return props.sparklines?.[symbol]?.points ?? [] }
type QuoteWithFreshness = QuoteDTO & QuoteFreshnessFields
const quotesWithFreshness = computed(() => props.quotes as QuoteWithFreshness[])
// 只标注实际取数来源；备用源不代表实时性或授权通过。
const sourceLabels: Record<string, string> = {
  futu_openapi: '富途 OpenAPI',
  usmart_openapi: 'uSMART SG',
  tencent_public: '腾讯公开',
  sina_public: '新浪公开',
  tdx: '通达信',
  finnhub_rest: 'Finnhub REST',
  finnhub_ws: 'Finnhub 实时流',
}
function hasKnownSourceTime(item: QuoteWithFreshness) {
  return item.market !== 'US' || item.timestamp_timezone_basis === 'UTC_EXPLICIT'
}
function statusLabel(quote: QuoteDTO) {
  if (quote.quality_status === 'MARKET_CLOSED') return '休市报价'
  if (quote.quality_status === 'STALE') return quote.error ? `数据滞后 · 上次请求失败：${quote.error.message}（${quote.error.code}）` : '数据滞后'
  if (quote.quality_status === 'UNAVAILABLE' || quote.quality_status === 'INVALID') return quote.error?.message || '报价不可用'
  return '时效未知'
}
function time(value?: string | null) {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : `${date.toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })} GMT+8`
}
</script>
<template>
  <div class="table-scroll market-table-scroll"><table class="data-table market-table"><thead><tr><th>证券</th><th>最新价</th><th>涨跌</th><th>涨跌幅</th><th v-if="sparklines">近{{ sparklinePoints || 20 }}日</th><th>状态</th><th>报价来源 / 时间</th><th>采集时间</th></tr></thead><tbody><tr v-for="item in quotesWithFreshness" :key="item.symbol"><td><strong>{{ item.symbol }}</strong><small>{{ item.name || '—' }} · {{ item.currency }}</small><RouterLink class="history-kline-link" :data-testid="`history-kline-${item.symbol}`" title="查看该标的历史日线 / 15分钟K线与指标" :to="{ path: '/market/history', query: { symbol: item.symbol } }">历史K线</RouterLink></td><td class="price-cell">{{ item.price ?? '—' }}</td><td :class="item.change == null ? '' : Number(item.change) > 0 ? 'price-up' : Number(item.change) < 0 ? 'price-down' : ''">{{ item.change ?? '—' }}</td><td :class="item.change_percent == null ? '' : Number(item.change_percent) > 0 ? 'price-up' : Number(item.change_percent) < 0 ? 'price-down' : ''">{{ item.change_percent == null ? '—' : `${item.change_percent}%` }}</td><td v-if="sparklines" class="sparkline-cell" data-testid="quote-sparkline"><QuoteSparkline v-if="sparklinePointsOf(item.symbol).length" :points="sparklinePointsOf(item.symbol)" :symbol="item.symbol" :change-percent="sparklineFor(item.symbol)?.period_change_percent ?? null" /><small v-else class="sparkline-missing" :title="sparklineFor(item.symbol)?.error?.message || '近 N 日收盘暂不可用'">—</small></td><td><span :title="[item.market_state_reason, item.market_state_basis].filter(Boolean).join(' · ')">{{ marketStateLabels[item.market_state || 'UNKNOWN'] }}</span><small>{{ statusLabel(item) }}</small><small>{{ !hasKnownSourceTime(item) ? '源端时效未知' : sourceStatusLabel(item.source_time_status, item.source_age_seconds) || '' }}</small><small v-if="item.delay_status === 'UNKNOWN'">延迟状态未知</small></td><td><span data-testid="quote-source">{{ sourceLabels[item.source] ?? item.source }}</span><small v-if="item.source === 'finnhub_ws'" class="ws-live-tag" data-testid="quote-ws-live" title="来自 Finnhub WebSocket 逐笔实时推流">WS</small><small v-if="item.fallback_used" class="fallback-tag" data-testid="quote-fallback" title="主源未返回可用报价，已按标的降级到备用源；不代表实时性或授权通过">备用源</small><small>{{ sourceTimeText(item.market, item.market_timestamp, item.source_time_raw, item.timestamp_timezone_basis) }}</small><small v-if="hasKnownSourceTime(item)">{{ sourceAgeLabel(item.source_age_seconds) || '源端时效未知' }}</small></td><td>{{ time(item.received_at) }}<small>{{ collectionAgeLabel(item.cache_age_seconds) || '' }}</small></td></tr></tbody></table></div>
  <p v-if="!quotes.length" class="small-empty">{{ emptyText || '暂无可显示的报价。' }}</p>
</template>
<style scoped>
.price-up { color: #d03050; }
.price-down { color: #16804a; }
.fallback-tag { display: inline-block; margin-left: 6px; padding: 0 5px; border: 1px solid #c9a227; border-radius: 3px; color: #8a6d1b; font-size: 11px; }
.ws-live-tag { display: inline-block; margin-left: 6px; padding: 0 5px; border: 1px solid #16804a; border-radius: 3px; color: #16804a; background: #edf8f2; font-size: 11px; font-weight: 600; }
.history-kline-link { display: inline-block; margin-top: 6px; padding: 3px 9px; border: 1px solid #2f6fd0; border-radius: 3px; color: #2f6fd0; background: #fff; font-size: 11px; text-decoration: none; white-space: nowrap; }
.history-kline-link:hover { background: #2f6fd0; color: #fff; }
.sparkline-cell { width: 108px; text-align: center; }
.sparkline-missing { color: #94a3b8; }
</style>
