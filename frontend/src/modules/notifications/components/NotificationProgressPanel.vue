<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { NAlert, NButton, NIcon } from 'naive-ui'
import { ChevronDown, ChevronRight, RefreshCw, RotateCcw } from 'lucide-vue-next'
import { errorMessage } from '../../../shared/api/client'
import { beijingTime } from '../../portfolio/composables/format'
import { getDeliveries, getOutboxProgress, retryOutbox } from '../api'
import type {
  NotificationDelivery,
  NotificationOutbox,
  NotificationOutboxChannel,
  NotificationOutboxStatus,
} from '../types'

defineProps<{ focusId?: string }>()

const STATUS_OPTIONS: { value: '' | NotificationOutboxStatus; label: string }[] = [
  { value: '', label: '全部状态' },
  { value: 'PENDING', label: '待投递' },
  { value: 'RETRY', label: '待重试' },
  { value: 'SENT', label: '已送达' },
  { value: 'DEAD', label: '投递终止' },
  { value: 'EXPIRED', label: '已过期' },
]

const CHANNEL_LABELS: Record<NotificationOutboxChannel, string> = {
  IN_APP: '站内通知',
  FEISHU: '飞书群机器人',
  FEISHU_APP: '飞书应用机器人',
  EMAIL: '邮件（SMTP）',
  TELEGRAM: 'Telegram Bot',
  BARK: 'Bark 推送',
}

const CHANNEL_OPTIONS: { value: '' | NotificationOutboxChannel; label: string }[] = [
  { value: '', label: '全部渠道' },
  { value: 'IN_APP', label: CHANNEL_LABELS.IN_APP },
  { value: 'FEISHU', label: CHANNEL_LABELS.FEISHU },
  { value: 'FEISHU_APP', label: CHANNEL_LABELS.FEISHU_APP },
  { value: 'EMAIL', label: CHANNEL_LABELS.EMAIL },
  { value: 'TELEGRAM', label: CHANNEL_LABELS.TELEGRAM },
  { value: 'BARK', label: CHANNEL_LABELS.BARK },
]

const STATUS_META: Record<NotificationOutboxStatus, { label: string; tone: string; hint: string }> = {
  PENDING: { label: '待投递', tone: 'pending', hint: '已入队，等待后台 Worker 投递' },
  RETRY: { label: '待重试', tone: 'retry', hint: '上次投递失败，等待退避后自动重试' },
  SENT: { label: '已送达', tone: 'sent', hint: '目标渠道已确认接收' },
  DEAD: { label: '投递终止', tone: 'dead', hint: '已用尽重试次数，可手动重试' },
  EXPIRED: { label: '已过期', tone: 'expired', hint: '超过有效窗口，不再投递' },
}

const PAGE_SIZE = 20
const POLL_INTERVAL_MS = 2000

const items = ref<NotificationOutbox[]>([])
const total = ref(0)
const page = ref(1)
const statusFilter = ref<'' | NotificationOutboxStatus>('')
const channelFilter = ref<'' | NotificationOutboxChannel>('')
const loading = ref(false)
const busyId = ref('')
const error = ref('')
const notice = ref('')
const expandedId = ref('')
const deliveries = ref<Record<string, NotificationDelivery[]>>({})
const deliveriesLoading = ref('')
const lastUpdatedAt = ref('')

let controller: AbortController | undefined
let revision = 0
let pollTimer: ReturnType<typeof setInterval> | undefined

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / PAGE_SIZE)))
const inFlightCount = computed(
  () => items.value.filter(item => item.status === 'PENDING' || item.status === 'RETRY').length,
)

function statusMeta(item: NotificationOutbox) {
  return STATUS_META[item.status] ?? { label: item.status, tone: 'pending', hint: '' }
}

function channelLabel(item: NotificationOutbox) {
  return CHANNEL_LABELS[item.channel] ?? item.channel
}

function progressPercent(item: NotificationOutbox) {
  if (item.status === 'SENT' || item.status === 'DEAD' || item.status === 'EXPIRED') return 100
  return Math.min(100, Math.round((item.attempts / Math.max(1, item.max_attempts)) * 100))
}

function canRetry(item: NotificationOutbox) {
  return item.status === 'RETRY' || item.status === 'DEAD'
}

async function loadDeliveries(id: string, silent = false) {
  if (!silent) deliveriesLoading.value = id
  try {
    const res = await getDeliveries(id)
    deliveries.value = { ...deliveries.value, [id]: res.items }
  } catch (cause) {
    if (!silent) error.value = errorMessage(cause)
  } finally {
    if (deliveriesLoading.value === id) deliveriesLoading.value = ''
  }
}

