<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NAlert, NButton, NInput } from 'naive-ui'
import { useAuthStore } from '../stores/auth'

const auth = useAuthStore()
const mode = ref<'password' | 'token'>('password')
const username = ref('')
const password = ref('')
const token = ref('')

const activeMode = computed<'password' | 'token'>(() => {
  if (!auth.passwordEnabled && auth.tokenEnabled) return 'token'
  if (auth.passwordEnabled && !auth.tokenEnabled) return 'password'
  return mode.value
})

watch(() => auth.epoch, () => {
  password.value = ''
  token.value = ''
}, { flush: 'sync' })

function submitPassword() {
  const user = username.value.trim()
  const pass = password.value
  password.value = ''
  void auth.loginPassword(user, pass)
}

function submitToken() {
  const value = token.value
  token.value = ''
  void auth.login(value)
}
</script>

<template>
  <slot v-if="auth.authenticated" :key="auth.epoch" />
  <section v-else-if="auth.restoring" class="panel token-panel">
    <div class="eyebrow">PRIVATE WORKSPACE</div>
    <h2>正在恢复登录会话…</h2>
    <p class="muted">正在检查当前浏览器的安全会话状态。</p>
  </section>
  <section v-else class="panel token-panel">
    <div class="eyebrow">PRIVATE WORKSPACE</div>
    <h2>{{ activeMode === 'password' ? '登录工作台' : '验证访问 Token' }}</h2>
    <p v-if="activeMode === 'password'">
      使用服务端配置的账号密码登录，签发浏览器安全会话（HttpOnly Cookie），刷新页面不掉登录，支持浏览器记住密码。
    </p>
    <p v-else>
      使用单用户 API Token 临时验证，仅保存在当前页面内存中，刷新或退出后需重新输入。
    </p>

    <div v-if="auth.passwordEnabled && auth.tokenEnabled" class="auth-mode-switch" role="group" aria-label="登录方式">
      <button
        type="button"
        :aria-pressed="activeMode === 'password'"
        class="auth-mode-tab"
        :class="{ active: activeMode === 'password' }"
        @click="mode = 'password'; auth.error = ''"
      >
        账号密码登录
      </button>
      <button
        type="button"
        :aria-pressed="activeMode === 'token'"
        class="auth-mode-tab"
        :class="{ active: activeMode === 'token' }"
        @click="mode = 'token'; auth.error = ''"
      >
        API Token
      </button>
    </div>

    <form v-if="activeMode === 'password'" class="auth-login-form" @submit.prevent="submitPassword">
      <NInput
        v-model:value="username"
        name="username"
        :input-props="{ autocomplete: 'username' }"
        placeholder="输入账号"
        :disabled="auth.loading"
        aria-label="登录账号"
      />
      <NInput
        v-model:value="password"
        name="password"
        type="password"
        show-password-on="click"
        :input-props="{ autocomplete: 'current-password' }"
        placeholder="输入密码"
        :disabled="auth.loading"
        aria-label="登录密码"
      />
      <NButton
        type="primary"
        attr-type="submit"
        :loading="auth.loading"
        :disabled="auth.loading || !username.trim() || !password"
      >
        登录并进入
      </NButton>
    </form>

    <form v-else class="toolbar" @submit.prevent="submitToken">
      <NInput
        v-model:value="token"
        type="password"
        autocomplete="off"
        placeholder="输入服务端配置的 Token"
        :disabled="auth.loading"
        aria-label="访问 Token"
      />
      <NButton
        type="primary"
        attr-type="submit"
        :loading="auth.loading"
        :disabled="auth.loading || !token.trim()"
      >
        验证并进入
      </NButton>
    </form>

    <NAlert v-if="auth.error" type="error" class="feedback-alert">{{ auth.error }}</NAlert>
    <p class="muted">全部业务页面与行情数据均需登录后访问；容器健康探针保持独立。</p>
  </section>
</template>

<style scoped>
.auth-mode-switch {
  display: inline-flex;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  overflow: hidden;
  margin-bottom: 12px;
  background: #f8fafc;
}
.auth-mode-tab {
  padding: 5px 12px;
  border: 0;
  border-right: 1px solid #e2e8f0;
  background: transparent;
  color: #475569;
  font-size: 12px;
  cursor: pointer;
}
.auth-mode-tab:last-child { border-right: 0; }
.auth-mode-tab.active { background: #2563eb; color: #fff; font-weight: 600; }
.auth-login-form {
  display: grid;
  grid-template-columns: minmax(150px, 220px) minmax(180px, 260px) auto;
  gap: 10px;
  align-items: center;
  margin-bottom: 10px;
}
@media (max-width: 640px) {
  .auth-login-form { grid-template-columns: 1fr; }
}
</style>
