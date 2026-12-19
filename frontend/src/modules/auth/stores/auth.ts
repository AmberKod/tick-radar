import { ref } from 'vue'
import { defineStore } from 'pinia'
import { ApiError, errorMessage, setAccessToken } from '../../../shared/api/client'
import * as authApi from '../api'

export const useAuthStore = defineStore('auth', () => {
  const authenticated = ref(false)
  const username = ref<string | null>(null)
  const authMethod = ref<'session' | 'token' | null>(null)
  // 默认先展示 Token 入口，直到 restore() 从 /auth/config 确认服务端启用了账号密码登录；
  // 既保证线上自动以账号密码为主入口，又不破坏直接挂载单组件的既有前端测试。
  const passwordEnabled = ref(false)
  const tokenEnabled = ref(true)
  const loading = ref(false)
  const restoring = ref(false)
  const error = ref('')
  const epoch = ref(0)
  let controller: AbortController | undefined
  let restoredOnce = false

  function clearLocal() {
    controller?.abort()
    controller = undefined
    setAccessToken('')
    authenticated.value = false
    username.value = null
    authMethod.value = null
    loading.value = false
    epoch.value++
    window.dispatchEvent(new CustomEvent('auth:cleared'))
  }

  function logout() {
    const hadSession = authMethod.value === 'session'
    clearLocal()
    if (hadSession && typeof authApi.logoutSession === 'function') {
      void authApi.logoutSession().catch(() => {})
    }
  }

  window.addEventListener('api:unauthorized', () => {
    clearLocal()
    error.value = '登录会话或访问 Token 已失效，请重新登录。'
  })

  /** 页面加载时静默检查 HttpOnly Cookie 会话与支持的登录方式，实现刷新不掉登录。 */
  async function restore() {
    if (restoredOnce || authenticated.value) return
    restoredOnce = true
    restoring.value = true
    const current = new AbortController()
    controller = current
    try {
      if (typeof authApi.getAuthConfig === 'function') {
        const cfg = await authApi.getAuthConfig(current.signal).catch(() => null)
        if (!current.signal.aborted && cfg) {
          passwordEnabled.value = cfg.password_enabled
          tokenEnabled.value = cfg.token_enabled
        }
      }
      if (current.signal.aborted) return
      const session = await authApi.verifySession(current.signal, true)
      if (current.signal.aborted) return
      if (session?.authenticated) {
        authenticated.value = true
        username.value = session.username ?? null
        authMethod.value = session.auth_method ?? 'session'
      }
    } catch {
      // 未登录时 401/503 属正常状态，静默忽略，等待用户主动登录。
    } finally {
      if (controller === current) controller = undefined
      restoring.value = false
    }
  }

  async function loginPassword(user: string, password: string) {
    clearLocal()
    error.value = ''
    if (!user.trim() || !password) {
      error.value = '请输入账号和密码'
      return
    }
    const current = new AbortController()
    controller = current
    loading.value = true
    try {
      const session = await authApi.loginWithPassword(user.trim(), password, current.signal)
      if (current.signal.aborted) return
      if (!session.authenticated) throw new Error('登录未通过')
      authenticated.value = true
      username.value = session.username ?? user.trim()
      authMethod.value = session.auth_method ?? 'session'
    } catch (cause) {
      if (current.signal.aborted) return
      error.value =
        cause instanceof ApiError && cause.code === 'PASSWORD_AUTH_NOT_CONFIGURED'
          ? 'PASSWORD_AUTH_NOT_CONFIGURED：后端尚未配置账号密码登录，请使用访问 Token 或联系管理员配置。'
          : errorMessage(cause)
    } finally {
      if (controller === current) {
        loading.value = false
        controller = undefined
      }
    }
  }

  async function login(token: string) {
    clearLocal()
    error.value = ''
    if (!token.trim()) {
      error.value = '请输入访问 Token'
      return
    }
    const current = new AbortController()
    controller = current
    loading.value = true
    setAccessToken(token.trim())
    try {
      // 显式开启 silentUnauthorized，避免 401 触发全局 api:unauthorized 自中止并吞掉真实错误。
      const session = await authApi.verifySession(current.signal, true)
      if (current.signal.aborted) return
      if (!session.authenticated) throw new Error('Token 验证未通过')
      authenticated.value = true
      username.value = session.username ?? null
      authMethod.value = 'token'
    } catch (cause) {
      if (current.signal.aborted) return
      setAccessToken('')
      error.value =
        cause instanceof ApiError && cause.code === 'AUTH_NOT_CONFIGURED'
          ? 'AUTH_NOT_CONFIGURED：后端尚未配置访问 Token，请先完成服务端配置。'
          : errorMessage(cause)
    } finally {
      if (controller === current) {
        loading.value = false
        controller = undefined
      }
    }
  }

  return {
    authenticated,
    username,
    authMethod,
    passwordEnabled,
    tokenEnabled,
    loading,
    restoring,
    error,
    epoch,
    restore,
    loginPassword,
    login,
    logout,
  }
})
