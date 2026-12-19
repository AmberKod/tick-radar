<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { NAlert, NButton, NIcon } from 'naive-ui'
import { BellRing, Eye, Plus, Send, Trash2 } from 'lucide-vue-next'
import { errorMessage } from '../../../shared/api/client'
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

const CHANNEL_OPTIONS: { key: DigestChannel; label: string }[] = [
  { key: 'FEISHU', label: '飞书群机器人（群卡片）' },
  { key: 'FEISHU_APP', label: '飞书应用机器人（私聊/群卡片）' },
  { key: 'EMAIL', label: '邮箱（SMTP）' },
  { key: 'TELEGRAM', label: 'Telegram' },
  { key: 'BARK', label: 'Bark' },
  { key: 'IN_APP', label: '站内通知' },
]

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
    channels: ['FEISHU', 'EMAIL'],
    scopes: ['BITGET_POSITIONS', 'BINANCE_POSITIONS', 'BITGET_CANDIDATES', 'BINANCE_CANDIDATES'],
    min_change_pct: '0',
    top_n: 12,
    quiet_start: '',
    quiet_end: '',
  }
}

const rules = ref<TrendDigestRule[]>([])
const loading = ref(false)
const saving = ref(false)
const busyId = ref('')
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
    const res = await getTrendDigests({ signal: request.signal })
    if (request.signal.aborted || current !== revision) return
    rules.value = res.items
  } catch (cause) {
    if (request.signal.aborted || current !== revision) return
    error.value = errorMessage(cause)
  } finally {
    if (current === revision) loading.value = false
  }
}

function toggleChannel(channel: DigestChannel) {
  const exists = form.value.channels.includes(channel)
  form.value.channels = exists
    ? form.value.channels.filter(item => item !== channel)
    : [...form.value.channels, channel]
}

function toggleScope(scope: DigestScope) {
  const exists = form.value.scopes.includes(scope)
  form.value.scopes = exists
    ? form.value.scopes.filter(item => item !== scope)
    : [...form.value.scopes, scope]
}

function startEdit(rule: TrendDigestRule) {
  editingId.value = rule.id
  form.value = {
    name: rule.name,
    enabled: rule.enabled,
    interval_minutes: rule.interval_minutes,
    channels: [...rule.channels],
    scopes: [...rule.scopes],
    min_change_pct: rule.min_change_pct,
    top_n: rule.top_n,
    quiet_start: rule.quiet_start ?? '',
    quiet_end: rule.quiet_end ?? '',
  }
  error.value = ''
  notice.value = ''
}

function resetForm() {
  editingId.value = ''
  form.value = defaultForm()
}

async function submitRule() {
  if (saving.value) return
  if (!form.value.channels.length) {
    error.value = '请至少勾选一个推送渠道'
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
    resetForm()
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
      channels: rule.channels,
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
    if (editingId.value === rule.id) resetForm()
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
    notice.value = `已将「${rule.name}」（${res.item_count} 条标的）加入 ${res.channels.join(' / ')} 发送队列，Worker 将在数秒内投递。`
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    busyId.value = ''
  }
}

