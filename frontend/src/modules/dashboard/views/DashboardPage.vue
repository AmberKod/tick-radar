<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { NButton, NIcon } from 'naive-ui'
import {
  RefreshCw,
  ArrowUpRight,
  Sparkles,
  Bell,
  Clock,
  Wallet,
  CandlestickChart,
  Coins,
  TrendingUp,
} from 'lucide-vue-next'
import { decimalLabel, beijingTime } from '../../portfolio/composables/format'
import type { ConsolidatedCurrency, ConsolidatedValuationResponse } from '../../portfolio/types/consolidated'
import type { Group, Item } from '../../watchlist/types'
import type { AlertEventPage, AlertRuleList } from '../../alerts/types'
import type { ScheduleList } from '../../alerts/types/schedules'
import type { NotificationInboxPage } from '../../notifications/types'
import {
  getDashboardCalendar,
  getDashboardEvents,
  getDashboardGroupItems,
  getDashboardGroups,
  getDashboardInbox,
  getDashboardQuotes,
  getDashboardRules,
  getDashboardSchedules,
  getDashboardValuation,
  type DashboardCalendarItem,
  type DashboardQuoteItem,
} from '../api'
import QuickStarterModal from '../components/QuickStarterModal.vue'

const baseCurrency = ref<ConsolidatedCurrency>('CNY')
const loading = ref(false)
const refreshedAt = ref('')
const starterOpen = ref(false)

const valuation = ref<ConsolidatedValuationResponse | null>(null)
const calendar = ref<DashboardCalendarItem[]>([])
const groups = ref<Group[]>([])
const activeGroupId = ref('')
const groupItems = ref<Item[]>([])
const quotes = ref<DashboardQuoteItem[]>([])
const rules = ref<AlertRuleList | null>(null)
const events = ref<AlertEventPage | null>(null)
const schedules = ref<ScheduleList | null>(null)
const inbox = ref<NotificationInboxPage | null>(null)
const partialErrors = ref<string[]>([])

let controller: AbortController | undefined
let revision = 0

const currencySymbol: Record<ConsolidatedCurrency, string> = { CNY: '¥', HKD: 'HK$', USD: '$' }

const marketCards = computed(() => {
  const find = (ex: string) => calendar.value.find(item => item.exchange === ex)
  const label = (state?: string) => ({
    REGULAR_SESSION: '交易中',
    LUNCH_BREAK: '午休',
    PRE_MARKET: '盘前',
    AFTER_HOURS: '盘后',
    OVERNIGHT_SESSION: '夜盘',
    OUTSIDE_REGULAR_SESSION: '常规外',
    MARKET_CLOSED: '休市',
    UNKNOWN: '未知',
  }[state || 'UNKNOWN'] || '未知')
  const sse = find('SSE')
  const hkex = find('HKEX')
  const nasdaq = find('NASDAQ')
  return [
    { key: 'CN', name: 'A股 · 沪深', state: sse?.state || 'UNKNOWN', stateText: label(sse?.state), next: sse?.next_open },
    { key: 'HK', name: '港股 · HKEX', state: hkex?.state || 'UNKNOWN', stateText: label(hkex?.state), next: hkex?.next_open },
    { key: 'US', name: '美股 · NASDAQ', state: nasdaq?.state || 'UNKNOWN', stateText: label(nasdaq?.state), next: nasdaq?.next_open },
    { key: 'CX', name: '币股 · 永续观察', state: 'ALWAYS_OPEN', stateText: '7×24 观察', next: null },
  ]
})

const enabledRulesCount = computed(() => (rules.value?.items || []).filter(item => item.enabled).length)
const enabledSchedulesCount = computed(() => (schedules.value?.items || []).filter(item => item.enabled).length)
const unreadCount = computed(() => inbox.value?.unread_count ?? 0)
const isEmptyWorkspace = computed(() => !loading.value && groups.value.length === 0 && (valuation.value?.total_accounts ?? 0) === 0)

