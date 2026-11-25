<script setup lang="ts">
import {
  assetClassLabels,
  availabilityFields,
  fieldStatusLabels,
  productLabels,
  qualityLabels,
  sourceLabels,
  venueLabels,
  type ExchangeQuoteDTO,
  type FieldStatus,
} from '../types'

const props = defineProps<{ quotes: ExchangeQuoteDTO[]; emptyText?: string; selectedSymbol?: string }>()
const emit = defineEmits<{ select: [symbol: string] }>()

function text(value?: string | null): string {
  return value == null || value === '' ? '—' : value
}
function statusOf(quote: ExchangeQuoteDTO, key: string): FieldStatus | null {
  return quote.field_availability?.[key] ?? null
}
function availabilityText(quote: ExchangeQuoteDTO, key: string): string {
  const status = statusOf(quote, key)
  // 矩阵缺项不推断为「可用」，明确显示未标注。
  return status ? fieldStatusLabels[status] : '未标注'
}
function missingNote(quote: ExchangeQuoteDTO, key: string): string {
  const status = statusOf(quote, key)
  return status && status !== 'AVAILABLE' ? fieldStatusLabels[status] : ''
}
function time(value?: string | null): string {
  if (!value) return '—'
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? value : `${parsed.toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })} GMT+8`
}
function cacheAge(value?: number | null): string {
  return value == null || !Number.isFinite(value) ? '' : `缓存龄 ${value.toFixed(1)} 秒`
}
function changeClass(value?: string | null): string {
  if (value == null || value.trim() === '' || !Number.isFinite(Number(value))) return ''
  const number = Number(value)
  return number > 0 ? 'price-up' : number < 0 ? 'price-down' : ''
}
</script>

<template>
  <div class="table-scroll exchange-quote-scroll">
    <table class="data-table exchange-quote-table">
      <thead>
        <tr>
          <th>标的</th><th>场所 / 产品</th><th>最新价</th><th>指数 / 标记</th><th>资金费率 / 24h 涨跌</th>
          <th>24h 高 / 低</th><th>源端时点（原文）</th><th>接收 / 缓存龄</th><th>状态</th>
        </tr>
      </thead>
      <tbody>
        <template v-for="quote in props.quotes" :key="quote.symbol">
          <tr>
            <td>
              <strong>{{ quote.symbol }}</strong>
              <small>{{ assetClassLabels[quote.asset_class] }} · {{ sourceLabels[quote.source] }}</small>
              <button
                type="button"
                class="cx-kline-link"
                :class="{ active: props.selectedSymbol === quote.symbol }"
                :data-testid="`cx-kline-${quote.symbol}`"
                :aria-label="`查看 ${quote.symbol} 的 K 线`"
                @click="emit('select', quote.symbol)"
              >
                {{ props.selectedSymbol === quote.symbol ? '收起 K 线' : 'K 线' }}
              </button>
            </td>
            <td>{{ venueLabels[quote.venue] }}<small>{{ productLabels[quote.product] }} · {{ quote.venue_symbol }}</small></td>
            <td class="price-cell" data-testid="exchange-price">{{ text(quote.price) }}<small v-if="missingNote(quote, 'price')">{{ missingNote(quote, 'price') }}</small></td>
            <td>
              {{ text(quote.index_price) }} / {{ text(quote.mark_price) }}
              <small v-if="missingNote(quote, 'index_price') || missingNote(quote, 'mark_price')">
                指数：{{ availabilityText(quote, 'index_price') }} · 标记：{{ availabilityText(quote, 'mark_price') }}
              </small>
            </td>
            <td>
              {{ text(quote.funding_rate_raw) }} / <span :class="changeClass(quote.change_24h_raw)">{{ text(quote.change_24h_raw) }}</span>
              <small>源端口径未核验</small>
              <small v-if="missingNote(quote, 'funding_rate_raw') || missingNote(quote, 'change_24h_raw')">
                资金费率：{{ availabilityText(quote, 'funding_rate_raw') }} · 涨跌：{{ availabilityText(quote, 'change_24h_raw') }}
              </small>
            </td>
            <td>{{ text(quote.high_24h) }} / {{ text(quote.low_24h) }}</td>
            <td>
              {{ text(quote.source_time_raw) }}
              <small>字段 {{ quote.source_time_field || '—' }} · 时区与语义未核验</small>
            </td>
            <td>{{ time(quote.received_at) }}<small>{{ cacheAge(quote.cache_age_seconds) }}</small></td>
            <td>
              <span>7×24 · 无收盘概念</span>
              <small>{{ qualityLabels[quote.quality_status] }}</small>
              <small>延迟状态未知</small>
              <small v-if="quote.location_restricted">当前出口存在地域限制</small>
              <small v-if="quote.error" class="quote-error">{{ quote.error.code }}：{{ quote.error.message }}</small>
            </td>
          </tr>
          <tr class="availability-row">
            <td colspan="9">
              <div class="availability-list" data-testid="field-availability">
                <span class="availability-title">字段可用性</span>
                <span v-for="field in availabilityFields" :key="field.key" class="availability-item" :data-field="field.key">
                  {{ field.label }}：{{ availabilityText(quote, field.key) }}
                </span>
              </div>
            </td>
          </tr>
        </template>
      </tbody>
    </table>
  </div>
  <p v-if="!props.quotes.length" class="small-empty">{{ emptyText || '暂无可显示的币股观察报价。' }}</p>
</template>

<style scoped>
.exchange-quote-table { min-width: 980px; }
.exchange-quote-table .price-cell { font-weight: 600; color: #263750; }
.availability-row td { padding-top: 0; border-top: none; background: #fcfdff; }
.availability-list { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 14px; font-size: 11px; color: #6c788c; }
.availability-title { font-weight: 600; color: #5f6c81; }
.availability-item { white-space: nowrap; }
.quote-error { color: #b54b41; overflow-wrap: anywhere; }
.cx-kline-link { display: inline-block; margin-top: 6px; padding: 3px 9px; border: 1px solid #2f6fd0; border-radius: 3px; background: #fff; color: #2f6fd0; font-size: 11px; cursor: pointer; }
.cx-kline-link.active { background: #2f6fd0; color: #fff; }
.price-up { color: #d03050; }
.price-down { color: #16804a; }
</style>
