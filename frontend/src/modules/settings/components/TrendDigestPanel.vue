<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { NAlert, NButton, NIcon } from 'naive-ui'
import { BellRing, Eye, Plus, Send, Trash2, X } from 'lucide-vue-next'
import { errorMessage } from '../../../shared/api/client'
import {
  channelTypeLabels,
  isPushChannel,
  listNotificationChannels,
  type NotificationChannelItem,
} from '../../notifications/api/channels'
import { beijingTime } from '../../portfolio/composables/format'
import {
  createTrendDigest,
  deleteTrendDigest,
  getTrendDigests,
  previewTrendDigest,
  sendTrendDigestNow,
  updateTrendDigest,
  type DigestChannel,
  type DigestInterval,
  type DigestScope,
  type TrendDigestPreviewResponse,
  type TrendDigestRule,
  type TrendDigestRuleInput,
} from '../api'

const LEGACY_CHANNEL_LABELS: Record<DigestChannel, string> = {
  FEISHU: '飞书群机器人',
  FEISHU_APP: '飞书应用机器人',
  EMAIL: '邮箱（SMTP）',
  TELEGRAM: 'Telegram',
  BARK: 'Bark',
  IN_APP: '站内通知',
}

const SCOPE_OPTIONS: { key: DigestScope; label: string }[] = [
  { key: 'BITGET_POSITIONS', label: 'Bitget 合约持仓' },
  { key: 'BITGET_CANDIDATES', label: 'Bitget 合约候选' },
  { key: 'BINANCE_POSITIONS', label: '币安合约持仓' },
  { key: 'BINANCE_CANDIDATES', label: '币安合约候选' },
  { key: 'STOCK_POSITIONS', label: '股票持仓' },
  { key: 'STOCK_WATCHLIST', label: '股票自选' },
]

const INTERVAL_OPTIONS: { value: DigestInterval; label: string }[] = [
  { value: 5, label: '每 5 分钟' },
  { value: 15, label: '每 15 分钟' },
  { value: 30, label: '每 30 分钟' },
  { value: 60, label: '每 1 小时' },
]

const STATUS_LABELS: Record<string, string> = {
  SENT: '已发送',
  SKIPPED_QUIET: '静默时段跳过',
  SKIPPED_THRESHOLD: '未达异动门槛',
  SKIPPED_EMPTY: '无监控标的',
}

function defaultForm(): TrendDigestRuleInput {
  return {
    name: '每小时持仓与候选趋势',
    enabled: true,
    interval_minutes: 60,
    channels: [],
    channel_ids: [],
    include_in_app: false,
    scopes: ['BITGET_POSITIONS', 'BINANCE_POSITIONS', 'BITGET_CANDIDATES', 'BINANCE_CANDIDATES'],
    min_change_pct: '0',
    top_n: 12,
    quiet_start: '',
    quiet_end: '',
  }
}

const rules = ref<TrendDigestRule[]>([])
const channelInstances = ref<NotificationChannelItem[]>([])
const loading = ref(false)
const saving = ref(false)
const busyId = ref('')
const modalOpen = ref(false)
const editingId = ref('')
const form = ref<TrendDigestRuleInput>(defaultForm())
const error = ref('')
const notice = ref('')
const preview = ref<TrendDigestPreviewResponse | null>(null)

let controller: AbortController | undefined
let revision = 0

async function load() {
  const current = ++revision
  controller?.abort()
  const request = new AbortController()
  controller = request
  loading.value = true
  try {
    const [res, chRes] = await Promise.all([
      getTrendDigests({ signal: request.signal }),
      listNotificationChannels({ signal: request.signal }).catch(() => ({ items: [] })),
    ])
    if (request.signal.aborted || current !== revision) return
    rules.value = res.items
    channelInstances.value = chRes.items.filter(isPushChannel)
  } catch (cause) {
    if (request.signal.aborted || current !== revision) return
    error.value = errorMessage(cause)
  } finally {
    if (current === revision) loading.value = false
  }
}

function toggleChannelId(id: string) {
  const list = form.value.channel_ids ?? []
  form.value.channel_ids = list.includes(id) ? list.filter(item => item !== id) : [...list, id]
}