const navDisplay = computed(() => {
  if (!valuation.value) return '—'
  if (valuation.value.complete && valuation.value.net_asset_value != null) {
    return `${currencySymbol[baseCurrency.value]}${decimalLabel(valuation.value.net_asset_value)}`
  }
  if (valuation.value.known_net_asset_value != null) {
    return `${currencySymbol[baseCurrency.value]}${decimalLabel(valuation.value.known_net_asset_value)}`
  }
  return '—'
})

const cashDisplay = computed(() => {
  const v = valuation.value
  if (!v) return '—'
  const raw = v.cash_balance ?? v.known_cash_balance
  return raw != null ? `${currencySymbol[baseCurrency.value]}${decimalLabel(raw)}` : '—'
})

const marketValDisplay = computed(() => {
  const v = valuation.value
  if (!v) return '—'
  const raw = v.market_value ?? v.known_market_value
  return raw != null ? `${currencySymbol[baseCurrency.value]}${decimalLabel(raw)}` : '—'
})

const positionPct = computed(() => {
  const v = valuation.value
  if (!v) return null
  const nav = Number(v.net_asset_value ?? v.known_net_asset_value ?? 0)
  const mv = Number(v.market_value ?? v.known_market_value ?? 0)
  if (!Number.isFinite(nav) || nav <= 0 || !Number.isFinite(mv)) return null
  return Math.max(0, Math.min(100, Math.round((mv / nav) * 1000) / 10))
})

function quoteRowFor(item: Item): DashboardQuoteItem | undefined {
  return quotes.value.find(q => q.symbol === item.security.symbol)
}

function directionClass(changePct?: string | null): string {
  if (!changePct) return 'neutral'
  const n = Number(changePct)
  if (!Number.isFinite(n) || n === 0) return 'neutral'
  return n > 0 ? 'up' : 'down'
}

function formatPct(value?: string | null): string {
  if (value == null || value === '') return '—'
  const n = Number(value)
  if (!Number.isFinite(n)) return '—'
  return `${n > 0 ? '+' : ''}${n.toFixed(2)}%`
}

async function loadGroupQuotes(groupId: string, signal: AbortSignal, current: number) {
  if (!groupId) {
    groupItems.value = []
    quotes.value = []
    return
  }
  const itemsRes = await getDashboardGroupItems(groupId, { signal })
  if (signal.aborted || current !== revision) return
  groupItems.value = itemsRes.items
  const symbols = itemsRes.items.slice(0, 12).map(item => item.security.symbol)
  if (!symbols.length) {
    quotes.value = []
    return
  }
  try {
    const qRes = await getDashboardQuotes(symbols, { signal })
    if (signal.aborted || current !== revision) return
    quotes.value = qRes.quotes
  } catch {
    if (signal.aborted || current !== revision) return
    quotes.value = []
  }
}

async function switchGroup(groupId: string) {
  activeGroupId.value = groupId
  const current = ++revision
  controller?.abort()
  const request = new AbortController()
  controller = request
  try {
    await loadGroupQuotes(groupId, request.signal, current)
  } catch {
    // 局部自选加载失败不影响总览其余卡片
  }
}

