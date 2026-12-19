<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { NAlert, NButton, NIcon } from 'naive-ui'
import { RefreshCw, Send, ShieldCheck, BellRing, Cpu, ArrowUpRight, Radio, Wallet } from 'lucide-vue-next'
import { getChannels, testNotification } from '../../notifications/api'
import { getCapabilities, getSourcesHealth } from '../../market/api'
import type { CapabilitiesResponse, SourceHealthItem } from '../../market/types'
import CapabilityMatrix from '../components/CapabilityMatrix.vue'
import TrendDigestPanel from '../components/TrendDigestPanel.vue'
import { channelLabels } from '../../notifications/composables/useNotifications'
import type { NotificationChannels } from '../../notifications/types'
import { useSystemStore } from '../../system/stores/system'
import { useAuthStore } from '../../auth'
import { errorMessage } from '../../../shared/api/client'
import { beijingTime } from '../../portfolio/composables/format'
import { disableEmailSettings, getEmailSettings, saveEmailSettings } from '../api'
import type { EmailSettings } from '../api'
import {
  disableBinanceAccountSettings,
  disableBitgetAccountSettings,
  disableChannelSettings,
  getBinanceAccountSettings,
  getBitgetAccountSettings,
  getChannelSettings,
  saveBitgetAccountSettings,
  saveBinanceAccountSettings,
  saveChannelSettings,
} from '../api'
import type {
  BinanceAccountSettings,
  BitgetAccountSettings,
  ChannelSettings,
  NotificationChannelName,
} from '../api'

const system = useSystemStore()
const auth = useAuthStore()

const channels = ref<NotificationChannels | null>(null)
const emailSettings = ref<EmailSettings | null>(null)
const emailForm = ref({ host: '', port: 587, security: 'starttls' as 'starttls' | 'ssl', username: '', password: '', clear_password: false, from_address: '', to_addresses: '' })
const savingEmail = ref(false)
const channelSettings = ref<ChannelSettings[]>([])
const savingChannel = ref<NotificationChannelName | ''>('')
const bitgetSettings = ref<BitgetAccountSettings | null>(null)
const bitgetForm = ref({ api_key: '', api_secret: '', passphrase: '' })
const savingBitget = ref(false)
const binanceSettings = ref<BinanceAccountSettings | null>(null)
const binanceForm = ref({ api_key: '', api_secret: '' })
const savingBinance = ref(false)
const channelForms = ref({
  FEISHU: { webhook_url: '', secret: '', clear_secret: false },
  FEISHU_APP: {
    feishu_domain: 'https://open.feishu.cn',
    app_id: '',
    app_secret: '',
    receive_id_type: 'open_id',
    receive_id: '',
  },
  BARK: { server_url: 'https://api.day.app', device_key: '', clear_device_key: false },
  TELEGRAM: { bot_token: '', chat_id: '', proxy_url: '', clear_proxy: false },
})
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
  exchange_account_collector: 'Bitget / 币安合约持仓只读采集',
  alert_engine: '预警规则评估引擎',
  notification_dispatcher: '站内通知投递器',
  daily_snapshot: '组合日终观察快照',
  schedule_reminder: 'A股尾盘定时提醒',
  notification_channel_dispatcher: '外部通知渠道投递器',
  trend_digest_dispatcher: '定时趋势播报调度器',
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
    const opts = { signal: request.signal }
    const [chRes, srcRes, capRes, emailRes, channelConfigRes, bitgetRes, binanceRes] = await Promise.allSettled([
      getChannels(opts),
      getSourcesHealth(opts),
      getCapabilities(opts),
      getEmailSettings(opts),
      getChannelSettings(opts),
      getBitgetAccountSettings(opts),
      getBinanceAccountSettings(opts),
      system.refresh(),
    ])
    if (request.signal.aborted || current !== revision) return
    const failedParts: string[] = []
    if (chRes.status === 'fulfilled') channels.value = chRes.value
    else failedParts.push(`通知渠道状态（${errorMessage(chRes.reason)}）`)
    if (emailRes.status === 'fulfilled') {
      const email = emailRes.value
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
    } else {
      failedParts.push(`邮件配置（${errorMessage(emailRes.reason)}）`)
    }
    if (channelConfigRes.status === 'fulfilled') {
      const channelConfig = channelConfigRes.value
      channelSettings.value = channelConfig.items
      const feishuApp = channelConfig.items.find(item => item.channel === 'FEISHU_APP')
      const bark = channelConfig.items.find(item => item.channel === 'BARK')
      const telegram = channelConfig.items.find(item => item.channel === 'TELEGRAM')
      channelForms.value = {
        FEISHU: { webhook_url: '', secret: '', clear_secret: false },
        FEISHU_APP: {
          feishu_domain: feishuApp?.feishu_domain || 'https://open.feishu.cn',
          app_id: feishuApp?.app_id || '',
          app_secret: '',
          receive_id_type: feishuApp?.receive_id_type || 'open_id',
          receive_id: feishuApp?.receive_id || '',
        },
        BARK: { server_url: bark?.server_url || 'https://api.day.app', device_key: '', clear_device_key: false },
        TELEGRAM: { bot_token: '', chat_id: telegram?.chat_id || '', proxy_url: '', clear_proxy: false },
      }
    } else {
      failedParts.push(`外部渠道配置（${errorMessage(channelConfigRes.reason)}）`)
    }
    if (bitgetRes.status === 'fulfilled') {
      bitgetSettings.value = bitgetRes.value
      bitgetForm.value = { api_key: '', api_secret: '', passphrase: '' }
    } else {
      failedParts.push(`Bitget 凭据（${errorMessage(bitgetRes.reason)}）`)
    }
    if (binanceRes.status === 'fulfilled') {
      binanceSettings.value = binanceRes.value
      binanceForm.value = { api_key: '', api_secret: '' }
    } else {
      failedParts.push(`币安凭据（${errorMessage(binanceRes.reason)}）`)
    }
    if (srcRes.status === 'fulfilled' && srcRes.value) sources.value = srcRes.value.sources
    if (capRes.status === 'fulfilled') capabilities.value = capRes.value
    if (failedParts.length) error.value = `部分配置加载失败：${failedParts.join('；')}`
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