function toggleScope(scope: DigestScope) {
  const exists = form.value.scopes.includes(scope)
  form.value.scopes = exists
    ? form.value.scopes.filter(item => item !== scope)
    : [...form.value.scopes, scope]
}

function openCreate() {
  editingId.value = ''
  const next = defaultForm()
  const defaults = channelInstances.value.filter(item => item.enabled && item.is_default).map(item => item.id)
  if (defaults.length) next.channel_ids = defaults
  form.value = next
  error.value = ''
  notice.value = ''
  modalOpen.value = true
}

function openEdit(rule: TrendDigestRule) {
  editingId.value = rule.id
  form.value = {
    name: rule.name,
    enabled: rule.enabled,
    interval_minutes: rule.interval_minutes,
    channels: [...(rule.channels || [])],
    channel_ids: [...(rule.channel_ids || [])],
    include_in_app: Boolean(rule.include_in_app),
    scopes: [...rule.scopes],
    min_change_pct: rule.min_change_pct,
    top_n: rule.top_n,
    quiet_start: rule.quiet_start ?? '',
    quiet_end: rule.quiet_end ?? '',
  }
  error.value = ''
  notice.value = ''
  modalOpen.value = true
}

function closeModal() {
  if (saving.value) return
  modalOpen.value = false
  editingId.value = ''
}

async function submitRule() {
  if (saving.value) return
  const hasIds = Boolean(form.value.channel_ids?.length)
  const hasLegacy = Boolean(form.value.channels?.length)
  if (!hasIds && !form.value.include_in_app && !hasLegacy) {
    error.value = '请至少勾选一个推送渠道（或勾选站内通知）'
    return
  }
  if (!form.value.scopes.length) {
    error.value = '请至少勾选一个监控范围'
    return
  }
  saving.value = true
  error.value = ''
  notice.value = ''
  try {
    const payload: TrendDigestRuleInput = {
      ...form.value,
      name: form.value.name.trim(),
      channels: hasIds || form.value.include_in_app ? [] : (form.value.channels ?? []),
      channel_ids: form.value.channel_ids ?? [],
      include_in_app: Boolean(form.value.include_in_app),
      quiet_start: form.value.quiet_start?.trim() || null,
      quiet_end: form.value.quiet_end?.trim() || null,
    }
    if (editingId.value) {
      await updateTrendDigest(editingId.value, payload)
      notice.value = `已更新播报规则「${payload.name}」。`
    } else {
      await createTrendDigest(payload)
      notice.value = `已创建播报规则「${payload.name}」。`
    }
    modalOpen.value = false
    editingId.value = ''
    await load()
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    saving.value = false
  }
}

async function toggleEnabled(rule: TrendDigestRule) {
  if (busyId.value) return
  busyId.value = rule.id
  error.value = ''
  notice.value = ''
  try {
    await updateTrendDigest(rule.id, {
      name: rule.name,
      enabled: !rule.enabled,
      interval_minutes: rule.interval_minutes,
      channels: rule.channels ?? [],
      channel_ids: rule.channel_ids ?? [],
      include_in_app: Boolean(rule.include_in_app),
      scopes: rule.scopes,
      min_change_pct: rule.min_change_pct,
      top_n: rule.top_n,
      quiet_start: rule.quiet_start ?? null,
      quiet_end: rule.quiet_end ?? null,
    })
    await load()
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    busyId.value = ''
  }
}

async function removeRule(rule: TrendDigestRule) {
  if (busyId.value) return
  busyId.value = rule.id
  error.value = ''
  notice.value = ''
  try {
    await deleteTrendDigest(rule.id)
    if (preview.value?.rule_id === rule.id) preview.value = null
    notice.value = `已删除播报规则「${rule.name}」。`
    await load()
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    busyId.value = ''
  }
}

async function runPreview(rule: TrendDigestRule) {
  if (busyId.value) return
  busyId.value = rule.id
  error.value = ''
  try {
    preview.value = await previewTrendDigest(rule.id)
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    busyId.value = ''
  }
}

async function runSendNow(rule: TrendDigestRule) {
  if (busyId.value) return
  busyId.value = rule.id
  error.value = ''
  notice.value = ''
  try {
    const res = await sendTrendDigestNow(rule.id)
    const targetNames = describeRuleChannels(rule)
    notice.value = `已将「${rule.name}」（${res.item_count} 条标的）加入 ${targetNames} 发送队列，Worker 将在数秒内投递。`
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    busyId.value = ''
  }
}

