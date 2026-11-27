<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NAlert, NButton, NInput } from 'naive-ui'
import { KeyRound, Lock, ShieldCheck, User } from 'lucide-vue-next'
import { useAuthStore } from '../stores/auth'

const props = withDefaults(defineProps<{ standalone?: boolean }>(), { standalone: false })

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

  <section v-else-if="auth.restoring" class="auth-card" :class="{ 'panel token-panel': !props.standalone }">
    <div class="auth-eyebrow">PRIVATE WORKSPACE</div>
    <h2 class="auth-title">正在恢复登录会话</h2>
    <p class="auth-subtitle">正在校验当前浏览器的安全会话状态…</p>
    <div class="auth-skeleton" aria-hidden="true">
      <div class="skeleton-bar" />
      <div class="skeleton-bar short" />
      <div class="skeleton-btn" />
    </div>
  </section>

  <section v-else class="auth-card" :class="{ 'panel token-panel': !props.standalone }">
    <div class="auth-header">
      <div class="auth-eyebrow">PRIVATE WORKSPACE</div>
      <h2 class="auth-title">{{ activeMode === 'password' ? '登录工作台' : '验证访问 Token' }}</h2>
      <p class="auth-subtitle">
        {{ activeMode === 'password' ? '输入账号与密码进入个人监控与资产工作台' : '使用服务端签发的单用户 API Token 临时访问' }}
      </p>
    </div>

    <div v-if="auth.passwordEnabled && auth.tokenEnabled" class="auth-segment" role="group" aria-label="登录方式">
      <button
        type="button"
        :aria-pressed="activeMode === 'password'"
        class="auth-segment-btn"
        :class="{ active: activeMode === 'password' }"
        @click="mode = 'password'; auth.error = ''"
      >
        账号密码登录
      </button>
      <button
        type="button"
        :aria-pressed="activeMode === 'token'"
        class="auth-segment-btn"
        :class="{ active: activeMode === 'token' }"
        @click="mode = 'token'; auth.error = ''"
      >
        API Token
      </button>
    </div>

    <form v-if="activeMode === 'password'" class="auth-form" @submit.prevent="submitPassword">
      <div class="field-group">
        <label class="field-label" for="tr-login-username">账号</label>
        <NInput
          v-model:value="username"
          class="auth-input"
          name="username"
          :input-props="{ id: 'tr-login-username', autocomplete: 'username' }"
          placeholder="输入账号"
          :disabled="auth.loading"
          aria-label="登录账号"
        >
          <template #prefix>
            <User class="field-icon" :size="16" aria-hidden="true" />
          </template>
        </NInput>
      </div>

      <div class="field-group">
        <label class="field-label" for="tr-login-password">密码</label>
        <NInput
          v-model:value="password"
          class="auth-input"
          name="password"
          type="password"
          show-password-on="click"
          :input-props="{ id: 'tr-login-password', autocomplete: 'current-password' }"
          placeholder="输入密码"
          :disabled="auth.loading"
          aria-label="登录密码"
        >
          <template #prefix>
            <Lock class="field-icon" :size="16" aria-hidden="true" />
          </template>
        </NInput>
      </div>

      <NButton
        type="primary"
        block
        attr-type="submit"
        class="auth-submit"
        :loading="auth.loading"
        :disabled="auth.loading || !username.trim() || !password"
      >
        登录并进入
      </NButton>
    </form>

    <form v-else class="auth-form" @submit.prevent="submitToken">
      <div class="field-group">
        <label class="field-label" for="tr-login-token">访问令牌</label>
        <NInput
          v-model:value="token"
          class="auth-input"
          type="password"
          show-password-on="click"
          autocomplete="off"
          :input-props="{ id: 'tr-login-token', autocomplete: 'off' }"
          placeholder="输入服务端配置的 Token"
          :disabled="auth.loading"
          aria-label="访问 Token"
        >
          <template #prefix>
            <KeyRound class="field-icon" :size="16" aria-hidden="true" />
          </template>
        </NInput>
      </div>

      <NButton
        type="primary"
        block
        attr-type="submit"
        class="auth-submit"
        :loading="auth.loading"
        :disabled="auth.loading || !token.trim()"
      >
        验证并进入
      </NButton>
    </form>

    <NAlert v-if="auth.error" type="error" class="auth-error">{{ auth.error }}</NAlert>

    <div class="auth-footnote">
      <ShieldCheck class="footnote-icon" :size="14" aria-hidden="true" />
      <span>
        {{ activeMode === 'password'
          ? 'HttpOnly 安全会话 Cookie，刷新页面自动保持登录状态'
          : 'Token 仅存当前页面内存，关闭或刷新后自动清除' }}
      </span>
    </div>
  </section>