async function refreshAll() {
  const current = ++revision
  controller?.abort()
  const request = new AbortController()
  controller = request
  loading.value = true
  partialErrors.value = []
  const errors: string[] = []

  const [calRes, valRes, grpRes, ruleRes, evtRes, schRes, inboxRes] = await Promise.allSettled([
    getDashboardCalendar({ signal: request.signal }),
    getDashboardValuation(baseCurrency.value, { signal: request.signal }),
    getDashboardGroups({ signal: request.signal }),
    getDashboardRules({ signal: request.signal }),
    getDashboardEvents({ signal: request.signal }),
    getDashboardSchedules({ signal: request.signal }),
    getDashboardInbox({ signal: request.signal }),
  ])

  if (request.signal.aborted || current !== revision) return

  if (calRes.status === 'fulfilled') calendar.value = calRes.value.statuses
  else errors.push('市场日历')

  if (valRes.status === 'fulfilled') valuation.value = valRes.value
  else errors.push('资产估值')

  if (grpRes.status === 'fulfilled') {
    groups.value = grpRes.value.groups
    if (!groups.value.some(g => g.id === activeGroupId.value)) {
      activeGroupId.value = groups.value[0]?.id || ''
    }
    if (activeGroupId.value) {
      await loadGroupQuotes(activeGroupId.value, request.signal, current)
    } else {
      groupItems.value = []
      quotes.value = []
    }
  } else {
    errors.push('自选分组')
  }

  if (ruleRes.status === 'fulfilled') rules.value = ruleRes.value
  if (evtRes.status === 'fulfilled') events.value = evtRes.value
  if (schRes.status === 'fulfilled') schedules.value = schRes.value
  if (inboxRes.status === 'fulfilled') inbox.value = inboxRes.value

  if (request.signal.aborted || current !== revision) return
  partialErrors.value = errors
  refreshedAt.value = new Date().toISOString()
  loading.value = false
}

function selectCurrency(currency: ConsolidatedCurrency) {
  if (baseCurrency.value === currency) return
  baseCurrency.value = currency
  void refreshAll()
}

onMounted(() => { void refreshAll() })
onBeforeUnmount(() => { ++revision; controller?.abort() })
</script>

