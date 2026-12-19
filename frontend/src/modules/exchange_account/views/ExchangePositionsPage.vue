<script setup lang="ts">
/** Bitget / 币安合约账户只读持仓页。
 *
 * 只读展示 USDT 永续持仓、账户摘要（币安另含现货余额）：数值为平台原文，不补零、
 * 不换算盈亏/保证金口径，不提供任何下单、撤单、划转或提币入口；凭据在系统设置页加密维护。
 * 顶部切换交易所，选择持久化在本地；两所凭据、缓存与快照互相独立。
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { NAlert, NButton } from 'naive-ui'
import { errorMessage } from '../../../shared/api/client'
import { beijingTime } from '../../portfolio/composables/format'
import * as api from '../api'
import {
  accountModeLabels,
  qualityLabels,
  venueLabels,
  type ExchangePositionDTO,
  type ExchangePositionsResponse,
  type ExchangeVenue,
} from '../types'

const VENUE_KEY = 'tick-radar:exchange-account:venue'

function readVenue(): ExchangeVenue {
  try {
    return localStorage.getItem(VENUE_KEY) === 'BINANCE' ? 'BINANCE' : 'BITGET'
  } catch {
    return 'BITGET'
  }
}

const venue = ref<ExchangeVenue>(readVenue())

function selectVenue(next: ExchangeVenue) {
  if (venue.value === next) return
  venue.value = next
  try {
    localStorage.setItem(VENUE_KEY, next)
  } catch {
    // 本地存储不可用时仅保留本次会话的选择
  }
  data.value = null
  void load()
}

const data = ref<ExchangePositionsResponse | null>(null)
const error = ref('')
const loading = ref(false)
const refreshing = ref(false)
let revision = 0
let controller: AbortController | undefined

const positions = computed(() => data.value?.positions ?? [])
const spotBalances = computed(() => data.value?.spot_balances ?? [])
const venueLabel = computed(() => venueLabels[venue.value])
const account = computed(() => data.value?.account ?? null)
const disclosure = computed(() => data.value?.disclosure || '')
const warnings = computed(() => data.value?.warnings ?? [])
const checkedAt = computed(() => (data.value ? beijingTime(data.value.checked_at) : '—'))
const receivedAt = computed(() => (data.value ? time(data.value.received_at) : '—'))
const cacheAge = computed(() => {
  const value = data.value?.cache_age_seconds
  return value == null || !Number.isFinite(value) ? '' : `缓存龄 ${value.toFixed(1)} 秒`
})
const needsSetup = computed(() => data.value?.error?.code === 'NOT_CONFIGURED')
const accountModeLabel = computed(() =>
  data.value ? accountModeLabels[data.value.account_mode] : '—',
)
const riskRate = computed(() => account.value?.crossed_risk_rate ?? account.value?.margin_ratio ?? null)
const marginText = (item: ExchangePositionDTO): string =>
  text(item.margin_size ?? item.position_balance)

async function load(forceRefresh = false) {
  const current = ++revision
  controller?.abort()
  controller = new AbortController()
  error.value = ''
  loading.value = !forceRefresh
  refreshing.value = forceRefresh
  try {
    const response = forceRefresh
      ? await api.refreshPositions(venue.value, { signal: controller.signal })
      : await api.getPositions(venue.value, { signal: controller.signal })
    if (current !== revision) return
    if (!response || !Array.isArray(response.positions)) {
      throw new Error('持仓响应格式异常，请重试。')
    }
    if (response.venue !== venue.value) return
    data.value = response
  } catch (cause) {
    if (current !== revision) return
    error.value = errorMessage(cause)
  } finally {
    if (current === revision) {
      loading.value = false
      refreshing.value = false
    }
  }
}

function text(value: string | null | undefined): string {
  return value == null || value === '' ? '—' : value
}

function time(value: string | null | undefined): string {
  if (!value) return '—'
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? value : beijingTime(value)
}

function sideLabel(side: ExchangePositionDTO['hold_side']): string {
  return side === 'long' ? '多' : '空'
}

function marginModeLabel(value: string | null): string {
  if (value === 'crossed' || value === 'cross') return '全仓'
  if (value === 'isolated') return '逐仓'
  return text(value)
}

function posModeLabel(value: string | null): string {
  if (value === 'one_way_mode') return '单向持仓'
  if (value === 'hedge_mode') return '双向持仓'
  return text(value)
}

function pnlClass(value: string | null | undefined): string {
  if (value == null || value.trim() === '' || !Number.isFinite(Number(value))) return ''
  const number = Number(value)
  return number > 0 ? 'price-up' : number < 0 ? 'price-down' : ''
}

onMounted(() => { void load() })
onBeforeUnmount(() => { ++revision; controller?.abort() })
</script>

<template>
  <div class="business-page positions-page" data-testid="positions-page">
    <section class="page-heading">
      <div>
        <h1>合约持仓</h1>
      </div>
      <div class="toolbar positions-head-actions">
        <div class="venue-switch" role="tablist" aria-label="交易所" data-testid="positions-venue-switch">
          <button
            v-for="item in (['BITGET', 'BINANCE'] as ExchangeVenue[])"
            :key="item"
            type="button"
            role="tab"
            class="venue-tab"
            :class="{ active: venue === item }"
            :aria-selected="venue === item"
            :data-testid="`positions-venue-${item.toLowerCase()}`"
            @click="selectVenue(item)"
          >
            {{ venueLabels[item] }}
          </button>
        </div>
        <NButton size="small" :loading="loading" :disabled="loading || refreshing" @click="load()">读取持仓</NButton>
        <NButton type="primary" size="small" :loading="refreshing" :disabled="loading || refreshing" data-testid="positions-refresh" @click="load(true)">强制刷新</NButton>
      </div>
    </section>

    <NAlert v-if="disclosure" type="warning" class="positions-disclosure" data-testid="positions-disclosure">{{ disclosure }}</NAlert>
    <NAlert v-if="error" type="error" data-testid="positions-error">{{ error }}</NAlert>

    <NAlert v-if="data?.error" type="error" data-testid="positions-provider-error">
      {{ data.error.code }}：{{ data.error.message }}
      <template v-if="needsSetup">，请前往 <RouterLink to="/settings">系统设置</RouterLink> 填写 {{ venueLabel }} 只读 API 凭据。</template>
    </NAlert>

    <section class="panel business-panel" data-testid="positions-account">
      <h2>账户摘要 <small>{{ venueLabel }} · {{ accountModeLabel }} · USDT 保证金 · 平台原文 · {{ checkedAt }}</small></h2>
      <div v-if="account" class="account-grid">
        <article class="account-card">
          <span>账户权益（平台原文）</span>
          <strong data-testid="account-equity">{{ text(account.account_equity) }}</strong>
        </article>
        <article class="account-card">
          <span>可用余额（USDT）</span>
          <strong data-testid="account-available">{{ text(account.available) }}</strong>
        </article>
        <article class="account-card">
          <span>未实现盈亏（平台原文）</span>
          <strong :class="pnlClass(account.unrealized_pl)" data-testid="account-unrealized">{{ text(account.unrealized_pl) }}</strong>
        </article>
        <article class="account-card">
          <span>风险率（平台原文）</span>
          <strong>{{ text(riskRate) }}</strong>
        </article>
        <article class="account-card">
          <span>USDT 权益</span>
          <strong>{{ text(account.usdt_equity) }}</strong>
        </article>
        <article class="account-card">
          <span>最大可转出</span>
          <strong>{{ text(account.max_transfer_out) }}</strong>
        </article>
        <article v-if="account.position_value != null" class="account-card">
          <span>持仓价值（平台原文）</span>
          <strong>{{ text(account.position_value) }}</strong>
        </article>
        <article v-if="account.mmr != null" class="account-card">
          <span>维持保证金 MMR</span>
          <strong>{{ text(account.mmr) }}</strong>
        </article>
      </div>
      <p v-else class="muted">{{ data?.configured ? '未返回 USDT 保证金账户摘要。' : '尚未读取到账户摘要。' }}</p>
    </section>

    <section v-if="venue === 'BINANCE'" class="panel business-panel" data-testid="positions-spot-panel">
      <h2>现货余额 <small>{{ spotBalances.length }} 个币种 · 平台原文 · 可用与冻结均为 0 的币种不展示</small></h2>
      <p class="muted">来自币安现货账户的只读余额；不含币股（Tokenized Stock）的权益归属信息，未做估值换算。</p>
      <div v-if="spotBalances.length" class="table-scroll">
        <table class="data-table spot-table">
          <thead>
            <tr><th>币种</th><th>可用</th><th>冻结</th></tr>
          </thead>
          <tbody>
            <tr v-for="item in spotBalances" :key="item.asset" data-testid="spot-balance-row">
              <td><strong>{{ item.asset }}</strong></td>
              <td>{{ text(item.free) }}</td>
              <td>{{ text(item.locked) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else class="small-empty" data-testid="positions-spot-empty">
        {{ loading ? '正在读取现货余额…' : error || data?.error || !data ? '未读取到现货余额。' : '当前账户没有非零现货余额。' }}
      </p>
    </section>

    <section class="panel business-panel" data-testid="positions-panel">
      <h2>永续持仓 <small>{{ positions.length }} 个持仓 · 接收 {{ receivedAt }} {{ cacheAge }}</small></h2>
      <p class="muted">数值为平台原文，未做保证金、盈亏或强平口径换算；缺失字段显示「—」，不补零、不伪造持仓。</p>
      <ul v-if="warnings.length" class="positions-warnings">
        <li v-for="warning in warnings" :key="warning">{{ warning }}</li>
      </ul>
      <div v-if="positions.length" class="table-scroll">
        <table class="data-table positions-table">
          <thead>
            <tr>
              <th>合约</th><th>方向</th><th>持仓量</th><th>可用</th><th>开仓均价</th><th>标记价</th>
              <th>未实现盈亏</th><th>杠杆</th><th>保证金</th><th>强平价</th><th>模式</th><th>开仓时间</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in positions" :key="`${item.symbol}-${item.hold_side}`" data-testid="position-row">
              <td>
                <strong>{{ item.symbol }}</strong>
                <small>{{ item.margin_coin }} 保证金</small>
              </td>
              <td>
                <span class="side-pill" :class="item.hold_side === 'long' ? 'side-long' : 'side-short'">{{ sideLabel(item.hold_side) }}</span>
                <small>{{ item.hold_side }}</small>
              </td>
              <td>{{ text(item.total) }}</td>
              <td>{{ text(item.available) }}</td>
              <td>{{ text(item.open_price_avg) }}<small v-if="item.break_even_price != null">保本 {{ item.break_even_price }}</small></td>
              <td>{{ text(item.mark_price) }}</td>
              <td :class="pnlClass(item.unrealized_pl)" data-testid="position-unrealized">
                {{ text(item.unrealized_pl) }}
                <small v-if="item.profit_rate != null">盈亏率 {{ item.profit_rate }}</small>
              </td>
              <td>{{ item.leverage != null ? `${item.leverage}x` : '—' }}</td>
              <td>{{ marginText(item) }}</td>
              <td>{{ text(item.liquidation_price) }}</td>
              <td>{{ marginModeLabel(item.margin_mode) }}<small v-if="item.pos_mode">{{ posModeLabel(item.pos_mode) }}</small></td>
              <td>{{ time(item.open_time_utc) }}<small v-if="item.c_time_raw">cTime {{ item.c_time_raw }}</small></td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else class="small-empty" data-testid="positions-empty">
        {{
          loading
            ? `正在读取 ${venueLabel} 持仓快照…`
            : needsSetup
              ? `尚未配置 ${venueLabel} 只读 API 凭据，请前往系统设置页填写。`
              : error || data?.error || !data
                ? `暂未读取到 ${venueLabel} 持仓快照，请查看上方提示后重试。`
                : `当前 ${venueLabel} 账户没有 USDT 永续持仓。`
        }}
      </p>
      <p class="muted">数据状态：{{ data ? qualityLabels[data.quality_status] : '—' }} · 来源 {{ data?.source ?? '—' }} · 只读展示，不含交易能力。</p>
    </section>
  </div>
</template>

<style scoped>
.positions-head-actions { margin-bottom: 0; gap: 10px; }
.venue-switch { display: inline-flex; padding: 3px; border-radius: 8px; background: var(--tr-surface-soft); border: 1px solid var(--tr-border); }
.venue-tab { padding: 3px 12px; border: 0; border-radius: 6px; background: transparent; color: var(--tr-text-muted); font-size: 12px; font-weight: 600; cursor: pointer; }
.venue-tab.active { background: var(--tr-surface, #fff); color: var(--tr-text); box-shadow: 0 1px 2px rgba(0, 0, 0, 0.08); }
.spot-table { min-width: 360px; }
.positions-disclosure { line-height: 1.8; }
.positions-warnings { margin: 0 0 14px; padding-left: 18px; color: #8a6d1b; font-size: 12px; line-height: 1.9; }
.account-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; }
.account-card { padding: 12px 14px; border-radius: 10px; background: var(--tr-surface-soft); border: 1px solid var(--tr-border); display: grid; gap: 6px; }
.account-card span { font-size: 11px; color: var(--tr-text-muted); }
.account-card strong { font-size: 16px; color: var(--tr-text); font-variant-numeric: tabular-nums; }
.positions-table { min-width: 1080px; }
.side-pill { display: inline-block; padding: 1px 7px; border-radius: 4px; font-size: 11px; font-weight: 600; }
.side-long { color: #b54b41; background: #fdecec; }
.side-short { color: #16804a; background: #e8f6ee; }
.price-up { color: #d03050; }
.price-down { color: #16804a; }
</style>
