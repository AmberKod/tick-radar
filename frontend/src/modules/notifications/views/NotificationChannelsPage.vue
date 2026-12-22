<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { NAlert, NButton, NIcon } from 'naive-ui'
import { Plus, RefreshCw, Send, Trash2, X } from 'lucide-vue-next'
import { errorMessage } from '../../../shared/api/client'
import { beijingTime } from '../../portfolio/composables/format'
import TrendDigestPanel from '../../settings/components/TrendDigestPanel.vue'
import NotificationProgressPanel from '../components/NotificationProgressPanel.vue'
import {
  channelTypeLabels,
  createNotificationChannel,
  deleteNotificationChannel,
  listNotificationChannels,
  testNotificationChannel,
  updateNotificationChannel,
  type ChannelInstanceType,
  type NotificationChannelInput,
  type NotificationChannelItem,
} from '../api/channels'

const TYPE_OPTIONS: { value: ChannelInstanceType; label: string; hint: string }[] = [
  { value: 'FEISHU', label: '飞书群自定义机器人', hint: '群 Webhook，支持交互卡片与可选签名校验' },
  { value: 'FEISHU_APP', label: '飞书应用机器人（自建应用）', hint: 'OpenAPI IM v1，支持私聊个人（open_id）或指定群聊（chat_id）' },
  { value: 'FEISHU_BOT', label: '飞书交互机器人（长连接）', hint: '独立应用长连接接收消息与卡片回调，接本地大模型问答，仅用于交互不参与通知推送' },
  { value: 'EMAIL', label: '邮件通知（SMTP）', hint: '支持 163 / QQ / Gmail / 企业邮箱，可建多个不同收件组' },
  { value: 'TELEGRAM', label: 'Telegram Bot', hint: '支持私聊、群组与频道，可选独立 HTTP(S) 代理' },
  { value: 'BARK', label: 'Bark 推送', hint: 'iOS 强提醒推送，支持自建服务地址' },
]

function emptyForm(type: ChannelInstanceType = 'FEISHU'): NotificationChannelInput {
  return {
    name: '',
    channel_type: type,
    enabled: true,
    is_default: true,
    webhook_url: '',
    secret: '',
    clear_secret: false,
    feishu_domain: 'https://open.feishu.cn',
    app_id: '',
    app_secret: '',
    receive_id_type: 'open_id',
    receive_id: '',
    host: '',
    port: 587,
    security: 'starttls',
    username: '',
    password: '',
    clear_password: false,
    from_address: '',
    to_addresses: '',
    server_url: 'https://api.day.app',
    device_key: '',
    clear_device_key: false,
    bot_token: '',
    chat_id: '',
    proxy_url: '',
    clear_proxy: false,
  }
}

const initialHash = typeof window !== 'undefined' ? window.location.hash : ''
const activeTab = ref<'channels' | 'digests' | 'progress'>(
  initialHash === '#trend-digests' ? 'digests' : initialHash === '#progress' ? 'progress' : 'channels',
)
const lastTestOutboxId = ref('')
const items = ref<NotificationChannelItem[]>([])
const filterType = ref<'ALL' | ChannelInstanceType>('ALL')
const searchQuery = ref('')
const loading = ref(false)
const saving = ref(false)
const busyId = ref('')
const modalOpen = ref(false)
const editingItem = ref<NotificationChannelItem | null>(null)
const form = ref<NotificationChannelInput>(emptyForm('FEISHU'))
const error = ref('')
const notice = ref('')

let controller: AbortController | undefined
let revision = 0

const enabledCount = computed(() => items.value.filter(item => item.enabled).length)
const editingId = computed(() => editingItem.value?.id ?? '')

const filteredItems = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  return items.value.filter(item => {
    if (filterType.value !== 'ALL' && item.channel_type !== filterType.value) return false
    if (!q) return true
    return (
      item.name.toLowerCase().includes(q) ||
      item.summary.toLowerCase().includes(q) ||
      channelTypeLabels[item.channel_type].toLowerCase().includes(q)
    )
  })
})