function channelName(key: DigestChannel): string {
  return CHANNEL_OPTIONS.find(item => item.key === key)?.label.replace(/（.*）/, '') ?? key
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
          <h2>定时趋势播报（持仓与候选）</h2>
          <p class="set-sub">每 5 / 15 / 30 / 60 分钟将合约持仓、候选池及股票持仓自选的变化趋势定向推送到飞书卡片、邮箱或 Telegram</p>
        </div>
      </div>
      <span class="tr-pill neutral">{{ rules.length }} 条规则</span>
    </header>

    <NAlert v-if="error" type="error" title="操作失败" class="digest-alert">{{ error }}</NAlert>
    <NAlert v-if="notice" type="success" title="操作完成" class="digest-alert">{{ notice }}</NAlert>

    <div v-if="rules.length" class="digest-list">
      <article v-for="rule in rules" :key="rule.id" class="digest-item" data-testid="trend-digest-rule">
        <div class="digest-item-head">
          <div>
            <strong>{{ rule.name }}</strong>
            <span class="tr-pill" :class="rule.enabled ? 'down' : 'neutral'">
              {{ rule.enabled ? '已启用' : '已停用' }}
            </span>
            <span class="digest-badge">每 {{ rule.interval_minutes }} 分钟</span>
            <span v-if="rule.min_change_pct !== '0'" class="digest-badge">异动 ≥ {{ rule.min_change_pct }}%</span>
            <span v-if="rule.quiet_start && rule.quiet_end" class="digest-badge">静默 {{ rule.quiet_start }}–{{ rule.quiet_end }}</span>
          </div>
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
            <NButton size="tiny" @click="startEdit(rule)">编辑</NButton>
            <NButton size="tiny" :loading="busyId === rule.id" @click="removeRule(rule)">
              <template #icon><NIcon :component="Trash2" /></template>
            </NButton>
          </div>
        </div>
        <div class="digest-meta">
          <span>渠道：{{ rule.channels.map(channelName).join('、') }}</span>
          <span>范围：{{ rule.scopes.map(scopeName).join('、') }}</span>
          <span v-if="rule.last_status">
            最近：{{ STATUS_LABELS[rule.last_status] || rule.last_status }}
            <template v-if="rule.last_sent_at">（{{ beijingTime(rule.last_sent_at) }}）</template>
          </span>
        </div>
      </article>
    </div>
    <p v-else-if="!loading" class="digest-empty">尚未配置定时趋势播报，请在下方创建首条规则（可分别建立 5 分钟快报与每小时汇总）。</p>

    <div v-if="preview" class="digest-preview" data-testid="digest-preview-box">
      <div class="digest-preview-head">
        <strong>实时预览 · {{ preview.title }}</strong>
        <span>共 {{ preview.item_count }} 只标的 · 最大幅度 {{ preview.max_abs_change_pct ?? '—' }} · {{ preview.triggered_threshold ? '满足推送条件' : '未达异动门槛' }}</span>
        <NButton size="tiny" @click="preview = null">关闭</NButton>
      </div>
      <pre class="digest-preview-text">{{ preview.full_text }}</pre>
    </div>

    <form class="digest-form" @submit.prevent="submitRule">
      <h3>{{ editingId ? '编辑播报规则' : '新建播报规则' }}</h3>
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
        <label>每类最多展示条数（3–30）
          <input v-model.number="form.top_n" type="number" min="3" max="30">
        </label>
        <label>静默开始（北京时间 HH:MM，可选）
          <input v-model.trim="form.quiet_start" placeholder="如 01:00">
        </label>
        <label>静默结束（北京时间 HH:MM，可选）
          <input v-model.trim="form.quiet_end" placeholder="如 08:00">
        </label>
      </div>

      <fieldset class="digest-checks">
        <legend>推送渠道（只发勾选渠道，不会误发其他渠道）</legend>
        <label v-for="opt in CHANNEL_OPTIONS" :key="opt.key" class="digest-check">
          <input type="checkbox" :checked="form.channels.includes(opt.key)" @change="toggleChannel(opt.key)">
          <span>{{ opt.label }}</span>
        </label>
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
          <NButton v-if="editingId" size="small" @click="resetForm">取消编辑</NButton>
          <NButton type="primary" size="small" :loading="saving" attr-type="submit" data-testid="digest-save-btn">
            <template #icon><NIcon :component="Plus" /></template>
            {{ editingId ? '保存修改' : '添加播报规则' }}
          </NButton>
        </div>
      </div>
    </form>
  </section>
</template>

<style scoped>
.digest-alert { margin-bottom: 10px; }
.digest-list { display: grid; gap: 10px; margin-bottom: 14px; }
.digest-item { padding: 12px; border: 1px solid #e2e8f0; border-radius: 10px; background: #f8fafc; display: grid; gap: 6px; }
.digest-item-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.digest-item-head > div:first-child { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.digest-badge { font-size: 11px; padding: 2px 7px; border-radius: 999px; background: #eef2ff; color: #3730a3; }
.digest-actions { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.digest-meta { display: flex; flex-wrap: wrap; gap: 12px; font-size: 12px; color: #475569; }
.digest-empty { margin: 0 0 12px; font-size: 13px; color: #64748b; }
.digest-preview { margin-bottom: 14px; padding: 12px; border: 1px solid #bfdbfe; border-radius: 10px; background: #eff6ff; display: grid; gap: 8px; }
.digest-preview-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; font-size: 12px; color: #1e3a8a; }
.digest-preview-text { margin: 0; white-space: pre-wrap; word-break: break-word; font-size: 12px; line-height: 1.5; max-height: 300px; overflow: auto; background: #fff; padding: 10px; border-radius: 6px; border: 1px solid #dbeafe; color: #0f172a; }
.digest-form { padding-top: 12px; border-top: 1px solid #e2e8f0; display: grid; gap: 12px; }
.digest-form h3 { margin: 0; font-size: 14px; color: #0f172a; }
.digest-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 10px; }
.digest-grid label { display: grid; gap: 4px; font-size: 12px; color: #334155; }
.digest-grid input, .digest-grid select { padding: 7px 9px; border: 1px solid #cbd5e1; border-radius: 7px; font-size: 13px; background: #fff; color: #0f172a; }
.digest-checks { border: 1px solid #e2e8f0; border-radius: 8px; padding: 8px 10px; margin: 0; display: flex; flex-wrap: wrap; gap: 12px; }
.digest-checks legend { font-size: 12px; color: #475569; padding: 0 4px; }
.digest-check { display: inline-flex; align-items: center; gap: 6px; font-size: 13px; color: #1e293b; cursor: pointer; }
.digest-form-foot { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
</style>
