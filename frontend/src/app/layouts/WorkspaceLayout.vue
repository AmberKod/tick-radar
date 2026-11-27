<script setup lang="ts">
import { computed, onMounted, onUnmounted, watch } from 'vue'
import { useRoute } from 'vue-router'
import { NButton, NIcon } from 'naive-ui'
import { Radar, RefreshCw, ChevronRight } from 'lucide-vue-next'
import { navGroups, workspaceModules } from '../router/modules'
import { useSystemStore } from '../../modules/system/stores/system'
import { LoginScreen, useAuthStore } from '../../modules/auth'

const auth = useAuthStore()
const route = useRoute()
const system = useSystemStore()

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
    if (loggedIn) void system.refresh()
    else system.clear()
  },
  { immediate: true },
)

onMounted(() => { void auth.restore() })
onUnmounted(() => system.cancel())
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
  </div>
</template>

<style scoped>
.app-root { min-height: 100dvh; }
</style>