async function load() {
  const current = ++revision
  controller?.abort()
  const request = new AbortController()
  controller = request
  loading.value = true
  error.value = ''
  try {
    const res = await listNotificationChannels({ signal: request.signal })
    if (request.signal.aborted || current !== revision) return
    items.value = res.items
  } catch (cause) {
    if (request.signal.aborted || current !== revision) return
    error.value = errorMessage(cause)
  } finally {
    if (current === revision) loading.value = false
  }
}

function openCreate(type: ChannelInstanceType = 'FEISHU') {
  editingItem.value = null
  form.value = emptyForm(type)
  error.value = ''
  notice.value = ''
  modalOpen.value = true
}

function openEdit(item: NotificationChannelItem) {
  editingItem.value = item
  form.value = {
    ...emptyForm(item.channel_type),
    name: item.name,
    channel_type: item.channel_type,
    enabled: item.enabled,
    is_default: item.is_default,
    feishu_domain: item.feishu_domain || 'https://open.feishu.cn',
    app_id: item.app_id || '',
    receive_id_type: item.receive_id_type || 'open_id',
    receive_id: item.receive_id || '',
    host: item.host || '',
    port: item.port || 587,
    security: item.security || 'starttls',
    username: item.username || '',
    from_address: item.from_address || '',
    to_addresses: item.to_addresses || '',
    server_url: item.server_url || 'https://api.day.app',
    chat_id: item.chat_id || '',
  }
  error.value = ''
  notice.value = ''
  modalOpen.value = true
}

function closeModal() {
  if (saving.value) return
  modalOpen.value = false
  editingItem.value = null
}

async function submit() {
  if (saving.value) return
  saving.value = true
  error.value = ''
  notice.value = ''
  try {
    const payload: NotificationChannelInput = { ...form.value, name: form.value.name.trim() }
    // 交互机器人不参与通知推送，始终不作为默认推送渠道。
    if (payload.channel_type === 'FEISHU_BOT') payload.is_default = false
    if (editingId.value) {
      await updateNotificationChannel(editingId.value, payload)
      notice.value =
        payload.channel_type === 'FEISHU_BOT'
          ? `已更新交互机器人「${payload.name}」，后台机器人进程会自动重连。`
          : `已更新通知渠道「${payload.name}」，后台 Worker 会自动加载。`
    } else {
      await createNotificationChannel(payload)
      notice.value =
        payload.channel_type === 'FEISHU_BOT'
          ? `已新增交互机器人「${payload.name}」，后台机器人进程会在 15 秒内自动连接飞书长连接。`
          : `已新增通知渠道「${payload.name}」，现在可在预警规则、尾盘提醒或定时趋势播报中勾选它。`
    }
    modalOpen.value = false
    editingItem.value = null
    await load()
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    saving.value = false
  }
}

async function toggleEnabled(item: NotificationChannelItem) {
  if (busyId.value) return
  busyId.value = item.id
  error.value = ''
  notice.value = ''
  try {
    await updateNotificationChannel(item.id, {
      ...emptyForm(item.channel_type),
      name: item.name,
      channel_type: item.channel_type,
      enabled: !item.enabled,
      is_default: item.is_default,
      feishu_domain: item.feishu_domain || 'https://open.feishu.cn',
      app_id: item.app_id || '',
      receive_id_type: item.receive_id_type || 'open_id',
      receive_id: item.receive_id || '',
      host: item.host || '',
      port: item.port || 587,
      security: item.security || 'starttls',
      username: item.username || '',
      from_address: item.from_address || '',
      to_addresses: item.to_addresses || '',
      server_url: item.server_url || 'https://api.day.app',
      chat_id: item.chat_id || '',
    })
    await load()
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    busyId.value = ''
  }
}

async function runTest(item: NotificationChannelItem) {
  if (busyId.value) return
  busyId.value = item.id
  error.value = ''
  notice.value = ''
  try {
    const res = await testNotificationChannel(item.id)
    lastTestOutboxId.value = res.outbox_id
    notice.value = `已向「${res.channel_name}」发送单渠道测试（队列 ID：${res.outbox_id.slice(0, 8)}），请在「发送进度」页签查看实时送达状态。`
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    busyId.value = ''
  }
}

