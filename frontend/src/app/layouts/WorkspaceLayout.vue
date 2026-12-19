<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { NButton, NIcon } from 'naive-ui'
import { Radar, RefreshCw, ChevronRight, Volume2, VolumeX, Bell } from 'lucide-vue-next'
import { navGroups, workspaceModules } from '../router/modules'
import { useSystemStore } from '../../modules/system/stores/system'
import { LoginScreen, useAuthStore } from '../../modules/auth'
import { getInbox } from '../../modules/notifications/api'
import { isAlertSoundEnabled, playAlertChime, setAlertSoundEnabled } from '../../shared/utils/alertSound'

const auth = useAuthStore()
const route = useRoute()
const system = useSystemStore()

const soundEnabled = ref(isAlertSoundEnabled())
const unreadCount = ref(0)
const latestToast = ref<{ id: string; title: string; body: string } | null>(null)
let lastKnownLatestId = ''
let inboxInitialized = false
let pollTimer: number | undefined
let toastTimer: number | undefined
let pollController: AbortController | undefined
let pollGeneration = 0

function toggleSound() {
  soundEnabled.value = !soundEnabled.value
  setAlertSoundEnabled(soundEnabled.value)
  if (soundEnabled.value) playAlertChime()
}

function dismissToast() {
  latestToast.value = null
  if (toastTimer) { window.clearTimeout(toastTimer); toastTimer = undefined }
}

async function pollInbox(initial = false) {
  if (!auth.authenticated) return
  const gen = pollGeneration
  pollController?.abort()
  const request = new AbortController()
  pollController = request
  try {
    const page = await getInbox(1, true, { signal: request.signal })
    if (!auth.authenticated || request.signal.aborted || gen !== pollGeneration) return
    unreadCount.value = page.total
    const head = page.items[0]
    if (initial) {
      inboxInitialized = true
      lastKnownLatestId = head?.id ?? ''
      return
    }
    if (!head) {
      lastKnownLatestId = ''
      return
    }
    if (inboxInitialized && head.id !== lastKnownLatestId) {
      latestToast.value = { id: head.id, title: head.title, body: head.body }
      if (soundEnabled.value) playAlertChime()
      if (toastTimer) window.clearTimeout(toastTimer)
      toastTimer = window.setTimeout(() => { latestToast.value = null }, 8000)
    }
    lastKnownLatestId = head.id
  } catch {
    // 后台静默轮询失败不影响主视图
  }
}

function startPolling() {
  stopPolling()
  void pollInbox(true)
  pollTimer = window.setInterval(() => { void pollInbox(false) }, 15_000)
}

function stopPolling() {
  ++pollGeneration
  pollController?.abort()
  pollController = undefined
  if (pollTimer) { window.clearInterval(pollTimer); pollTimer = undefined }
  dismissToast()
  unreadCount.value = 0
  lastKnownLatestId = ''
  inboxInitialized = false
}

const groupedNav = computed(() =>
  navGroups
    .map(group => ({
      ...group,
      items: workspaceModules.filter(module => module.group === group.key),
    }))
    .filter(group => group.items.length > 0),
)

watch(
  () => auth.authenticated,
  loggedIn => {
    if (loggedIn) {
      void system.refresh()
      startPolling()
    } else {
      system.clear()
      stopPolling()
    }
  },
  { immediate: true },
)

onMounted(() => { void auth.restore() })
onUnmounted(() => { system.cancel(); stopPolling() })
</script>