function describeRuleChannels(rule: TrendDigestRule): string {
  const names: string[] = []
  if (rule.channel_ids?.length) {
    for (const cid of rule.channel_ids) {
      const found = channelInstances.value.find(item => item.id === cid)
      names.push(found ? found.name : cid.slice(0, 8))
    }
  }
  if (rule.include_in_app) names.push('站内通知')
  if (!names.length && rule.channels?.length) {
    for (const ch of rule.channels) {
      names.push(LEGACY_CHANNEL_LABELS[ch] || ch)
    }
  }
  return names.join(' / ') || '未选择'
}

function scopeName(key: DigestScope): string {
  return SCOPE_OPTIONS.find(item => item.key === key)?.label ?? key
}

onMounted(() => { void load() })
onBeforeUnmount(() => { ++revision; controller?.abort() })
</script>

<template>
  <section class="panel business-panel set-card" data-testid="trend-digest-panel">
    <header class="set-card-head">
      <div class="set-title-row">
        <NIcon :component="BellRing" size="18" class="set-icon" />
        <div>
          <h2>定时趋势播报列表（持仓与候选）</h2>
          <p class="set-sub">每 5 / 15 / 30 / 60 分钟将合约持仓、候选池及股票持仓自选的变化趋势定向推送到所选通知渠道</p>
        </div>
      </div>
      <div class="digest-actions">
        <span class="tr-pill neutral">{{ rules.length }} 条规则</span>
        <NButton type="primary" size="small" data-testid="digest-open-create-btn" @click="openCreate">
          <template #icon><NIcon :component="Plus" /></template>
          新建播报规则
        </NButton>
      </div>
    </header>

    <NAlert v-if="error && !modalOpen" type="error" title="操作失败" class="digest-alert">{{ error }}</NAlert>
    <NAlert v-if="notice" type="success" title="操作完成" class="digest-alert">{{ notice }}</NAlert>

    <div v-if="rules.length" class="table-scroll">
      <table class="data-table digest-table">
        <thead>
          <tr>
            <th>规则名称</th>
            <th>周期 / 门槛</th>
            <th>推送渠道</th>
            <th>监控范围</th>
            <th>状态 / 最近执行</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="rule in rules" :key="rule.id" data-testid="trend-digest-rule">
            <td><strong>{{ rule.name }}</strong></td>
            <td>
              <span class="digest-badge">每 {{ rule.interval_minutes }} 分钟</span>
              <span v-if="rule.min_change_pct !== '0'" class="digest-badge">异动 ≥ {{ rule.min_change_pct }}%</span>
              <span v-if="rule.quiet_start && rule.quiet_end" class="digest-badge">静默 {{ rule.quiet_start }}–{{ rule.quiet_end }}</span>
            </td>
            <td class="digest-cell">{{ describeRuleChannels(rule) }}</td>
            <td class="digest-cell">{{ rule.scopes.map(scopeName).join('、') }}</td>
            <td>
              <span class="tr-pill" :class="rule.enabled ? 'down' : 'neutral'">
                {{ rule.enabled ? '已启用' : '已停用' }}
              </span>
              <small v-if="rule.last_status" class="digest-last">
                {{ STATUS_LABELS[rule.last_status] || rule.last_status }}
                <template v-if="rule.last_sent_at"> · {{ beijingTime(rule.last_sent_at) }}</template>
              </small>
            </td>
            <td>
              <div class="digest-actions">
                <NButton size="tiny" :loading="busyId === rule.id" @click="toggleEnabled(rule)">
                  {{ rule.enabled ? '停用' : '启用' }}
                </NButton>
                <NButton size="tiny" :loading="busyId === rule.id" data-testid="digest-preview-btn" @click="runPreview(rule)">
                  <template #icon><NIcon :component="Eye" /></template>
                  预览
                </NButton>
                <NButton size="tiny" type="primary" :loading="busyId === rule.id" data-testid="digest-send-now-btn" @click="runSendNow(rule)">
                  <template #icon><NIcon :component="Send" /></template>
                  立即试发
                </NButton>
                <NButton size="tiny" @click="openEdit(rule)">编辑</NButton>
                <NButton size="tiny" :loading="busyId === rule.id" @click="removeRule(rule)">
                  <template #icon><NIcon :component="Trash2" /></template>
                </NButton>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-else-if="!loading" class="digest-empty-box">
      <p>尚未配置定时趋势播报（可分别建立 5 分钟异动快报与每小时汇总）。</p>
      <NButton type="primary" size="small" @click="openCreate">
        <template #icon><NIcon :component="Plus" /></template>
        新建首条播报规则
      </NButton>
    </div>

    <div v-if="preview" class="digest-preview" data-testid="digest-preview-box">
      <div class="digest-preview-head">
        <strong>实时预览 · {{ preview.title }}</strong>
        <span>共 {{ preview.item_count }} 只标的 · 最大幅度 {{ preview.max_abs_change_pct ?? '—' }} · {{ preview.triggered_threshold ? '满足推送条件' : '未达异动门槛' }}</span>
        <NButton size="tiny" @click="preview = null">关闭</NButton>
      </div>
      <pre class="digest-preview-text">{{ preview.full_text }}</pre>
    </div>

    <!-- 新增 / 编辑播报规则弹窗 -->
    <div v-if="modalOpen" class="digest-modal-backdrop" data-testid="digest-editor-modal" @click.self="closeModal">
      <section class="digest-modal-card" role="dialog" aria-modal="true" :aria-label="editingId ? '编辑播报规则' : '新建播报规则'">
        <header class="digest-modal-head">
          <h3>{{ editingId ? '编辑播报规则' : '新建播报规则' }}</h3>
          <button type="button" class="digest-close-btn" aria-label="关闭弹窗" @click="closeModal">
            <NIcon :component="X" size="18" />
          </button>
        </header>

        <NAlert v-if="error" type="error" title="保存失败" class="digest-alert">{{ error }}</NAlert>

        <form class="digest-form" @submit.prevent="submitRule">
          <div class="digest-grid">
            <label>规则名称
              <input v-model.trim="form.name" required maxlength="80" placeholder="例如：5分钟合约异动快报" data-testid="digest-name-input">
            </label>
            <label>播报周期
              <select v-model.number="form.interval_minutes" data-testid="digest-interval-select">
                <option v-for="opt in INTERVAL_OPTIONS" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
              </select>
            </label>
            <label>异动门槛（%，0 表示定时必发）
              <input v-model.trim="form.min_change_pct" placeholder="0" data-testid="digest-threshold-input">
            </label>
            <label>每类最多展示条数（3–50）
              <input v-model.number="form.top_n" type="number" min="3" max="50">
            </label>
            <label>静默开始（北京时间 HH:MM，可选）
              <input v-model.trim="form.quiet_start" placeholder="如 01:00">
            </label>
            <label>静默结束（北京时间 HH:MM，可选）
              <input v-model.trim="form.quiet_end" placeholder="如 08:00">
            </label>
          </div>

          <fieldset class="digest-checks">
            <legend>推送渠道（从已建通知渠道列表中自由多选）</legend>
            <label v-for="ch in channelInstances" :key="ch.id" class="digest-check" :class="{ muted: !ch.enabled }">
              <input
                type="checkbox"
                :disabled="!ch.enabled"
                :checked="(form.channel_ids ?? []).includes(ch.id)"
                @change="toggleChannelId(ch.id)"
              >
              <span>{{ ch.name }} <small>({{ channelTypeLabels[ch.channel_type] }})</small></span>
            </label>
            <label class="digest-check">
              <input v-model="form.include_in_app" type="checkbox">
              <span>站内通知</span>
            </label>
            <small v-if="!channelInstances.length" class="digest-empty-inline">请先在「渠道列表」页签添加外部通知渠道。</small>
          </fieldset>

          <fieldset class="digest-checks">
            <legend>监控范围</legend>
            <label v-for="opt in SCOPE_OPTIONS" :key="opt.key" class="digest-check">
              <input type="checkbox" :checked="form.scopes.includes(opt.key)" @change="toggleScope(opt.key)">
              <span>{{ opt.label }}</span>
            </label>
          </fieldset>

          <div class="digest-form-foot">
            <label class="digest-check">
              <input v-model="form.enabled" type="checkbox">
              <span>保存后立即启用定时播报</span>
            </label>
            <div class="digest-actions">
              <NButton size="small" :disabled="saving" @click="closeModal">取消</NButton>
              <NButton type="primary" size="small" :loading="saving" attr-type="submit" data-testid="digest-save-btn">
                {{ editingId ? '保存修改' : '确认添加' }}
              </NButton>
            </div>
          </div>
        </form>
      </section>
    </div>
  </section>