async function removeItem(item: NotificationChannelItem) {
  if (busyId.value) return
  busyId.value = item.id
  error.value = ''
  notice.value = ''
  try {
    await deleteNotificationChannel(item.id)
    notice.value = `已删除通知渠道「${item.name}」。`
    await load()
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    busyId.value = ''
  }
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && modalOpen.value) closeModal()
}

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  void load()
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  ++revision
  controller?.abort()
})
</script>

<template>
  <div class="business-page channels-page" data-testid="notification-channels-page">
    <section class="page-heading">
      <div>
        <h1>通知渠道</h1>
        <p class="nc-subtitle">统一维护所有外部推送渠道实例（支持同类型多实例），并在预警规则、尾盘提醒与定时趋势播报中按需多选绑定。</p>
      </div>
      <div class="nc-head-actions">
        <div class="nc-tabs" role="tablist" aria-label="通知渠道模块切换">
          <button
            type="button"
            role="tab"
            class="nc-tab"
            :class="{ active: activeTab === 'channels' }"
            :aria-selected="activeTab === 'channels'"
            data-testid="tab-channels-list"
            @click="activeTab = 'channels'"
          >
            渠道列表（{{ items.length }}）
          </button>
          <button
            type="button"
            role="tab"
            class="nc-tab"
            :class="{ active: activeTab === 'progress' }"
            :aria-selected="activeTab === 'progress'"
            data-testid="tab-send-progress"
            @click="activeTab = 'progress'"
          >
            发送进度
          </button>
          <button
            type="button"
            role="tab"
            class="nc-tab"
            :class="{ active: activeTab === 'digests' }"
            :aria-selected="activeTab === 'digests'"
            data-testid="tab-trend-digests"
            @click="activeTab = 'digests'"
          >
            定时趋势播报
          </button>
        </div>
        <NButton v-if="activeTab === 'channels'" size="small" :loading="loading" @click="load">
          <template #icon><NIcon :component="RefreshCw" /></template>
          刷新
        </NButton>
        <NButton v-if="activeTab === 'channels'" size="small" type="primary" data-testid="channel-open-create-btn" @click="openCreate()">
          <template #icon><NIcon :component="Plus" /></template>
          新建通知渠道
        </NButton>
      </div>
    </section>

    <NAlert v-if="error && !modalOpen" type="error" title="操作失败" class="nc-alert">{{ error }}</NAlert>
    <NAlert v-if="notice" type="success" title="操作完成" class="nc-alert">{{ notice }}</NAlert>

    <!-- 页签 1：全宽通知渠道列表 -->
    <section v-if="activeTab === 'channels'" class="panel business-panel nc-table-card" data-testid="channels-list-panel">
      <div class="nc-toolbar">
        <div class="nc-filter-pills" role="group" aria-label="按类型筛选渠道">
          <button
            type="button"
            class="nc-pill-btn"
            :class="{ active: filterType === 'ALL' }"
            @click="filterType = 'ALL'"
          >
            全部（{{ items.length }}）
          </button>
          <button
            v-for="opt in TYPE_OPTIONS"
            :key="opt.value"
            type="button"
            class="nc-pill-btn"
            :class="{ active: filterType === opt.value }"
            @click="filterType = opt.value"
          >
            {{ channelTypeLabels[opt.value] }}
          </button>
        </div>
        <div class="nc-toolbar-right">
          <input
            v-model.trim="searchQuery"
            type="search"
            class="nc-search"
            placeholder="搜索渠道名称或目标摘要…"
            aria-label="搜索通知渠道"
          >
          <span class="nc-count">已启用 {{ enabledCount }} / {{ items.length }} · 站内通知内置必配</span>
        </div>
      </div>

      <div v-if="filteredItems.length" class="table-scroll">
        <table class="data-table nc-table" data-testid="channels-table">
          <thead>
            <tr>
              <th>渠道名称</th>
              <th>渠道类型</th>
              <th>配置摘要</th>
              <th>状态</th>
              <th>默认路由</th>
              <th>更新时间</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in filteredItems" :key="item.id" data-testid="channel-instance-row">
              <td><strong>{{ item.name }}</strong></td>
              <td><span class="nc-type-badge">{{ channelTypeLabels[item.channel_type] }}</span></td>
              <td class="nc-summary-cell">{{ item.summary || '—' }}</td>
              <td>
                <span class="tr-pill" :class="item.enabled ? 'down' : 'neutral'">
                  {{ item.enabled ? '已启用' : '已停用' }}
                </span>
              </td>
              <td>
                <span v-if="item.channel_type === 'FEISHU_BOT'" class="nc-muted">交互专用</span>
                <span v-else-if="item.is_default" class="nc-default-badge">默认渠道</span>
                <span v-else class="nc-muted">按规则绑定</span>
              </td>
              <td class="nc-time-cell">{{ beijingTime(item.updated_at) }}</td>
              <td>
                <div class="nc-row-actions">
                  <NButton
                    v-if="item.channel_type !== 'FEISHU_BOT'"
                    size="tiny"
                    type="primary"
                    :disabled="!item.enabled"
                    :loading="busyId === item.id"
                    data-testid="channel-test-btn"
                    @click="runTest(item)"
                  >
                    <template #icon><NIcon :component="Send" /></template>
                    测试发送
                  </NButton>
                  <NButton size="tiny" :loading="busyId === item.id" @click="toggleEnabled(item)">
                    {{ item.enabled ? '停用' : '启用' }}
                  </NButton>
                  <NButton size="tiny" data-testid="channel-edit-btn" @click="openEdit(item)">编辑</NButton>
                  <NButton size="tiny" :loading="busyId === item.id" data-testid="channel-delete-btn" @click="removeItem(item)">
                    <template #icon><NIcon :component="Trash2" /></template>
                  </NButton>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-else-if="!loading" class="nc-empty-box">
        <p>{{ items.length ? '当前筛选条件下没有匹配的通知渠道。' : '尚未添加外部通知渠道，点击右上角「新建通知渠道」即可添加飞书群机器人、飞书应用机器人、邮箱、Telegram 或 Bark。' }}</p>
        <NButton v-if="!items.length" type="primary" size="small" @click="openCreate()">
          <template #icon><NIcon :component="Plus" /></template>
          新建首个通知渠道
        </NButton>
      </div>
    </section>

    <!-- 页签 2：消息发送进度列表 -->
    <NotificationProgressPanel v-else-if="activeTab === 'progress'" :focus-id="lastTestOutboxId" />

    <!-- 页签 3：定时趋势播报 -->
    <TrendDigestPanel v-else id="trend-digests" />

    <!-- 新增 / 编辑渠道弹窗 -->
    <div v-if="modalOpen" class="nc-modal-backdrop" data-testid="channel-editor-modal" @click.self="closeModal">
      <section class="nc-modal-card" role="dialog" aria-modal="true" :aria-label="editingId ? '编辑通知渠道' : '新建通知渠道'">
        <header class="nc-modal-head">
          <div>
            <h2>{{ editingId ? `编辑渠道：${editingItem?.name}` : '新建通知渠道' }}</h2>
            <p>所有密钥均由服务端 AES-GCM 加密存储且不回显；编辑时留空密钥自动保留原值</p>
          </div>
          <button type="button" class="nc-close-btn" aria-label="关闭弹窗" @click="closeModal">
            <NIcon :component="X" size="18" />
          </button>
        </header>

        <NAlert v-if="error" type="error" title="保存失败" class="nc-alert">{{ error }}</NAlert>

        <form class="nc-form" autocomplete="off" @submit.prevent="submit">
          <div class="nc-form-grid">
            <label>渠道名称
              <input v-model.trim="form.name" required maxlength="80" placeholder="如：飞书私聊-本人 / 合约急报群" data-testid="channel-name-input">
            </label>
            <label>渠道类型
              <select v-model="form.channel_type" :disabled="Boolean(editingId)" data-testid="channel-type-select">
                <option v-for="opt in TYPE_OPTIONS" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
              </select>
            </label>
          </div>

          <!-- 飞书群自定义机器人 -->
          <div v-if="form.channel_type === 'FEISHU'" class="nc-form-grid">
            <label class="nc-wide">Webhook 地址
              <input v-model.trim="form.webhook_url" :required="!editingItem?.webhook_url_configured" maxlength="2000" placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..." data-testid="channel-webhook-input">
              <small v-if="editingItem?.webhook_url_configured">已保存，留空则保持不变</small>
            </label>
            <label class="nc-wide">签名密钥（可选）
              <input v-model="form.secret" type="password" autocomplete="new-password" maxlength="512" :placeholder="editingItem?.secret_configured ? '留空则保留已保存密钥' : '未启用签名校验可留空'">
            </label>
            <label v-if="editingItem?.secret_configured" class="nc-check nc-wide">
              <input v-model="form.clear_secret" type="checkbox"><span>清除已保存的签名密钥</span>
            </label>
          </div>

          <!-- 飞书交互机器人（长连接） -->
          <div v-else-if="form.channel_type === 'FEISHU_BOT'" class="nc-form-grid">
            <label>平台域名
              <select v-model="form.feishu_domain">
                <option value="https://open.feishu.cn">飞书国内（open.feishu.cn）</option>
                <option value="https://open.larksuite.com">Lark 国际（open.larksuite.com）</option>
              </select>
            </label>
            <label>App ID
              <input v-model.trim="form.app_id" required maxlength="128" placeholder="cli_a1b2c3..." data-testid="channel-bot-appid-input">
            </label>
            <label class="nc-wide">App Secret
              <input v-model="form.app_secret" type="password" autocomplete="new-password" maxlength="256" :required="!editingItem?.app_secret_configured" :placeholder="editingItem?.app_secret_configured ? '留空则保留已保存 Secret' : '填写交互机器人应用的 App Secret'" data-testid="channel-bot-appsecret-input">
            </label>
            <small class="nc-wide">
              请使用另一个飞书自建应用：开启机器人能力，在「事件与回调」选择<strong>使用长连接接收事件</strong>并订阅
              <code>im.message.receive_v1</code> 与 <code>card.action.trigger</code>，开通单聊/群 @ 消息读取与发送、更新卡片权限后发布版本。
              该渠道只用于对话交互，不会出现在通知推送目标中。
            </small>
          </div>

          <!-- 飞书应用机器人 -->
          <div v-else-if="form.channel_type === 'FEISHU_APP'" class="nc-form-grid">
            <label>平台域名
              <select v-model="form.feishu_domain">
                <option value="https://open.feishu.cn">飞书国内（open.feishu.cn）</option>
                <option value="https://open.larksuite.com">Lark 国际（open.larksuite.com）</option>
              </select>
            </label>
            <label>App ID
              <input v-model.trim="form.app_id" required maxlength="128" placeholder="cli_a1b2c3..." data-testid="channel-appid-input">
            </label>
            <label class="nc-wide">App Secret
              <input v-model="form.app_secret" type="password" autocomplete="new-password" maxlength="256" :required="!editingItem?.app_secret_configured" :placeholder="editingItem?.app_secret_configured ? '留空则保留已保存 Secret' : '填写自建应用 App Secret'" data-testid="channel-appsecret-input">
            </label>
            <label>接收者 ID 类型
              <select v-model="form.receive_id_type">
                <option value="open_id">open_id（私聊个人）</option>
                <option value="chat_id">chat_id（指定群聊）</option>
                <option value="user_id">user_id</option>
                <option value="email">email</option>
                <option value="union_id">union_id</option>
              </select>
            </label>
            <label>接收者 ID
              <input v-model.trim="form.receive_id" required maxlength="128" placeholder="ou_... 或 oc_..." data-testid="channel-receiveid-input">
            </label>
            <small class="nc-wide">需在飞书开放平台开启机器人能力并开通 <code>im:message:send_as_bot</code> 权限后发布应用版本。</small>
          </div>

          <!-- SMTP 邮件 -->
          <div v-else-if="form.channel_type === 'EMAIL'" class="nc-form-grid">
            <label>SMTP 主机
              <input v-model.trim="form.host" required maxlength="255" placeholder="smtp.163.com">
            </label>
            <label>端口
              <input v-model.number="form.port" type="number" min="1" max="65535" required>
            </label>
            <label>安全连接
              <select v-model="form.security">
                <option value="starttls">STARTTLS（587）</option>
                <option value="ssl">SSL（465）</option>
              </select>
            </label>
            <label>SMTP 用户名
              <input v-model.trim="form.username" maxlength="255" placeholder="user@163.com">
            </label>
            <label class="nc-wide">SMTP 授权码 / 密码
              <input v-model="form.password" type="password" autocomplete="new-password" maxlength="256" :placeholder="editingItem?.password_configured ? '留空则保留已保存密码' : '填写授权码或密码'">
            </label>
            <label>发件人邮箱
              <input v-model.trim="form.from_address" type="email" required maxlength="255" placeholder="user@163.com">
            </label>
            <label>收件人（英文逗号分隔，最多 10 个）
              <input v-model.trim="form.to_addresses" required maxlength="1000" placeholder="a@example.com, b@example.com">
            </label>
            <label v-if="editingItem?.password_configured" class="nc-check nc-wide">
              <input v-model="form.clear_password" type="checkbox"><span>清除已保存密码</span>
            </label>
          </div>

          <!-- Telegram -->
          <div v-else-if="form.channel_type === 'TELEGRAM'" class="nc-form-grid">
            <label class="nc-wide">Bot Token
              <input v-model="form.bot_token" type="password" autocomplete="new-password" maxlength="256" :required="!editingItem?.bot_token_configured" :placeholder="editingItem?.bot_token_configured ? '留空则保留已保存 Token' : '123456789:AA...'">
            </label>
            <label>Chat ID
              <input v-model.trim="form.chat_id" required maxlength="128" placeholder="-1001234567890 或 @channel">
            </label>
            <label>HTTP(S) 代理（可选）
              <input v-model.trim="form.proxy_url" maxlength="2000" :placeholder="editingItem?.proxy_configured ? '已保存，留空则保留' : '如 http://host.docker.internal:7897'">
            </label>
            <label v-if="editingItem?.proxy_configured" class="nc-check nc-wide">
              <input v-model="form.clear_proxy" type="checkbox"><span>清除已保存代理</span>
            </label>
          </div>

          <!-- Bark -->
          <div v-else class="nc-form-grid">
            <label class="nc-wide">服务地址
              <input v-model.trim="form.server_url" type="url" required maxlength="2000" placeholder="https://api.day.app">
            </label>
            <label class="nc-wide">设备密钥
              <input v-model="form.device_key" type="password" autocomplete="new-password" maxlength="512" :required="!editingItem?.device_key_configured" :placeholder="editingItem?.device_key_configured ? '留空则保留已保存密钥' : '填写 Bark 设备密钥'">
            </label>
          </div>

          <div class="nc-flags">
            <label class="nc-check"><input v-model="form.enabled" type="checkbox"><span>启用该渠道</span></label>
            <label v-if="form.channel_type !== 'FEISHU_BOT'" class="nc-check"><input v-model="form.is_default" type="checkbox"><span>设为默认渠道（规则未指定渠道时自动发送）</span></label>
          </div>

          <div class="nc-submit-row">
            <NButton size="small" :disabled="saving" @click="closeModal">取消</NButton>
            <NButton type="primary" size="small" :loading="saving" attr-type="submit" data-testid="channel-save-btn">
              {{ editingId ? '保存修改' : '确认添加' }}
            </NButton>
          </div>
        </form>
      </section>
    </div>
  </div>