async function load(options: { silent?: boolean } = {}) {
  const current = ++revision
  controller?.abort()
  const request = new AbortController()
  controller = request
  if (!options.silent) loading.value = true
  if (!options.silent) error.value = ''
  try {
    const res = await getOutboxProgress(
      page.value,
      PAGE_SIZE,
      statusFilter.value,
      channelFilter.value,
      { signal: request.signal },
    )
    if (request.signal.aborted || current !== revision) return
    items.value = res.items
    total.value = res.total
    lastUpdatedAt.value = new Date().toISOString()
    if (res.items.length === 0 && page.value > 1 && res.total > 0) {
      page.value = Math.max(1, Math.ceil(res.total / PAGE_SIZE))
      await load(options)
      return
    }
    if (expandedId.value) void loadDeliveries(expandedId.value, true)
  } catch (cause) {
    if (request.signal.aborted || current !== revision) return
    if (!options.silent) error.value = errorMessage(cause)
  } finally {
    if (current === revision) loading.value = false
  }
}

function applyFilter() {
  page.value = 1
  expandedId.value = ''
  void load()
}

function setStatus(value: '' | NotificationOutboxStatus) {
  if (statusFilter.value === value) return
  statusFilter.value = value
  applyFilter()
}

function goPage(target: number) {
  if (target < 1 || target > totalPages.value) return
  page.value = target
  expandedId.value = ''
  void load()
}

async function toggleExpand(item: NotificationOutbox) {
  if (expandedId.value === item.id) {
    expandedId.value = ''
    return
  }
  expandedId.value = item.id
  if (!deliveries.value[item.id]) await loadDeliveries(item.id)
}

async function retry(item: NotificationOutbox) {
  if (busyId.value || !canRetry(item)) return
  busyId.value = item.id
  error.value = ''
  notice.value = ''
  try {
    await retryOutbox(item.id)
    notice.value = `已重新入队「${item.title}」（队列 ${item.id.slice(0, 8)}），后台将在下个轮次重试。`
    const next = { ...deliveries.value }
    delete next[item.id]
    deliveries.value = next
    await load({ silent: true })
    if (expandedId.value === item.id) await loadDeliveries(item.id, true)
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    busyId.value = ''
  }
}

function startPolling() {
  stopPolling()
  pollTimer = setInterval(() => {
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
    if (busyId.value) return
    void load({ silent: true })
  }, POLL_INTERVAL_MS)
}

function stopPolling() {
  if (pollTimer !== undefined) {
    clearInterval(pollTimer)
    pollTimer = undefined
  }
}

onMounted(() => {
  void load()
  startPolling()
})

onBeforeUnmount(() => {
  stopPolling()
  ++revision
  controller?.abort()
})
</script>