<template>
  <div class="business-page dashboard-page" data-testid="dashboard-page">
    <section class="dash-header">
      <div>
        <div class="eyebrow">WORKBENCH OVERVIEW</div>
        <h1>工作台总览</h1>
        <p class="dash-subtitle">跨市场资产净值、交易时段状态、自选焦点行情与预警提醒一屏掌控。</p>
      </div>
      <div class="dash-header-actions">
        <div class="currency-pills" role="group" aria-label="折算基准币种">
          <button
            v-for="cur in (['CNY', 'HKD', 'USD'] as ConsolidatedCurrency[])"
            :key="cur"
            type="button"
            class="currency-pill"
            :class="{ active: baseCurrency === cur }"
            @click="selectCurrency(cur)"
          >
            {{ cur }}
          </button>
        </div>
        <NButton size="small" @click="starterOpen = true">
          <template #icon><NIcon :component="Sparkles" /></template>
          快速初始化自选
        </NButton>
        <NButton type="primary" size="small" :loading="loading" @click="refreshAll">
          <template #icon><NIcon :component="RefreshCw" /></template>
          刷新总览
        </NButton>
      </div>
    </section>

    <!-- 市场状态条 -->
    <section class="market-strip" aria-label="跨市场交易状态">
      <div v-for="card in marketCards" :key="card.key" class="market-chip" :data-state="card.state">
        <div class="market-chip-top">
          <span class="market-chip-name">{{ card.name }}</span>
          <span
            class="tr-pill"
            :class="card.state === 'REGULAR_SESSION' ? 'down' : card.state === 'ALWAYS_OPEN' ? 'brand' : card.state === 'LUNCH_BREAK' ? 'warn' : 'neutral'"
          >
            <span class="tr-dot"></span>
            {{ card.stateText }}
          </span>
        </div>
        <small class="market-chip-sub">
          {{ card.next ? `下次开市 ${beijingTime(card.next).replace(' GMT+8', '')}` : card.key === 'CX' ? '独立观察域 · 币安 / Bitget' : '按交易所当地日历更新' }}
        </small>
      </div>
    </section>

    <!-- 空工作台开箱引导 -->
    <section v-if="isEmptyWorkspace" class="panel starter-banner" data-testid="empty-workspace-guide">
      <div class="starter-banner-copy">
        <span class="tr-pill brand"><NIcon :component="Sparkles" size="13" /> 首次使用引导</span>
        <h2>工作台尚未录入自选与资金账户</h2>
        <p>你可以一键初始化一组常用跨市场观察标的（A股 / 港股 / 美股），或先到「资产组合」创建资金账户开始记账。</p>
      </div>
      <div class="starter-banner-actions">
        <NButton type="primary" @click="starterOpen = true">一键初始化常用自选</NButton>
        <RouterLink class="tr-btn" to="/portfolio">创建资金账户</RouterLink>
        <RouterLink class="tr-btn" to="/exchange-quotes">查看币股观察</RouterLink>
      </div>
    </section>

    <!-- 顶排四张核心 KPI 卡片 -->
    <section class="kpi-grid" aria-label="核心资产与监控摘要">
      <article class="panel kpi-card kpi-primary">
        <div class="kpi-head">
          <span>跨市场总资产（{{ baseCurrency }}）</span>
          <NIcon :component="Wallet" size="17" class="kpi-icon" />
        </div>
        <strong class="kpi-value tr-num">{{ navDisplay }}</strong>
        <div class="kpi-foot">
          <span v-if="valuation && !valuation.complete && valuation.total_accounts > 0" class="tr-pill warn">
            已覆盖小计 · {{ valuation.valued_accounts }}/{{ valuation.total_accounts }} 账户
          </span>
          <span v-else-if="valuation && valuation.total_accounts > 0" class="tr-pill brand">
            覆盖 {{ valuation.valued_accounts }} / {{ valuation.total_accounts }} 账户
          </span>
          <span v-else class="kpi-muted">尚未建账 · 前往资产组合录入</span>
          <RouterLink to="/portfolio" class="kpi-link">资产组合 <NIcon :component="ArrowUpRight" size="13" /></RouterLink>
        </div>
      </article>

      <article class="panel kpi-card">
        <div class="kpi-head">
          <span>持仓市值 / 现金余额</span>
          <NIcon :component="TrendingUp" size="17" class="kpi-icon" />
        </div>
        <strong class="kpi-value tr-num">{{ marketValDisplay }}</strong>
        <div class="kpi-foot">
          <span class="kpi-muted tr-num">现金 {{ cashDisplay }}</span>
          <span v-if="positionPct !== null" class="tr-pill neutral">仓位 {{ positionPct }}%</span>
          <RouterLink v-else to="/analytics" class="kpi-link">分布分析 <NIcon :component="ArrowUpRight" size="13" /></RouterLink>
        </div>
      </article>

      <article class="panel kpi-card">
        <div class="kpi-head">
          <span>观察预警与尾盘提醒</span>
          <NIcon :component="Bell" size="17" class="kpi-icon" />
        </div>
        <strong class="kpi-value tr-num">{{ enabledRulesCount }} <small>条生效规则</small></strong>
        <div class="kpi-foot">
          <span class="kpi-muted">尾盘定时 {{ enabledSchedulesCount }} 条 · 未读通知 {{ unreadCount }}</span>
          <RouterLink to="/alerts" class="kpi-link">预警中心 <NIcon :component="ArrowUpRight" size="13" /></RouterLink>
        </div>
      </article>

      <article class="panel kpi-card">
        <div class="kpi-head">
          <span>快捷看盘入口</span>
          <NIcon :component="CandlestickChart" size="17" class="kpi-icon" />
        </div>
        <div class="quick-links">
          <RouterLink to="/market/history?symbol=CN:600519" class="quick-chip">A股 K线</RouterLink>
          <RouterLink to="/exchange-quotes" class="quick-chip"><NIcon :component="Coins" size="13" /> 币股观察</RouterLink>
          <RouterLink to="/indicators" class="quick-chip">指标中心</RouterLink>
          <RouterLink to="/settings" class="quick-chip">通知设置</RouterLink>
        </div>
        <div class="kpi-foot">
          <span class="kpi-muted">{{ refreshedAt ? `更新于 ${beijingTime(refreshedAt).replace(' GMT+8', '')}` : '加载中…' }}</span>
        </div>
      </article>
    </section>

    <!-- 主内容双栏：左自选焦点行情 + 右预警/通知动态 -->
    <div class="dash-main-grid">
      <section class="panel dash-panel">
        <header class="dash-panel-head">
          <div>
            <h2>自选焦点行情</h2>
            <p class="dash-panel-sub">展示当前分组前 12 只标的观察快照，点任意行「K线」直达历史图表</p>
          </div>
          <div class="dash-panel-tools">
            <select
              v-if="groups.length"
              :value="activeGroupId"
              aria-label="选择自选分组"
              class="dash-select"
              @change="switchGroup(($event.target as HTMLSelectElement).value)"
            >
              <option v-for="group in groups" :key="group.id" :value="group.id">{{ group.name }}</option>
            </select>
            <RouterLink to="/watchlist" class="tr-btn ghost">管理自选 <NIcon :component="ArrowUpRight" size="14" /></RouterLink>
          </div>
        </header>

        <div v-if="!groupItems.length" class="dash-empty">
          <p>{{ groups.length ? '当前自选分组暂无标的，可到自选页按代码一键加入。' : '暂无自选分组。点击右上角「快速初始化自选」即可快速建组并拉取真实报价。' }}</p>
          <div class="dash-empty-actions">
            <NButton size="small" type="primary" @click="starterOpen = true">快速初始化自选</NButton>
            <RouterLink to="/watchlist" class="tr-btn">进入自选股</RouterLink>
          </div>
        </div>

        <div v-else class="table-scroll dash-table-wrap">
          <table class="data-table dash-table">
            <thead>
              <tr>
                <th>标的</th>
                <th>最新价</th>
                <th>日涨跌幅</th>
                <th>状态 / 来源</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in groupItems.slice(0, 12)" :key="item.id">
                <td>
                  <strong>{{ item.security.symbol }}</strong>
                  <small>{{ item.security.name }} · {{ item.security.exchange }}</small>
                </td>
                <td class="tr-num dash-price">
                  {{ quoteRowFor(item)?.price ? `${quoteRowFor(item)?.price} ${item.security.currency}` : '—' }}
                </td>
                <td class="tr-num">
                  <span class="tr-pill" :class="directionClass(quoteRowFor(item)?.change_pct)">
                    {{ formatPct(quoteRowFor(item)?.change_pct) }}
                  </span>
                </td>
                <td>
                  <span class="dash-source">{{ quoteRowFor(item)?.source || '待采集' }}</span>
                  <small>{{ quoteRowFor(item)?.quality_status || '等待快照' }}</small>
                </td>
                <td>
                  <RouterLink
                    class="tr-btn ghost"
                    :to="{ path: '/market/history', query: { symbol: item.security.symbol } }"
                  >
                    K线
                  </RouterLink>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <div class="dash-side-stack">
        <section class="panel dash-panel">
          <header class="dash-panel-head">
            <div>
              <h2>近期预警与通知</h2>
              <p class="dash-panel-sub">站内收件箱与规则触发记录</p>
            </div>
            <RouterLink to="/alerts" class="tr-btn ghost">全部 <NIcon :component="ArrowUpRight" size="14" /></RouterLink>
          </header>

          <div v-if="inbox?.items.length" class="feed-list">
            <article v-for="msg in inbox.items" :key="msg.id" class="feed-item">
              <div class="feed-top">
                <strong>{{ msg.title }}</strong>
                <span class="tr-pill" :class="msg.read_at ? 'neutral' : 'brand'">{{ msg.read_at ? '已读' : '未读' }}</span>
              </div>
              <p>{{ msg.body }}</p>
              <small>{{ beijingTime(msg.created_at) }}</small>
            </article>
          </div>
          <div v-else-if="events?.items.length" class="feed-list">
            <article v-for="ev in events.items" :key="ev.id" class="feed-item">
              <div class="feed-top">
                <strong>{{ ev.rule_name }} · {{ ev.symbol }}</strong>
                <span class="tr-pill brand">{{ ev.rule_type }}</span>
              </div>
              <p>{{ ev.reason }}</p>
              <small>{{ beijingTime(ev.created_at) }}</small>
            </article>
          </div>
          <div v-else class="dash-empty compact">
            <p>暂无预警触发或站内通知。前往「预警与通知」可配置价格穿越或 A 股尾盘提醒。</p>
            <RouterLink to="/alerts" class="tr-btn">去配置规则</RouterLink>
          </div>
        </section>

        <section class="panel dash-panel">
          <header class="dash-panel-head">
            <div>
              <h2>A股尾盘定时提醒</h2>
              <p class="dash-panel-sub">按交易日历执行的复盘节点</p>
            </div>
            <NIcon :component="Clock" size="16" class="kpi-icon" />
          </header>
          <div v-if="schedules?.items.length" class="schedule-chips">
            <div v-for="sch in schedules.items" :key="sch.id" class="schedule-row">
              <div>
                <strong>{{ sch.times.join(' / ') }}</strong>
                <small>{{ sch.name }} · {{ sch.exchange }}</small>
              </div>
              <span class="tr-pill" :class="sch.enabled ? 'down' : 'neutral'">{{ sch.enabled ? '已启用' : '已停用' }}</span>
            </div>
          </div>
          <p v-else class="dash-muted-tip">默认包含 14:30 / 14:40 / 14:50 / 14:57 四个 A 股交易日节点，可在「预警与通知」启用。</p>
        </section>
      </div>
    </div>

    <details class="tr-disclosure-fold">
      <summary>
        <span>口径与数据质量说明（观察版 · 延迟状态未核验）</span>
        <span v-if="partialErrors.length" class="tr-pill warn">部分加载失败：{{ partialErrors.join(' / ') }}</span>
      </summary>
      <p>跨市场资产估值为当前时点异步观察折算，采用已归档日参考汇率；各市场报价源延迟状态仍为 UNKNOWN，实时止损（REALTIME）保持关闭；币股（CX）属于独立观察域，不计入组合净值与账本。</p>
    </details>

    <QuickStarterModal v-model:show="starterOpen" @completed="refreshAll" />
  </div>