<template>
  <div class="app-root">
    <LoginScreen v-if="!auth.authenticated" />
    <div v-else class="workspace">
      <aside class="sidebar">
        <RouterLink to="/dashboard" class="brand" aria-label="TickRadar 首页">
          <span class="brand-mark"><NIcon :component="Radar" size="22" /></span>
          <span>TickRadar<small>跨市场投资监控与资产台</small></span>
        </RouterLink>
        <nav class="navigation" aria-label="主要导航">
          <template v-for="group in groupedNav" :key="group.key">
            <div class="nav-group-title">{{ group.label }}</div>
            <RouterLink
              v-for="module in group.items"
              :key="module.key"
              :to="module.path"
              class="nav-item"
              :class="{ active: route.path === module.path }"
              :aria-current="route.path === module.path ? 'page' : undefined"
            >
              <NIcon :component="module.icon" size="18" />
              <span>{{ module.label }}</span>
              <span v-if="!module.enabled" class="nav-dot" aria-label="未启用"></span>
            </RouterLink>
          </template>
        </nav>
        <div class="sidebar-bottom">
          <div class="phase-label">
            <span class="status-dot" :class="system.connected ? 'green' : 'amber'"></span>
            {{ system.connected ? '行情与服务在线' : '服务待连接' }}
          </div>
          <div class="build-version">
            <span>{{ system.status?.version || 'v0.1.0' }}</span>
            <span>OBSERVATION</span>
          </div>
        </div>
      </aside>
      <div class="main-shell">
        <header class="topbar">
          <div class="breadcrumb">
            <span>TickRadar</span>
            <NIcon :component="ChevronRight" size="14" />
            <strong>{{ route.meta.title }}</strong>
          </div>
          <div class="topbar-actions">
            <RouterLink to="/alerts" class="inbox-badge-btn" :title="`站内未读预警通知：${unreadCount} 条`" data-testid="topbar-inbox-badge">
              <NIcon :component="Bell" size="15" />
              <span v-if="unreadCount > 0" class="inbox-count">{{ unreadCount > 99 ? '99+' : unreadCount }}</span>
            </RouterLink>
            <button
              type="button"
              class="sound-toggle-btn"
              :aria-pressed="soundEnabled"
              :title="soundEnabled ? '预警提示音已开启（点击静音）' : '预警提示音已静音（点击开启）'"
              data-testid="topbar-sound-toggle"
              @click="toggleSound"
            >
              <NIcon :component="soundEnabled ? Volume2 : VolumeX" size="15" />
            </button>
            <span v-if="auth.username" class="auth-user-badge" data-testid="auth-user-badge">已登录：{{ auth.username }}</span>
            <span class="connection">
              <span class="status-dot" :class="system.loading ? 'amber' : system.connected ? 'green' : 'gray'"></span>
              {{ system.loading ? '正在检查' : system.connected ? 'API 已连接' : 'API 未连接' }}
            </span>
            <NButton size="small" :loading="system.loading" :disabled="system.loading" @click="system.refresh()">
              <template #icon><NIcon :component="RefreshCw" /></template>
              刷新状态
            </NButton>
            <NButton size="small" @click="auth.logout()">退出访问</NButton>
          </div>
        </header>
        <main id="main-content" class="main-content"><RouterView :key="auth.epoch" /></main>
        <footer class="workspace-footer">
          <span>TickRadar <span class="footer-divider">/</span> 个人跨市场投资监控与资产工作台</span>
          <span>数据仅供投研观察，不构成投资建议</span>
        </footer>
      </div>
    </div>
    <aside v-if="auth.authenticated && latestToast" class="alert-live-toast" role="status" data-testid="alert-live-toast">
      <div class="alt-head">
        <strong>{{ latestToast.title }}</strong>
        <button type="button" aria-label="关闭通知弹窗" @click="dismissToast">×</button>
      </div>
      <p>{{ latestToast.body }}</p>
      <RouterLink to="/alerts" @click="dismissToast">前往预警与通知 →</RouterLink>
    </aside>
  </div>
</template>

<style scoped>
.app-root { min-height: 100dvh; }
.inbox-badge-btn, .sound-toggle-btn { position: relative; display: inline-flex; align-items: center; justify-content: center; width: 30px; height: 30px; border-radius: 8px; border: 1px solid #d9e2ef; background: #fff; color: #334155; cursor: pointer; text-decoration: none; }
.inbox-badge-btn:hover, .sound-toggle-btn:hover { border-color: #2563eb; color: #2563eb; }
.inbox-count { position: absolute; top: -5px; right: -6px; min-width: 16px; height: 16px; padding: 0 4px; border-radius: 999px; background: #dc2626; color: #fff; font-size: 10px; font-weight: 700; display: inline-flex; align-items: center; justify-content: center; }
.alert-live-toast { position: fixed; right: 20px; bottom: 20px; z-index: 1300; width: min(360px, calc(100vw - 32px)); background: #fff; border: 1px solid #bfdbfe; border-left: 4px solid #2563eb; border-radius: 10px; box-shadow: 0 12px 32px rgba(15, 23, 42, 0.16); padding: 12px 14px; display: grid; gap: 6px; font-size: 12px; color: #334155; }
.alt-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.alt-head strong { color: #0f172a; font-size: 13px; }
.alt-head button { border: 0; background: transparent; color: #64748b; font-size: 16px; cursor: pointer; }
.alert-live-toast p { margin: 0; line-height: 1.5; }
.alert-live-toast a { color: #2563eb; font-weight: 600; text-decoration: none; }
</style>
