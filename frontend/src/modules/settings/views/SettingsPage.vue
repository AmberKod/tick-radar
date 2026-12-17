<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { NAlert, NButton, NIcon } from 'naive-ui'
import { RefreshCw, Send, ShieldCheck, BellRing, Cpu, ArrowUpRight, Radio } from 'lucide-vue-next'
import { getChannels, testNotification } from '../../notifications/api'
import { getCapabilities, getSourcesHealth } from '../../market/api'
import type { CapabilitiesResponse, SourceHealthItem } from '../../market/types'
import CapabilityMatrix from '../components/CapabilityMatrix.vue'
import { channelLabels } from '../../notifications/composables/useNotifications'
import type { NotificationChannels } from '../../notifications/types'
import { useSystemStore } from '../../system/stores/system'
import { useAuthStore } from '../../auth'
import { errorMessage } from '../../../shared/api/client'
import { beijingTime } from '../../portfolio/composables/format'
import { disableEmailSettings, getEmailSettings, saveEmailSettings } from '../api'
import type { EmailSettings } from '../api'

const system = useSystemStore()
const auth = useAuthStore()

const channels = ref<NotificationChannels | null>(null)
const emailSettings = ref<EmailSettings | null>(null)
const emailForm = ref({ host: '', port: 587, security: 'starttls' as 'starttls' | 'ssl', username: '', password: '', clear_password: false, from_address: '', to_addresses: '' })
const savingEmail = ref(false)
const sources = ref<SourceHealthItem[]>([])
const capabilities = ref<CapabilitiesResponse | null>(null)
const loading = ref(false)
const testing = ref(false)
const notice = ref('')
const error = ref('')

let controller: AbortController | undefined
let revision = 0

const taskLabels: Record<string, string> = {
  quote_collector: '股票行情采集（50 槽位）',
  finnhub_ws_collector: 'Finnhub 美股 WebSocket 实时推流',
  exchange_quote_collector: '币股独立观察采集（20 槽位）',
  exchange_ws_collector: 'Bitget 币股 WebSocket 实时推流',
  alert_engine: '预警规则评估引擎',
  notification_dispatcher: '站内通知投递器',
  daily_snapshot: '组合日终观察快照',
  schedule_reminder: 'A股尾盘定时提醒',
  notification_channel_dispatcher: '外部通知渠道投递器',
}

const statusPill = (status: string) => {
  if (status === 'success' || status === 'healthy') return { cls: 'down', text: '运行正常' }
  if (status === 'idle' || status === 'waiting') return { cls: 'brand', text: status === 'idle' ? '待机' : '等待首次运行' }
  if (status === 'disabled') return { cls: 'neutral', text: '未启用' }
  return { cls: 'warn', text: status }
}

const configuredExternalCount = computed(() =>
  (channels.value?.items || []).filter(item => item.channel !== 'IN_APP' && item.configured).length,
)

function sourcePill(item: SourceHealthItem) {
  if (!item.enabled) return { cls: 'neutral', text: '未启用' }
  if (item.circuit_status === 'open') return { cls: 'up', text: `熔断冷却 ${item.cooldown_remaining_seconds}s` }
  if (item.circuit_status === 'half_open') return { cls: 'warn', text: '半开试探' }
  return { cls: 'down', text: '正常' }
}

async function refresh() {
  const current = ++revision
  controller?.abort()
  const request = new AbortController()
  controller = request
  loading.value = true
  error.value = ''
  try {
    const [ch, src, cap, email] = await Promise.all([
      getChannels({ signal: request.signal }),
      getSourcesHealth({ signal: request.signal }).catch(() => null),
      getCapabilities({ signal: request.signal }).catch(() => null),
      getEmailSettings(),
      system.refresh(),
    ])
    if (request.signal.aborted || current !== revision) return
    channels.value = ch
    emailSettings.value = email
    emailForm.value = {
      host: email.host,
      port: email.port,
      security: email.security,
      username: email.username,
      password: '',
      clear_password: false,
      from_address: email.from_address,
      to_addresses: email.to_addresses,
    }
    if (src) sources.value = src.sources
    capabilities.value = cap
  } catch (cause) {
    if (request.signal.aborted || current !== revision) return
    error.value = errorMessage(cause)
  } finally {
    if (current === revision) loading.value = false
  }
}

// 测试通知的 request_id 由后端按 UUID 校验，不能用自定义前缀字符串。
function newRequestId(): string {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, char => {
    const random = (Math.random() * 16) | 0
    const value = char === 'x' ? random : (random & 0x3) | 0x8
    return value.toString(16)
  })
}