const channelSetting = (name: NotificationChannelName) =>
  channelSettings.value.find(item => item.channel === name)

const channelConfigured = (name: NotificationChannelName) =>
  channelSetting(name)?.configured ?? false

const channelSecretConfigured = (name: NotificationChannelName) => {
  const item = channelSettings.value.find(entry => entry.channel === name)
  if (!item) return false
  if (name === 'FEISHU') return item.secret_configured
  if (name === 'FEISHU_APP') return Boolean(item.app_secret_configured)
  if (name === 'BARK') return item.device_key_configured
  return item.bot_token_configured
}

async function saveChannel(name: NotificationChannelName) {
  if (savingChannel.value) return
  savingChannel.value = name
  notice.value = ''
  error.value = ''
  try {
    await saveChannelSettings(name, channelForms.value[name])
    notice.value = `${channelLabels[name] || name} 渠道配置已保存，后台 Worker 会自动加载。`
    await refresh()
  } catch (cause) {
    error.value = `保存${channelLabels[name] || name}配置失败：${errorMessage(cause)}`
  } finally {
    savingChannel.value = ''
  }
}

async function disableChannel(name: NotificationChannelName) {
  if (savingChannel.value) return
  savingChannel.value = name
  notice.value = ''
  error.value = ''
  try {
    await disableChannelSettings(name)
    notice.value = `${channelLabels[name] || name} 渠道已停用。`
    await refresh()
  } catch (cause) {
    error.value = `停用${channelLabels[name] || name}渠道失败：${errorMessage(cause)}`
  } finally {
    savingChannel.value = ''
  }
}