</template>

<style scoped>
.set-card { padding: 16px; display: grid; gap: 12px; }
.set-card-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.set-title-row { display: flex; align-items: flex-start; gap: 8px; }
.set-icon { color: #2563eb; margin-top: 2px; }
.set-card-head h2 { margin: 0; font-size: 15px; color: #0f172a; }
.set-sub { margin: 3px 0 0; font-size: 12px; color: #64748b; }
.digest-alert { margin-bottom: 4px; }
.digest-table { width: 100%; border-collapse: collapse; }
.digest-table th, .digest-table td { text-align: left; padding: 10px; border-bottom: 1px solid #e6ebf1; font-size: 13px; vertical-align: middle; }
.digest-table th { font-size: 12px; color: #64748b; font-weight: 600; background: #f8fafc; }
.digest-cell { max-width: 240px; font-size: 12.5px; color: #475569; overflow-wrap: anywhere; }
.digest-last { display: block; margin-top: 4px; font-size: 11.5px; color: #64748b; }
.digest-badge { display: inline-block; margin: 0 4px 4px 0; font-size: 11px; padding: 2px 7px; border-radius: 999px; background: #eef2ff; color: #3730a3; }
.digest-actions { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.digest-empty-box { padding: 28px 16px; text-align: center; display: grid; justify-items: center; gap: 12px; color: #64748b; font-size: 13px; }
.digest-empty-box p { margin: 0; }
.digest-empty-inline { font-size: 12px; color: #64748b; }
.digest-preview { padding: 12px; border: 1px solid #bfdbfe; border-radius: 10px; background: #eff6ff; display: grid; gap: 8px; }
.digest-preview-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; font-size: 12px; color: #1e3a8a; }
.digest-preview-text { margin: 0; white-space: pre-wrap; word-break: break-word; font-size: 12px; line-height: 1.5; max-height: 300px; overflow: auto; background: #fff; padding: 10px; border-radius: 6px; border: 1px solid #dbeafe; color: #0f172a; }
.digest-modal-backdrop { position: fixed; inset: 0; z-index: 1200; background: rgba(15, 23, 42, 0.45); display: flex; align-items: center; justify-content: center; padding: 16px; }
.digest-modal-card { width: min(640px, 100%); max-height: 90vh; overflow: auto; background: #fff; border-radius: 12px; border: 1px solid #dbe4f0; box-shadow: 0 20px 50px rgba(15, 23, 42, 0.2); padding: 18px 20px; display: grid; gap: 12px; }
.digest-modal-head { display: flex; align-items: center; justify-content: space-between; }
.digest-modal-head h3 { margin: 0; font-size: 16px; color: #0f172a; }
.digest-close-btn { border: 0; background: transparent; color: #64748b; cursor: pointer; padding: 4px; border-radius: 6px; }
.digest-close-btn:hover { background: #f1f5f9; color: #0f172a; }
.digest-form { display: grid; gap: 12px; }
.digest-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
@media (max-width: 640px) { .digest-grid { grid-template-columns: 1fr; } }
.digest-grid label { display: grid; gap: 4px; font-size: 12px; color: #334155; }
.digest-grid input, .digest-grid select { padding: 7px 9px; border: 1px solid #cbd5e1; border-radius: 7px; font-size: 13px; background: #fff; color: #0f172a; }
.digest-checks { border: 1px solid #e2e8f0; border-radius: 8px; padding: 8px 10px; margin: 0; display: flex; flex-wrap: wrap; gap: 12px; }
.digest-checks legend { font-size: 12px; color: #475569; padding: 0 4px; }
.digest-check { display: inline-flex; align-items: center; gap: 6px; font-size: 13px; color: #1e293b; cursor: pointer; }
.digest-check.muted { opacity: 0.55; }
.digest-check small { color: #64748b; }
.digest-form-foot { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; padding-top: 8px; border-top: 1px solid #e2e8f0; }
</style>