async function sendTest() {
  if (testing.value) return
  testing.value = true
  notice.value = ''
  error.value = ''
  try {
    await testNotification({ request_id: newRequestId() })
    notice.value = '已写入测试通知队列：站内收件箱与已配置的外部渠道将由后台 Worker 投递，请前往「预警与通知」查看投递状态。'
  } catch (cause) {
    error.value = `发送测试通知失败：${errorMessage(cause)}`
  } finally {
    testing.value = false
  }
}

async function saveEmail() {
  if (savingEmail.value) return
  savingEmail.value = true
  notice.value = ''
  error.value = ''
  try {
    await saveEmailSettings(emailForm.value)
    notice.value = '邮件渠道配置已保存，后台 Worker 会自动加载。'
    await refresh()
  } catch (cause) {
    error.value = `保存邮件配置失败：${errorMessage(cause)}`
  } finally {
    savingEmail.value = false
  }
}

async function disableEmail() {
  if (savingEmail.value) return
  savingEmail.value = true
  notice.value = ''
  error.value = ''
  try {
    await disableEmailSettings()
    notice.value = '邮件通知已停用。'
    await refresh()
  } catch (cause) {
    error.value = `停用邮件通知失败：${errorMessage(cause)}`
  } finally {
    savingEmail.value = false
  }
}

onMounted(() => { void refresh() })
onBeforeUnmount(() => { ++revision; controller?.abort() })
</script>