async function saveBitget() {
  if (savingBitget.value) return
  savingBitget.value = true
  notice.value = ''
  error.value = ''
  try {
    await saveBitgetAccountSettings(bitgetForm.value)
    notice.value = 'Bitget 只读凭据已保存并加密存储，后台 Worker 会自动加载。'
    await refresh()
  } catch (cause) {
    error.value = `保存 Bitget 凭据失败：${errorMessage(cause)}`
  } finally {
    savingBitget.value = false
  }
}

async function disableBitget() {
  if (savingBitget.value) return
  savingBitget.value = true
  notice.value = ''
  error.value = ''
  try {
    await disableBitgetAccountSettings()
    notice.value = 'Bitget 只读凭据已删除，合约持仓采集将保持待机。'
    await refresh()
  } catch (cause) {
    error.value = `删除 Bitget 凭据失败：${errorMessage(cause)}`
  } finally {
    savingBitget.value = false
  }
}

async function saveBinance() {
  if (savingBinance.value) return
  savingBinance.value = true
  notice.value = ''
  error.value = ''
  try {
    await saveBinanceAccountSettings(binanceForm.value)
    notice.value = '币安只读凭据已保存并加密存储，后台 Worker 会自动加载。'
    await refresh()
  } catch (cause) {
    error.value = `保存币安凭据失败：${errorMessage(cause)}`
  } finally {
    savingBinance.value = false
  }
}