</template>

<style scoped>
.auth-card {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 22px;
}

.auth-header {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.auth-eyebrow {
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.14em;
  color: #2563eb;
  text-transform: uppercase;
}

.auth-title {
  margin: 0;
  font-size: 26px;
  font-weight: 700;
  letter-spacing: -0.02em;
  color: #0f172a;
  line-height: 1.25;
}

.auth-subtitle {
  margin: 0;
  font-size: 14px;
  line-height: 1.6;
  color: #64748b;
}

.auth-segment {
  display: grid;
  grid-template-columns: 1fr 1fr;
  padding: 4px;
  border-radius: 10px;
  background: #f1f5f9;
  border: 1px solid #e2e8f0;
  gap: 4px;
}

.auth-segment-btn {
  padding: 9px 14px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: #475569;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.18s ease, color 0.18s ease, box-shadow 0.18s ease, transform 0.12s ease;
}

.auth-segment-btn:hover:not(.active) {
  color: #0f172a;
}

.auth-segment-btn.active {
  background: #ffffff;
  color: #0f172a;
  font-weight: 600;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.08), 0 1px 1px rgba(15, 23, 42, 0.04);
}

.auth-segment-btn:active {
  transform: scale(0.98);
}

.auth-form {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.field-group {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.field-label {
  font-size: 13px;
  font-weight: 600;
  color: #334155;
}

.auth-input {
  --n-height: 44px;
  --n-font-size: 14px;
  --n-border-radius: 10px;
}

.field-icon {
  color: #94a3b8;
  margin-right: 4px;
}

.auth-submit {
  margin-top: 4px;
  height: 44px;
  font-size: 15px;
  font-weight: 600;
  border-radius: 10px;
  transition: transform 0.12s ease;
}

.auth-submit:active:not(:disabled) {
  transform: scale(0.985);
}

.auth-error {
  margin-top: -6px;
}

.auth-footnote {
  display: flex;
  align-items: center;
  gap: 8px;
  padding-top: 16px;
  border-top: 1px solid #eef2f7;
  font-size: 12px;
  color: #64748b;
  line-height: 1.5;
}

.footnote-icon {
  flex-shrink: 0;
  color: #2563eb;
}

.auth-skeleton {
  display: flex;
  flex-direction: column;
  gap: 14px;
  margin-top: 4px;
}

.skeleton-bar,
.skeleton-btn {
  border-radius: 8px;
  background: linear-gradient(90deg, #f1f5f9 25%, #e2e8f0 50%, #f1f5f9 75%);
  background-size: 200% 100%;
  animation: shimmer 1.4s infinite linear;
}

.skeleton-bar { height: 42px; width: 100%; }
.skeleton-bar.short { width: 72%; }
.skeleton-btn { height: 44px; width: 100%; margin-top: 4px; }

@keyframes shimmer {
  0% { background-position: 200% 0; }
  100% { background-position: -200% 0; }
}

@media (prefers-reduced-motion: reduce) {
  .auth-segment-btn,
  .auth-submit { transition: none; }
  .skeleton-bar,
  .skeleton-btn { animation: none; }
}
</style>