<template>
  <div class="business-page settings-page" data-testid="settings-page">
    <section class="page-heading">
      <div>
        <div class="eyebrow">SYSTEM SETTINGS</div>
        <h1>系统设置</h1>
        <p>查看通知渠道接入状态、一键测试推送、后台任务运行配置与当前会话安全策略。</p>
      </div>
      <div class="set-actions">
        <RouterLink to="/system" class="tr-btn">底层健康诊断 <NIcon :component="ArrowUpRight" size="14" /></RouterLink>
        <NButton type="primary" size="small" :loading="loading" @click="refresh">
          <template #icon><NIcon :component="RefreshCw" /></template>
          刷新配置状态
        </NButton>
      </div>
    </section>

    <NAlert v-if="error" type="error">{{ error }}</NAlert>
    <NAlert v-if="notice" type="success">{{ notice }}</NAlert>

    <div class="set-grid">
      <!-- 外部通知渠道配置与测试 -->
      <section class="panel business-panel set-card">
        <header class="set-card-head">
          <div class="set-title-row">
            <NIcon :component="BellRing" size="18" class="set-icon" />
            <div>
              <h2>通知渠道状态</h2>
              <p class="set-sub">SMTP 邮件在本页配置；其他外部渠道仍使用服务端环境变量，前端不展示密钥</p>
            </div>
          </div>
          <NButton size="small" type="primary" :loading="testing" data-testid="settings-test-notify" @click="sendTest">
            <template #icon><NIcon :component="Send" /></template>
            发送测试通知
          </NButton>
        </header>

        <form class="email-config" autocomplete="off" @submit.prevent="saveEmail">
          <div class="email-heading">
            <div>
              <strong>邮件通知（SMTP）</strong>
              <small>此处保存，密码加密存储且不会回显；Worker 会自动加载新配置。</small>
            </div>
            <span class="tr-pill" :class="emailSettings?.configured ? 'down' : 'neutral'">
              {{ emailSettings?.configured ? '已启用' : '未配置' }}
            </span>
          </div>
          <div class="email-grid">
            <label>SMTP 主机<input v-model.trim="emailForm.host" required maxlength="253" placeholder="smtp.example.com"></label>
            <label>端口<input v-model.number="emailForm.port" type="number" min="1" max="65535" required></label>
            <label>安全连接<select v-model="emailForm.security"><option value="starttls">STARTTLS</option><option value="ssl">SSL</option></select></label>
            <label>SMTP 用户名<input v-model.trim="emailForm.username" name="smtp-account" maxlength="256" autocomplete="off" autocapitalize="off" spellcheck="false"></label>
            <label>SMTP 密码<input v-model="emailForm.password" name="smtp-auth-code" type="password" maxlength="512" autocomplete="new-password" :placeholder="emailSettings?.password_configured ? '留空则保留已保存密码' : '需要认证时填写'"></label>
            <label>发件人<input v-model.trim="emailForm.from_address" type="email" required maxlength="320" placeholder="alerts@example.com"></label>
            <label class="email-wide">收件人<input v-model.trim="emailForm.to_addresses" required maxlength="2000" placeholder="name@example.com, team@example.com"><small>多个地址用英文逗号分隔</small></label>
          </div>
          <label class="email-clear"><input v-model="emailForm.clear_password" type="checkbox">清除已保存的 SMTP 密码</label>
          <div class="email-actions">
            <NButton type="primary" size="small" :loading="savingEmail" data-testid="settings-save-email" attr-type="submit">保存邮件配置</NButton>
            <NButton v-if="emailSettings?.configured" size="small" :loading="savingEmail" @click="disableEmail">停用邮件渠道</NButton>
          </div>
        </form>

        <div v-if="channels?.items.length" class="channel-list">
          <div v-for="item in channels.items" :key="item.channel" class="channel-row">
            <div>
              <strong>{{ channelLabels[item.channel] || item.channel }}</strong>
              <small>{{ item.channel === 'IN_APP' ? '默认内置站内收件箱' : item.channel === 'EMAIL' ? '通过本页 SMTP 配置发送邮件' : '通过服务端环境变量配置 Webhook / Token' }}</small>
            </div>
            <span class="tr-pill" :class="item.configured ? 'down' : 'neutral'">
              {{ item.configured ? '已配置' : '未配置' }}
            </span>
          </div>
        </div>
        <p v-else class="set-muted">正在读取通知渠道状态…</p>

        <div class="set-tip">
          <template v-if="configuredExternalCount === 0">
            尚未配置飞书 / Bark / Telegram 外部渠道时，可在仓库根目录 <code>.env</code> 填写对应 Webhook 或 Bot Token；邮件 SMTP 参数可直接在本页配置。
          </template>
          <template v-else>
            已启用 {{ configuredExternalCount }} 个外部通知渠道，点击上方「发送测试通知」即可验证真实送达。
          </template>
        </div>
      </section>

      <!-- 安全与会话信息 -->
      <section class="panel business-panel set-card">
        <header class="set-card-head">
          <div class="set-title-row">
            <NIcon :component="ShieldCheck" size="18" class="set-icon" />
            <div>
              <h2>登录与访问安全</h2>
              <p class="set-sub">全站强制认证 · 单用户安全会话</p>
            </div>
          </div>
          <span class="tr-pill down">全站门禁已启用</span>
        </header>

        <div class="kv-list">
          <div class="kv-row">
            <span>当前登录身份</span>
            <strong>{{ auth.username || 'API Token 会话' }}</strong>
          </div>
          <div class="kv-row">
            <span>会话机制</span>
            <strong>Redis HttpOnly Cookie（7 天保活） + Bearer 兼容</strong>
          </div>
          <div class="kv-row">
            <span>接口保护范围</span>
            <strong>全部 <code>/api/v1/*</code> 业务与行情接口强制鉴权</strong>
          </div>
          <div class="kv-row">
            <span>修改账号与密码</span>
            <strong>编辑服务端 <code>.env</code> 中 <code>TR_AUTH_USERNAME</code> / <code>TR_AUTH_PASSWORD</code></strong>
          </div>
        </div>
      </section>
    </div>

    <!-- 行情数据源与熔断健康总览 -->
    <section class="panel business-panel set-card" data-testid="settings-sources-health">
      <header class="set-card-head">
        <div class="set-title-row">
          <NIcon :component="Radio" size="18" class="set-icon" />
          <div>
            <h2>行情数据源与熔断健康</h2>
            <p class="set-sub">多源路由、独立代理隔离与连续失败自动熔断冷却状态</p>
          </div>
        </div>
        <span class="tr-pill brand">{{ sources.filter(item => item.enabled).length }} / {{ sources.length }} 已启用</span>
      </header>

      <div v-if="sources.length" class="task-grid">
        <article v-for="item in sources" :key="item.name" class="task-card">
          <div class="task-top">
            <strong>{{ item.label }}</strong>
            <span class="tr-pill" :class="sourcePill(item).cls">{{ sourcePill(item).text }}</span>
          </div>
          <p>{{ item.note }}</p>
          <small>
            市场：{{ item.markets.join(' / ') }} · 通道：{{ item.transport }}
            <template v-if="item.proxy_configured"> · 独立代理</template>
            <template v-if="item.last_error_code"> · 最近错误：{{ item.last_error_code }}</template>
          </small>
        </article>
      </div>
      <p v-else class="set-muted">正在读取行情数据源状态…</p>
    </section>

    <!-- 数据集 × 市场能力矩阵（只读契约） -->
    <CapabilityMatrix :capabilities="capabilities" />

    <!-- 后台任务与采集运行配置 -->
    <section class="panel business-panel set-card">
      <header class="set-card-head">
        <div class="set-title-row">
          <NIcon :component="Cpu" size="18" class="set-icon" />
          <div>
            <h2>后台采集与任务调度状态</h2>
            <p class="set-sub">独立 Worker 单实例运行 · 心跳实时诊断</p>
          </div>
        </div>
        <span class="tr-pill" :class="system.connected ? 'down' : 'warn'">
          {{ system.connected ? '服务在线' : '连接异常' }}
        </span>
      </header>

      <div v-if="system.status?.tasks.length" class="task-grid">
        <article v-for="task in system.status.tasks" :key="task.name" class="task-card">
          <div class="task-top">
            <strong>{{ taskLabels[task.name] || task.name }}</strong>
            <span class="tr-pill" :class="statusPill(task.status).cls">{{ statusPill(task.status).text }}</span>
          </div>
          <p>{{ task.detail }}</p>
          <small v-if="task.last_success_at">最近成功：{{ beijingTime(task.last_success_at) }}</small>
          <small v-else>尚未产生成功记录</small>
        </article>
      </div>
      <p v-else class="set-muted">暂未读取到 Worker 任务状态。</p>
    </section>
  </div>
</template>

<style scoped>
.settings-page { gap: 20px; }
.set-actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.set-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 18px; }
.set-card { display: grid; gap: 16px; align-content: start; }
.set-card-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap; }
.set-card-head h2 { margin-bottom: 0; }
.set-title-row { display: flex; align-items: flex-start; gap: 10px; }
.set-icon { color: var(--tr-brand); margin-top: 2px; flex-shrink: 0; }
.set-sub { font-size: 12px; color: var(--tr-text-muted); margin-top: 3px; }
.channel-list, .kv-list { display: grid; gap: 8px; }
.email-config { display: grid; gap: 12px; padding: 14px; border-radius: 10px; background: var(--tr-surface-soft); border: 1px solid var(--tr-border); }
.email-heading, .email-actions { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.email-heading strong, .email-grid label { color: var(--tr-text); font-size: 12px; font-weight: 600; }
.email-heading small, .email-grid small { display: block; color: var(--tr-text-muted); font-size: 11px; font-weight: 400; margin-top: 3px; }
.email-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.email-grid label { display: grid; gap: 5px; }
.email-grid input, .email-grid select { min-width: 0; width: 100%; padding: 8px 9px; border-radius: 7px; color: var(--tr-text); background: var(--tr-surface); border: 1px solid var(--tr-border); font: inherit; font-size: 12px; }
.email-wide { grid-column: 1 / -1; }
.email-clear { display: flex; align-items: center; gap: 7px; color: var(--tr-text-secondary); font-size: 12px; }
.email-actions { justify-content: flex-start; }
.channel-row, .kv-row { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 10px 12px; border-radius: 10px; background: var(--tr-surface-soft); border: 1px solid var(--tr-border); }
.channel-row strong, .kv-row strong { font-size: 13px; color: var(--tr-text); }
.channel-row small { display: block; font-size: 11px; color: var(--tr-text-muted); margin-top: 2px; }
.kv-row span { font-size: 12px; color: var(--tr-text-secondary); }
.set-tip { font-size: 12px; line-height: 1.7; color: var(--tr-text-secondary); padding: 10px 12px; border-radius: 9px; background: var(--tr-brand-soft); }
.set-muted { font-size: 12px; color: var(--tr-text-muted); }
.task-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }
.task-card { padding: 13px 14px; border-radius: 10px; background: var(--tr-surface-soft); border: 1px solid var(--tr-border); display: grid; gap: 6px; }
.task-top { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.task-top strong { font-size: 13px; color: var(--tr-text); }
.task-card p { font-size: 12px; color: var(--tr-text-secondary); line-height: 1.5; }
.task-card small { font-size: 11px; color: var(--tr-text-muted); }
code { padding: 1px 5px; border-radius: 4px; background: rgba(15, 23, 42, 0.06); font-family: var(--tr-mono); font-size: 11px; }

@media (max-width: 1040px) {
  .set-grid { grid-template-columns: 1fr; }
  .task-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 640px) {
  .task-grid, .email-grid { grid-template-columns: 1fr; }
  .email-wide { grid-column: auto; }
  .kv-row { flex-direction: column; align-items: flex-start; }
}
</style>