async function disableBinance() {
  if (savingBinance.value) return
  savingBinance.value = true
  notice.value = ''
  error.value = ''
  try {
    await disableBinanceAccountSettings()
    notice.value = '币安只读凭据已删除，币安持仓采集将保持待机。'
    await refresh()
  } catch (cause) {
    error.value = `删除币安凭据失败：${errorMessage(cause)}`
  } finally {
    savingBinance.value = false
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
        <h1>系统设置</h1>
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
              <p class="set-sub">SMTP 邮件在本页配置；飞书 / Bark / Telegram 在下方「外部通知渠道配置」管理，前端不回显密钥</p>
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
              <small>{{ item.channel === 'IN_APP' ? '默认内置站内收件箱' : item.channel === 'EMAIL' ? '通过本页 SMTP 配置发送邮件' : '在下方「外部通知渠道配置」中设置 Webhook / Token' }}</small>
            </div>
            <span class="tr-pill" :class="item.configured ? 'down' : 'neutral'">
              {{ item.configured ? '已配置' : '未配置' }}
            </span>
          </div>
        </div>
        <p v-else class="set-muted">正在读取通知渠道状态…</p>

        <div class="set-tip">
          <template v-if="configuredExternalCount === 0">
            尚未配置外部通知渠道时，可在下方「外部通知渠道配置」中填写飞书 Webhook、Bark 设备密钥或 Telegram Bot 凭据；邮件 SMTP 参数可直接在本页配置。
          </template>
          <template v-else>
            已启用 {{ configuredExternalCount }} 个外部通知渠道，点击上方「发送测试通知」即可验证真实送达。
          </template>
        </div>
      </section>

      <!-- 外部通知渠道配置（飞书 / Bark / Telegram） -->
      <section class="panel business-panel set-card" data-testid="settings-channel-configs">
        <header class="set-card-head">
          <div class="set-title-row">
            <NIcon :component="BellRing" size="18" class="set-icon" />
            <div>
              <h2>外部通知渠道配置</h2>
              <p class="set-sub">飞书 / Bark / Telegram 均在此配置与启停；凭据加密存储且不回显，Worker 自动加载</p>
            </div>
          </div>
        </header>

        <div class="channel-config-grid">
          <form class="email-config" autocomplete="off" @submit.prevent="saveChannel('FEISHU')">
            <div class="email-heading">
              <div>
                <strong>飞书自定义机器人（群 Webhook）</strong>
                <small>群内添加自定义机器人生成的 HTTPS Webhook；启用签名校验时填写密钥</small>
              </div>
              <span class="tr-pill" :class="channelConfigured('FEISHU') ? 'down' : 'neutral'">
                {{ channelConfigured('FEISHU') ? '已启用' : '未配置' }}
              </span>
            </div>
            <div class="email-grid">
              <label class="email-wide">Webhook 地址
                <input v-model.trim="channelForms.FEISHU.webhook_url" :required="!channelConfigured('FEISHU')" maxlength="2000" placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/...">
                <small v-if="channelConfigured('FEISHU')">已保存，留空则保持不变</small>
              </label>
              <label class="email-wide">签名密钥
                <input v-model="channelForms.FEISHU.secret" type="password" autocomplete="new-password" maxlength="512" :placeholder="channelSecretConfigured('FEISHU') ? '留空则保留已保存密钥' : '未启用签名校验可留空'">
              </label>
            </div>
            <label class="email-clear"><input v-model="channelForms.FEISHU.clear_secret" type="checkbox">清除已保存的签名密钥</label>
            <div class="email-actions">
              <NButton type="primary" size="small" :loading="savingChannel === 'FEISHU'" attr-type="submit">保存群机器人配置</NButton>
              <NButton v-if="channelConfigured('FEISHU')" size="small" :loading="savingChannel === 'FEISHU'" @click="disableChannel('FEISHU')">停用群机器人</NButton>
            </div>
          </form>

          <form class="email-config" autocomplete="off" data-testid="settings-feishu-app-form" @submit.prevent="saveChannel('FEISHU_APP')">
            <div class="email-heading">
              <div>
                <strong>飞书应用机器人（自建应用）</strong>
                <small>OpenAPI IM v1 推送，支持私聊个人（open_id）或指定群聊（chat_id）及交互卡片</small>
              </div>
              <span class="tr-pill" :class="channelConfigured('FEISHU_APP') ? 'down' : 'neutral'">
                {{ channelConfigured('FEISHU_APP') ? '已启用' : '未配置' }}
              </span>
            </div>
            <div class="email-grid">
              <label>平台域名
                <select v-model="channelForms.FEISHU_APP.feishu_domain">
                  <option value="https://open.feishu.cn">飞书国内（open.feishu.cn）</option>
                  <option value="https://open.larksuite.com">Lark 国际（open.larksuite.com）</option>
                </select>
              </label>
              <label>App ID
                <input v-model.trim="channelForms.FEISHU_APP.app_id" required maxlength="128" placeholder="cli_a1b2c3...">
              </label>
              <label class="email-wide">App Secret
                <input v-model="channelForms.FEISHU_APP.app_secret" type="password" autocomplete="new-password" maxlength="256" :required="!channelConfigured('FEISHU_APP')" :placeholder="channelSecretConfigured('FEISHU_APP') ? '留空则保留已保存 Secret' : '填写自建应用 App Secret'">
              </label>
              <label>接收者 ID 类型
                <select v-model="channelForms.FEISHU_APP.receive_id_type">
                  <option value="open_id">open_id（私聊个人）</option>
                  <option value="chat_id">chat_id（指定群聊）</option>
                  <option value="user_id">user_id</option>
                  <option value="email">email</option>
                  <option value="union_id">union_id</option>
                </select>
              </label>
              <label>接收者 ID
                <input v-model.trim="channelForms.FEISHU_APP.receive_id" required maxlength="128" placeholder="ou_... 或 oc_...">
              </label>
            </div>
            <small>需在飞书开放平台开启应用「机器人」能力，并开通 <code>im:message:send_as_bot</code> 权限后发布版本。</small>
            <div class="email-actions">
              <NButton type="primary" size="small" :loading="savingChannel === 'FEISHU_APP'" attr-type="submit" data-testid="settings-save-feishu-app">保存应用机器人配置</NButton>
              <NButton v-if="channelConfigured('FEISHU_APP')" size="small" :loading="savingChannel === 'FEISHU_APP'" @click="disableChannel('FEISHU_APP')">停用应用机器人</NButton>
            </div>
          </form>

          <form class="email-config" autocomplete="off" @submit.prevent="saveChannel('BARK')">
            <div class="email-heading">
              <div>
                <strong>Bark 推送</strong>
                <small>设备密钥放在请求体中；自建服务端可修改地址</small>
              </div>
              <span class="tr-pill" :class="channelConfigured('BARK') ? 'down' : 'neutral'">
                {{ channelConfigured('BARK') ? '已启用' : '未配置' }}
              </span>
            </div>
            <div class="email-grid">
              <label class="email-wide">服务地址
                <input v-model.trim="channelForms.BARK.server_url" type="url" required maxlength="2000" placeholder="https://api.day.app">
              </label>
              <label class="email-wide">设备密钥
                <input v-model="channelForms.BARK.device_key" type="password" autocomplete="new-password" maxlength="512" :required="!channelConfigured('BARK')" :placeholder="channelSecretConfigured('BARK') ? '留空则保留已保存密钥' : '填写 Bark 设备密钥'">
              </label>
            </div>
            <label class="email-clear"><input v-model="channelForms.BARK.clear_device_key" type="checkbox">清除已保存的设备密钥</label>
            <div class="email-actions">
              <NButton type="primary" size="small" :loading="savingChannel === 'BARK'" attr-type="submit">保存 Bark 配置</NButton>
              <NButton v-if="channelConfigured('BARK')" size="small" :loading="savingChannel === 'BARK'" @click="disableChannel('BARK')">停用 Bark 渠道</NButton>
            </div>
          </form>

          <form class="email-config" autocomplete="off" @submit.prevent="saveChannel('TELEGRAM')">
            <div class="email-heading">
              <div>
                <strong>Telegram Bot</strong>
                <small>Bot Token 与 Chat ID 必须同时配置；可选独立代理</small>
              </div>
              <span class="tr-pill" :class="channelConfigured('TELEGRAM') ? 'down' : 'neutral'">
                {{ channelConfigured('TELEGRAM') ? '已启用' : '未配置' }}
              </span>
            </div>
            <div class="email-grid">
              <label class="email-wide">Bot Token
                <input v-model="channelForms.TELEGRAM.bot_token" type="password" autocomplete="new-password" maxlength="256" :required="!channelConfigured('TELEGRAM')" :placeholder="channelSecretConfigured('TELEGRAM') ? '留空则保留已保存 Token' : '123456789:AA...'">
              </label>
              <label>Chat ID
                <input v-model.trim="channelForms.TELEGRAM.chat_id" required maxlength="128" placeholder="-1001234567890 或 @channel">
              </label>
              <label>HTTP(S) 代理
                <input v-model.trim="channelForms.TELEGRAM.proxy_url" maxlength="2000" :placeholder="channelSetting('TELEGRAM')?.proxy_configured ? '已保存，留空则保留' : '可留空直连'">
              </label>
            </div>
            <label class="email-clear"><input v-model="channelForms.TELEGRAM.clear_proxy" type="checkbox">清除已保存的代理地址</label>
            <div class="email-actions">
              <NButton type="primary" size="small" :loading="savingChannel === 'TELEGRAM'" attr-type="submit">保存 Telegram 配置</NButton>
              <NButton v-if="channelConfigured('TELEGRAM')" size="small" :loading="savingChannel === 'TELEGRAM'" @click="disableChannel('TELEGRAM')">停用 Telegram 渠道</NButton>
            </div>
          </form>
        </div>
      </section>

      <!-- Bitget 合约账户只读凭据 -->
      <TrendDigestPanel id="trend-digests" />

      <section class="panel business-panel set-card" data-testid="settings-bitget-account">
        <header class="set-card-head">
          <div class="set-title-row">
            <NIcon :component="Wallet" size="18" class="set-icon" />
            <div>
              <h2>Bitget 合约账户（只读）</h2>
              <p class="set-sub">仅用于读取 USDT 永续持仓与账户摘要；凭据加密存储且不回显，不含交易能力</p>
            </div>
          </div>
          <span class="tr-pill" :class="bitgetSettings?.configured ? 'down' : 'neutral'">
            {{ bitgetSettings?.configured ? '已启用' : '未配置' }}
          </span>
        </header>
        <form class="email-config" autocomplete="off" @submit.prevent="saveBitget">
          <div class="email-grid">
            <label class="email-wide">API Key
              <input v-model="bitgetForm.api_key" type="password" autocomplete="new-password" maxlength="128" :required="!bitgetSettings?.configured" :placeholder="bitgetSettings?.api_key_configured ? '留空则保留已保存 Key' : '填写 Bitget API Key'">
            </label>
            <label class="email-wide">API Secret
              <input v-model="bitgetForm.api_secret" type="password" autocomplete="new-password" maxlength="256" :required="!bitgetSettings?.configured" :placeholder="bitgetSettings?.api_secret_configured ? '留空则保留已保存 Secret' : '填写 Bitget API Secret'">
            </label>
            <label class="email-wide">Passphrase
              <input v-model="bitgetForm.passphrase" type="password" autocomplete="new-password" maxlength="128" :required="!bitgetSettings?.configured" :placeholder="bitgetSettings?.passphrase_configured ? '留空则保留已保存 Passphrase' : '填写创建 API Key 时设置的 Passphrase'">
            </label>
          </div>
          <p class="set-tip">权限建议：仅勾选「只读」权限，不要开启交易、划转或提币权限，并建议绑定 IP 白名单。凭据由服务端 AES-GCM 加密保存，前端不回显。</p>
          <div class="email-actions">
            <NButton type="primary" size="small" :loading="savingBitget" attr-type="submit" data-testid="settings-save-bitget">保存 Bitget 凭据</NButton>
            <NButton v-if="bitgetSettings?.configured" size="small" :loading="savingBitget" @click="disableBitget">停用并删除凭据</NButton>
          </div>
        </form>
      </section>

      <!-- 币安合约账户（含现货余额）只读凭据 -->
      <section class="panel business-panel set-card" data-testid="settings-binance-account">
        <header class="set-card-head">
          <div class="set-title-row">
            <NIcon :component="Wallet" size="18" class="set-icon" />
            <div>
              <h2>币安合约账户（只读）</h2>
              <p class="set-sub">仅用于读取 USDⓈ-M 永续持仓、合约账户摘要与现货余额；凭据加密存储且不回显，不含交易能力</p>
            </div>
          </div>
          <span class="tr-pill" :class="binanceSettings?.configured ? 'down' : 'neutral'">
            {{ binanceSettings?.configured ? '已启用' : '未配置' }}
          </span>
        </header>
        <form class="email-config" autocomplete="off" @submit.prevent="saveBinance">
          <div class="email-grid">
            <label class="email-wide">API Key
              <input v-model="binanceForm.api_key" type="password" autocomplete="new-password" maxlength="128" :required="!binanceSettings?.configured" :placeholder="binanceSettings?.api_key_configured ? '留空则保留已保存 Key' : '填写币安 API Key'">
            </label>
            <label class="email-wide">API Secret
              <input v-model="binanceForm.api_secret" type="password" autocomplete="new-password" maxlength="256" :required="!binanceSettings?.configured" :placeholder="binanceSettings?.api_secret_configured ? '留空则保留已保存 Secret' : '填写币安 API Secret'">
            </label>
          </div>
          <p class="set-tip">权限建议：仅开启「读取」权限，不要开启合约交易、现货交易、划转或提币权限，并建议绑定 IP 白名单。币安 HMAC Key 无需 Passphrase；凭据由服务端 AES-GCM 加密保存，与 Bitget 凭据相互独立。</p>
          <div class="email-actions">
            <NButton type="primary" size="small" :loading="savingBinance" attr-type="submit" data-testid="settings-save-binance">保存币安凭据</NButton>
            <NButton v-if="binanceSettings?.configured" size="small" :loading="savingBinance" @click="disableBinance">停用并删除凭据</NButton>
          </div>
        </form>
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
.email-config { display: grid; gap: 12px; padding: 14px; border-radius: 10px; background: var(--tr-surface-soft); border: 1px solid var(--tr-border); align-content: start; }
.channel-config-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 14px; }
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
  .task-grid, .email-grid, .channel-config-grid { grid-template-columns: 1fr; }
  .email-wide { grid-column: auto; }
  .kv-row { flex-direction: column; align-items: flex-start; }
}
</style>