<template>
  <section class="panel business-panel nc-table-card nc-progress-card" data-testid="notification-progress-panel">
    <div class="nc-toolbar">
      <div class="nc-progress-filters">
        <div class="nc-filter-pills" role="group" aria-label="按投递状态筛选">
          <button
            v-for="opt in STATUS_OPTIONS"
            :key="opt.value || 'ALL'"
            type="button"
            class="nc-pill-btn"
            :class="{ active: statusFilter === opt.value }"
            :data-testid="`progress-status-${opt.value || 'ALL'}`"
            @click="setStatus(opt.value)"
          >
            {{ opt.label }}
          </button>
        </div>
        <select
          v-model="channelFilter"
          class="nc-search nc-channel-select"
          aria-label="按渠道筛选发送进度"
          data-testid="progress-channel-filter"
          @change="applyFilter"
        >
          <option v-for="opt in CHANNEL_OPTIONS" :key="opt.value || 'ALL'" :value="opt.value">
            {{ opt.label }}
          </option>
        </select>
      </div>
      <div class="nc-toolbar-right">
        <span class="nc-count" data-testid="progress-summary">
          共 {{ total }} 条 · 进行中 {{ inFlightCount }} 条<template v-if="lastUpdatedAt"> · 更新于 {{ beijingTime(lastUpdatedAt) }}</template>
        </span>
        <span class="nc-live-tag">自动刷新（每 2 秒）</span>
        <NButton size="small" :loading="loading" data-testid="progress-refresh-btn" @click="load()">
          <template #icon><NIcon :component="RefreshCw" /></template>
          刷新
        </NButton>
      </div>
    </div>

    <p class="nc-progress-hint">
      每条消息按渠道独立排队：站内通知与各外部渠道分别投递；外部渠道约每 2 秒发送一条，失败后自动退避重试，重试耗尽进入「投递终止」后可手动重试。
    </p>

    <NAlert v-if="error" type="error" title="操作失败" class="nc-alert">{{ error }}</NAlert>
    <NAlert v-if="notice" type="success" title="操作完成" class="nc-alert">{{ notice }}</NAlert>

    <div v-if="items.length" class="table-scroll">
      <table class="data-table nc-table nc-progress-table" data-testid="progress-table">
        <thead>
          <tr>
            <th>消息</th>
            <th>发送进度</th>
            <th>尝试次数</th>
            <th>时间</th>
            <th>最近错误</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <template v-for="item in items" :key="item.id">
            <tr
              data-testid="progress-row"
              :class="{ 'nc-progress-focus': Boolean(focusId) && item.id === focusId }"
            >
              <td>
                <strong>{{ item.title }}</strong>
                <small class="nc-progress-body">{{ item.body }}</small>
                <small class="nc-progress-meta">
                  <span class="nc-type-badge">{{ channelLabel(item) }}</span>
                  <template v-if="item.channel_name"> · {{ item.channel_name }}</template>
                  · 队列 {{ item.id.slice(0, 8) }}
                </small>
              </td>
              <td>
                <span class="nc-progress-status" :class="statusMeta(item).tone" data-testid="progress-status-badge">
                  {{ statusMeta(item).label }}
                </span>
                <div
                  class="nc-progress-track"
                  role="progressbar"
                  :aria-valuenow="progressPercent(item)"
                  aria-valuemin="0"
                  aria-valuemax="100"
                  :aria-label="`${item.title} 发送进度`"
                >
                  <span
                    class="nc-progress-fill"
                    :class="statusMeta(item).tone"
                    :style="{ width: `${progressPercent(item)}%` }"
                  ></span>
                </div>
                <small class="nc-progress-meta">{{ statusMeta(item).hint }}</small>
              </td>
              <td class="nc-progress-attempts" data-testid="progress-attempts">
                {{ item.attempts }} / {{ item.max_attempts }} 次
              </td>
              <td class="nc-time-cell">
                <div>入队 {{ beijingTime(item.created_at) }}</div>
                <div v-if="item.status === 'PENDING' || item.status === 'RETRY'">
                  下次 {{ beijingTime(item.next_attempt_at) }}
                </div>
                <div v-if="item.sent_at">送达 {{ beijingTime(item.sent_at) }}</div>
              </td>
              <td class="nc-progress-error" data-testid="progress-error">{{ item.last_error || '—' }}</td>
              <td>
                <div class="nc-row-actions">
                  <NButton size="tiny" data-testid="progress-expand-btn" @click="toggleExpand(item)">
                    <template #icon>
                      <NIcon :component="expandedId === item.id ? ChevronDown : ChevronRight" />
                    </template>
                    {{ expandedId === item.id ? '收起' : '尝试记录' }}
                  </NButton>
                  <NButton
                    v-if="canRetry(item)"
                    size="tiny"
                    type="primary"
                    :loading="busyId === item.id"
                    data-testid="progress-retry-btn"
                    @click="retry(item)"
                  >
                    <template #icon><NIcon :component="RotateCcw" /></template>
                    重试
                  </NButton>
                </div>
              </td>
            </tr>
            <tr v-if="expandedId === item.id" class="nc-progress-detail-row" data-testid="progress-detail-row">
              <td colspan="6">
                <div v-if="deliveriesLoading === item.id" class="nc-muted">正在读取投递尝试记录…</div>
                <div v-else-if="!(deliveries[item.id]?.length)" class="nc-muted">
                  尚无投递尝试记录（等待后台 Worker 首次处理）。
                </div>
                <ul v-else class="nc-delivery-list">
                  <li
                    v-for="delivery in deliveries[item.id] ?? []"
                    :key="delivery.id"
                    data-testid="progress-delivery-item"
                  >
                    <span class="nc-delivery-attempt">第 {{ delivery.attempt }} 次</span>
                    <span class="nc-delivery-status" :class="delivery.status.toLowerCase()">
                      {{ delivery.status === 'SENT' ? '成功' : delivery.status === 'EXPIRED' ? '已过期' : '失败' }}
                    </span>
                    <span class="nc-delivery-time">{{ beijingTime(delivery.created_at) }}</span>
                    <span class="nc-delivery-error">{{ delivery.error_code || '无错误' }}</span>
                  </li>
                </ul>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>
    <div v-else-if="!loading" class="nc-empty-box" data-testid="progress-empty">
      <p>
        {{
          statusFilter || channelFilter
            ? '当前筛选条件下没有消息记录。'
            : '暂无消息发送记录，点击「渠道列表」中的「测试发送」即可看到实时发送进度。'
        }}
      </p>
    </div>

    <div v-if="total > PAGE_SIZE" class="nc-progress-pager">
      <NButton size="small" :disabled="loading || page <= 1" data-testid="progress-prev-btn" @click="goPage(page - 1)">
        上一页
      </NButton>
      <span class="nc-count">第 {{ page }} / {{ totalPages }} 页</span>
      <NButton
        size="small"
        :disabled="loading || page >= totalPages"
        data-testid="progress-next-btn"
        @click="goPage(page + 1)"
      >
        下一页
      </NButton>
    </div>
  </section>