</template>

<style scoped>
.dashboard-page { gap: 18px; }
.dash-header { display: flex; justify-content: space-between; align-items: flex-end; flex-wrap: wrap; gap: 14px; }
.dash-header h1 { font-size: 24px; margin-top: 4px; }
.dash-subtitle { margin-top: 4px; font-size: 13px; color: var(--tr-text-secondary); }
.dash-header-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }

.currency-pills { display: inline-flex; padding: 3px; border-radius: 9px; background: var(--tr-surface); border: 1px solid var(--tr-border); }
.currency-pill { border: 0; background: transparent; color: var(--tr-text-secondary); padding: 4px 11px; border-radius: 6px; font-size: 12px; font-weight: 600; cursor: pointer; }
.currency-pill.active { background: var(--tr-brand); color: #fff; }

.market-strip { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
.market-chip { background: var(--tr-surface); border: 1px solid var(--tr-border); border-radius: 12px; padding: 12px 14px; display: grid; gap: 6px; box-shadow: var(--tr-shadow-sm); }
.market-chip-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.market-chip-name { font-size: 13px; font-weight: 650; color: var(--tr-text); }
.market-chip-sub { font-size: 11px; color: var(--tr-text-muted); }

.starter-banner { padding: 20px 22px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 16px; background: linear-gradient(135deg, #ffffff 0%, #f1f6ff 100%); border-color: #cfe0ff; }
.starter-banner-copy { display: grid; justify-items: start; gap: 6px; max-width: 620px; }
.starter-banner-copy h2 { font-size: 17px; margin: 0; }
.starter-banner-copy p { font-size: 13px; color: var(--tr-text-secondary); line-height: 1.6; }
.starter-banner-actions { display: flex; flex-wrap: wrap; gap: 10px; }

.kpi-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; }
.kpi-card { padding: 18px 20px; display: grid; gap: 12px; align-content: space-between; }
.kpi-primary { background: linear-gradient(180deg, #ffffff 0%, #f8fbff 100%); border-color: #d6e4ff; }
.kpi-head { display: flex; justify-content: space-between; align-items: center; font-size: 12px; font-weight: 600; color: var(--tr-text-secondary); }
.kpi-icon { color: var(--tr-brand); }
.kpi-value { font-size: 24px; font-weight: 750; color: var(--tr-text); letter-spacing: -0.02em; line-height: 1.2; overflow-wrap: anywhere; }
.kpi-value small { font-size: 12px; font-weight: 500; color: var(--tr-text-muted); }
.kpi-foot { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; font-size: 12px; }
.kpi-muted { color: var(--tr-text-muted); font-size: 12px; }
.kpi-link { display: inline-flex; align-items: center; gap: 2px; font-size: 12px; font-weight: 600; color: var(--tr-brand); }

.quick-links { display: flex; flex-wrap: wrap; gap: 6px; }
.quick-chip { display: inline-flex; align-items: center; gap: 4px; padding: 5px 10px; border-radius: 7px; background: var(--tr-surface-soft); border: 1px solid var(--tr-border); font-size: 12px; font-weight: 500; color: var(--tr-text); }
.quick-chip:hover { border-color: var(--tr-brand); color: var(--tr-brand); background: var(--tr-brand-soft); }

.dash-main-grid { display: grid; grid-template-columns: minmax(0, 1.65fr) minmax(0, 1fr); gap: 16px; align-items: start; }
.dash-panel { padding: 20px; display: grid; gap: 14px; min-width: 0; }
.dash-panel-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap; }
.dash-panel-head h2 { font-size: 16px; margin: 0; }
.dash-panel-sub { font-size: 12px; color: var(--tr-text-muted); margin-top: 3px; }
.dash-panel-tools { display: flex; align-items: center; gap: 8px; }
.dash-select { padding: 6px 10px; border-radius: 8px; border: 1px solid var(--tr-border-strong); background: var(--tr-surface); color: var(--tr-text); font-size: 12px; }

.dash-table-wrap { margin: 0; }
.dash-table { min-width: 540px; }
.dash-price { font-size: 14px; font-weight: 650; color: var(--tr-text); white-space: nowrap; }
.dash-source { display: block; font-size: 12px; font-weight: 500; color: var(--tr-text-secondary); }

.dash-side-stack { display: grid; gap: 16px; }
.feed-list { display: grid; gap: 10px; }
.feed-item { padding: 11px 12px; border-radius: 10px; background: var(--tr-surface-soft); border: 1px solid var(--tr-border); display: grid; gap: 5px; }
.feed-top { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.feed-top strong { font-size: 13px; color: var(--tr-text); }
.feed-item p { font-size: 12px; color: var(--tr-text-secondary); line-height: 1.5; }
.feed-item small { font-size: 11px; color: var(--tr-text-muted); }

.schedule-chips { display: grid; gap: 8px; }
.schedule-row { display: flex; justify-content: space-between; align-items: center; padding: 9px 12px; border-radius: 9px; background: var(--tr-surface-soft); border: 1px solid var(--tr-border); }
.schedule-row strong { font-size: 14px; font-variant-numeric: tabular-nums; color: var(--tr-text); margin-right: 8px; }
.schedule-row small { font-size: 12px; color: var(--tr-text-secondary); }
.dash-muted-tip { font-size: 12px; color: var(--tr-text-muted); line-height: 1.6; }

.dash-empty { padding: 26px 18px; border-radius: 12px; background: var(--tr-surface-soft); border: 1px dashed var(--tr-border-strong); display: grid; gap: 12px; justify-items: start; }
.dash-empty.compact { padding: 16px; }
.dash-empty p { font-size: 13px; color: var(--tr-text-secondary); line-height: 1.6; }
.dash-empty-actions { display: flex; flex-wrap: wrap; gap: 8px; }

@media (max-width: 1240px) {
  .market-strip, .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .dash-main-grid { grid-template-columns: 1fr; }
}

@media (max-width: 640px) {
  .market-strip, .kpi-grid { grid-template-columns: 1fr; }
  .dash-panel { padding: 16px; }
  .kpi-value { font-size: 21px; }
}
</style>