</template>

<style scoped>
.nc-subtitle { margin: 4px 0 0; font-size: 13px; color: #64748b; }
.nc-head-actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.nc-tabs { display: inline-flex; padding: 3px; border-radius: 8px; background: #f1f5f9; border: 1px solid #dce5f2; }
.nc-tab { border: 0; background: transparent; padding: 4px 12px; border-radius: 6px; font-size: 12.5px; font-weight: 600; color: #475569; cursor: pointer; }
.nc-tab.active { background: #fff; color: #0f172a; box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08); }
.nc-alert { margin-bottom: 12px; }
.nc-table-card { padding: 16px; display: grid; gap: 12px; }
.nc-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.nc-filter-pills { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.nc-pill-btn { border: 1px solid #dbe4f0; background: #f8fafc; color: #475569; border-radius: 999px; padding: 4px 11px; font-size: 12px; cursor: pointer; }
.nc-pill-btn.active { background: #eff6ff; border-color: #2563eb; color: #1d4ed8; font-weight: 600; }
.nc-toolbar-right { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.nc-search { padding: 5px 10px; border: 1px solid #cbd5e1; border-radius: 7px; font-size: 12.5px; width: 210px; background: #fff; color: #0f172a; }
.nc-count { font-size: 12px; color: #64748b; }
.nc-table { width: 100%; border-collapse: collapse; }
.nc-table th, .nc-table td { text-align: left; padding: 11px 10px; border-bottom: 1px solid #e6ebf1; font-size: 13px; vertical-align: middle; }
.nc-table th { font-size: 12px; color: #64748b; font-weight: 600; background: #f8fafc; }
.nc-summary-cell { max-width: 320px; color: #475569; overflow-wrap: anywhere; font-size: 12.5px; }
.nc-time-cell { white-space: nowrap; font-size: 12px; color: #64748b; }
.nc-type-badge { font-size: 11.5px; padding: 2px 8px; border-radius: 999px; background: #e0e7ff; color: #3730a3; white-space: nowrap; }
.nc-default-badge { font-size: 11.5px; padding: 2px 8px; border-radius: 999px; background: #dcfce7; color: #166534; white-space: nowrap; }
.nc-muted { font-size: 12px; color: #94a3b8; }
.nc-row-actions { display: flex; align-items: center; gap: 6px; flex-wrap: nowrap; }
.nc-empty-box { padding: 28px 16px; text-align: center; display: grid; justify-items: center; gap: 12px; color: #64748b; font-size: 13px; }
.nc-empty-box p { margin: 0; }
.nc-modal-backdrop { position: fixed; inset: 0; z-index: 1200; background: rgba(15, 23, 42, 0.45); display: flex; align-items: center; justify-content: center; padding: 16px; }
.nc-modal-card { width: min(640px, 100%); max-height: 90vh; overflow: auto; background: #fff; border-radius: 12px; border: 1px solid #dbe4f0; box-shadow: 0 20px 50px rgba(15, 23, 42, 0.2); padding: 18px 20px; display: grid; gap: 14px; }
.nc-modal-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
.nc-modal-head h2 { margin: 0; font-size: 16px; color: #0f172a; }
.nc-modal-head p { margin: 3px 0 0; font-size: 12px; color: #64748b; }
.nc-close-btn { border: 0; background: transparent; color: #64748b; cursor: pointer; padding: 4px; border-radius: 6px; }
.nc-close-btn:hover { background: #f1f5f9; color: #0f172a; }
.nc-form { display: grid; gap: 12px; }
.nc-form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
@media (max-width: 640px) { .nc-form-grid { grid-template-columns: 1fr; } }
.nc-wide { grid-column: 1 / -1; }
.nc-form-grid label { display: grid; gap: 4px; font-size: 12px; color: #334155; }
.nc-form-grid input, .nc-form-grid select { padding: 7px 9px; border: 1px solid #cbd5e1; border-radius: 7px; font-size: 13px; background: #fff; color: #0f172a; }
.nc-form-grid small { font-size: 11.5px; color: #64748b; }
.nc-flags { display: flex; flex-wrap: wrap; gap: 14px; }
.nc-check { display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; color: #1e293b; cursor: pointer; }
.nc-check input { width: auto; }
.nc-submit-row { display: flex; justify-content: flex-end; gap: 8px; padding-top: 8px; border-top: 1px solid #e2e8f0; }
</style>