</template>

<style scoped>
.nc-alert { margin-bottom: 12px; }
.nc-table-card { padding: 16px; display: grid; gap: 12px; }
.nc-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.nc-filter-pills { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.nc-pill-btn { border: 1px solid #dbe4f0; background: #f8fafc; color: #475569; border-radius: 999px; padding: 4px 11px; font-size: 12px; cursor: pointer; }
.nc-pill-btn.active { background: #eff6ff; border-color: #2563eb; color: #1d4ed8; font-weight: 600; }
.nc-toolbar-right { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.nc-search { padding: 5px 10px; border: 1px solid #cbd5e1; border-radius: 7px; font-size: 12.5px; background: #fff; color: #0f172a; }
.nc-count { font-size: 12px; color: #64748b; }
.nc-table { width: 100%; border-collapse: collapse; }
.nc-table th, .nc-table td { text-align: left; padding: 11px 10px; border-bottom: 1px solid #e6ebf1; font-size: 13px; vertical-align: middle; }
.nc-table th { font-size: 12px; color: #64748b; font-weight: 600; background: #f8fafc; }
.nc-time-cell { white-space: nowrap; font-size: 12px; color: #64748b; }
.nc-type-badge { font-size: 11.5px; padding: 2px 8px; border-radius: 999px; background: #e0e7ff; color: #3730a3; white-space: nowrap; }
.nc-row-actions { display: flex; align-items: center; gap: 6px; flex-wrap: nowrap; }
.nc-empty-box { padding: 28px 16px; text-align: center; display: grid; justify-items: center; gap: 12px; color: #64748b; font-size: 13px; }
.nc-empty-box p { margin: 0; }
.nc-progress-card { padding: 16px; display: grid; gap: 12px; }
.nc-progress-filters { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.nc-channel-select { width: 160px; }
.nc-live-tag { font-size: 11.5px; color: #166534; background: #dcfce7; border-radius: 999px; padding: 2px 9px; white-space: nowrap; }
.nc-progress-hint { margin: 0; font-size: 12px; color: #64748b; }
.nc-progress-table td { vertical-align: top; }
.nc-progress-table strong { display: block; font-size: 13px; color: #0f172a; }
.nc-progress-body { display: block; margin-top: 3px; font-size: 12px; color: #475569; overflow-wrap: anywhere; }
.nc-progress-meta { display: block; margin-top: 4px; font-size: 11.5px; color: #64748b; }
.nc-progress-status { display: inline-block; font-size: 11.5px; font-weight: 600; padding: 2px 8px; border-radius: 999px; white-space: nowrap; }
.nc-progress-status.pending { background: #e0f2fe; color: #075985; }
.nc-progress-status.retry { background: #fef3c7; color: #92400e; }
.nc-progress-status.sent { background: #dcfce7; color: #166534; }
.nc-progress-status.dead { background: #fee2e2; color: #991b1b; }
.nc-progress-status.expired { background: #e2e8f0; color: #475569; }
.nc-progress-track { margin-top: 6px; width: 132px; height: 6px; border-radius: 999px; background: #e2e8f0; overflow: hidden; }
.nc-progress-fill { display: block; height: 100%; border-radius: 999px; transition: width 0.25s ease; }
.nc-progress-fill.pending { background: #0ea5e9; }
.nc-progress-fill.retry { background: #f59e0b; }
.nc-progress-fill.sent { background: #22c55e; }
.nc-progress-fill.dead { background: #ef4444; }
.nc-progress-fill.expired { background: #94a3b8; }
.nc-progress-attempts { white-space: nowrap; font-size: 12.5px; color: #334155; font-weight: 600; }
.nc-progress-error { max-width: 220px; font-size: 12px; color: #b91c1c; overflow-wrap: anywhere; }
.nc-progress-focus { background: #eff6ff; }
.nc-progress-detail-row td { background: #f8fafc; padding-top: 10px; padding-bottom: 12px; }
.nc-delivery-list { list-style: none; margin: 0; padding: 0; display: grid; gap: 6px; }
.nc-delivery-list li { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; font-size: 12px; color: #334155; }
.nc-delivery-attempt { font-weight: 600; color: #0f172a; }
.nc-delivery-status { border-radius: 999px; padding: 1px 8px; font-size: 11.5px; font-weight: 600; }
.nc-delivery-status.sent { background: #dcfce7; color: #166534; }
.nc-delivery-status.failed { background: #fee2e2; color: #991b1b; }
.nc-delivery-status.expired { background: #e2e8f0; color: #475569; }
.nc-delivery-time { color: #64748b; }
.nc-delivery-error { color: #b91c1c; overflow-wrap: anywhere; }
.nc-progress-pager { display: flex; align-items: center; justify-content: flex-end; gap: 10px; }
.nc-muted { font-size: 12px; color: #94a3b8; }
</style>
