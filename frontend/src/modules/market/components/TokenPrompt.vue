<script setup lang="ts">
import { computed, ref } from 'vue'
import { NAlert, NButton, NInput } from 'naive-ui'
import { useAuthStore } from '../../auth'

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

async function submitPassword() {
  const user = username.value.trim()
  const pass = password.value
  password.value = ''
  await auth.loginPassword(user, pass)
}

async function submitToken() {
  const value = token.value
  token.value = ''
  await auth.login(value)
}
</script>

<template>
  <div v-if="!auth.authenticated" class="entry-form">
    <p v-if="activeMode === 'password'">加入自选需要验证登录：使用账号密码登录（安全会话 Cookie，刷新不掉线），也可切换为 API Token。</p>
    <p v-else>加入自选需要验证单用户访问 Token。Token 仅保存在当前页面内存。</p>

    <div v-if="auth.passwordEnabled && auth.tokenEnabled" class="toolbar">
      <NButton size="tiny" :type="activeMode === 'password' ? 'primary' : 'default'" @click="mode = 'password'; auth.error = ''">账号密码</NButton>
      <NButton size="tiny" :type="activeMode === 'token' ? 'primary' : 'default'" @click="mode = 'token'; auth.error = ''">API Token</NButton>
    </div>

    <form v-if="activeMode === 'password'" class="toolbar" @submit.prevent="submitPassword">
      <NInput v-model:value="username" name="username" :input-props="{ autocomplete: 'username' }" aria-label="登录账号" placeholder="账号" :disabled="auth.loading" />
      <NInput v-model:value="password" name="password" type="password" show-password-on="click" :input-props="{ autocomplete: 'current-password' }" aria-label="登录密码" placeholder="密码" :disabled="auth.loading" />
      <NButton type="primary" attr-type="submit" :loading="auth.loading" :disabled="auth.loading || !username.trim() || !password">登录</NButton>
    </form>

    <form v-else class="toolbar" @submit.prevent="submitToken">
      <NInput v-model:value="token" type="password" autocomplete="off" aria-label="访问 Token" placeholder="输入访问 Token" />
      <NButton type="primary" attr-type="submit" :loading="auth.loading" :disabled="auth.loading || !token.trim()">验证</NButton>
    </form>

    <NAlert v-if="auth.error" type="error">{{ auth.error }}</NAlert>
  </div>
  <slot v-else />
</template>
