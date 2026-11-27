import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'

vi.mock('../src/modules/auth/api', () => ({
  getAuthConfig: vi.fn(),
  verifySession: vi.fn(),
  loginWithPassword: vi.fn(),
  logoutSession: vi.fn(),
}))
vi.mock('naive-ui', () => ({
  NButton: { props: ['disabled', 'attrType', 'loading', 'type', 'size'], template: '<button :disabled="disabled" :type="attrType || \'button\'"><slot /></button>' },
  NInput: { props: ['value', 'type', 'placeholder'], emits: ['update:value'], template: '<input :type="type || \'text\'" :value="value" :placeholder="placeholder" @input="$emit(\'update:value\', $event.target.value)" />' },
  NAlert: { template: '<div role="alert"><slot /></div>' },
  NIcon: { template: '<i />' },
}))

import * as authApi from '../src/modules/auth/api'
import { systemApi } from '../src/modules/system/api'
import { useAuthStore } from '../src/modules/auth/stores/auth'
import { useSystemStore } from '../src/modules/system/stores/system'
import TokenGate from '../src/modules/auth/components/TokenGate.vue'
import WorkspaceLayout from '../src/app/layouts/WorkspaceLayout.vue'
import { ApiError } from '../src/shared/api/client'

vi.mock('vue-router', () => ({
  useRoute: () => ({ path: '/market', meta: { title: '行情看板' } }),
  RouterLink: { template: '<a><slot /></a>' },
  RouterView: { template: '<div data-testid="router-view-stub">BUSINESS</div>' },
}))
vi.mock('../src/modules/system/api', () => ({
  systemApi: { status: vi.fn(), modules: vi.fn() },
}))

beforeEach(() => {
  setActivePinia(createPinia())
  vi.resetAllMocks()
  vi.mocked(authApi.getAuthConfig).mockResolvedValue({ password_enabled: true, token_enabled: true })
  vi.mocked(authApi.logoutSession).mockResolvedValue(undefined)
  vi.mocked(systemApi.status).mockResolvedValue({ status: 'healthy', version: '0.1.0', components: {}, tasks: [] } as never)
  vi.mocked(systemApi.modules).mockResolvedValue({ modules: [] })
})

describe('单用户密码登录与 Cookie 会话恢复', () => {
  it('restore 命中有效 Cookie 会话时自动恢复登录态且不弹窗报错', async () => {
    vi.mocked(authApi.verifySession).mockResolvedValue({
      authenticated: true,
      username: 'amber',
      auth_method: 'session',
    })
    const auth = useAuthStore()
    await auth.restore()
    expect(auth.authenticated).toBe(true)
    expect(auth.username).toBe('amber')
    expect(auth.authMethod).toBe('session')
    expect(auth.error).toBe('')
  })

  it('restore 遇到 401 时静默保持未登录，不显示错误提示', async () => {
    vi.mocked(authApi.verifySession).mockRejectedValue(new ApiError('未登录', 401, 'UNAUTHORIZED', 'req-1'))
    const auth = useAuthStore()
    await auth.restore()
    expect(auth.authenticated).toBe(false)
    expect(auth.error).toBe('')
  })

  it('密码登录成功后保存用户名，退出时调用服务端注销撤销会话', async () => {
    vi.mocked(authApi.loginWithPassword).mockResolvedValue({
      authenticated: true,
      username: 'amber',
      auth_method: 'session',
    })
    const auth = useAuthStore()
    await auth.loginPassword('amber', 'synthetic-pass')
    expect(auth.authenticated).toBe(true)
    expect(auth.username).toBe('amber')
    expect(auth.authMethod).toBe('session')

    auth.logout()
    expect(auth.authenticated).toBe(false)
    expect(auth.username).toBeNull()
    expect(authApi.logoutSession).toHaveBeenCalledOnce()
  })

  it('TokenGate 在服务端启用密码登录时默认展示账号密码，并可切换至 API Token 模式', async () => {
    vi.mocked(authApi.loginWithPassword).mockResolvedValue({
      authenticated: true,
      username: 'amber',
      auth_method: 'session',
    })
    const auth = useAuthStore()
    auth.passwordEnabled = true
    auth.tokenEnabled = true
    const wrapper = mount(TokenGate, { slots: { default: '<div data-testid="private-body">OK</div>' } })
    expect(wrapper.text()).toContain('登录工作台')
    const inputs = wrapper.findAll('input')
    await inputs[0]!.setValue('amber')
    await inputs[1]!.setValue('synthetic-pass')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(authApi.loginWithPassword).toHaveBeenCalledWith('amber', 'synthetic-pass', expect.any(AbortSignal))
    expect(wrapper.find('[data-testid="private-body"]').exists()).toBe(true)

    auth.logout()
    await flushPromises()
    const tokenBtn = wrapper.findAll('button').find(b => b.text().includes('API Token'))!
    await tokenBtn.trigger('click')
    expect(wrapper.text()).toContain('验证访问 Token')
    wrapper.unmount()
  })

  it('WorkspaceLayout 未登录时仅展示全站独立登录屏，不渲染侧边栏与业务路由', async () => {
    vi.mocked(authApi.verifySession).mockRejectedValue(new ApiError('未登录', 401, 'UNAUTHORIZED', 'req-2'))
    const wrapper = mount(WorkspaceLayout, {
      global: {
        stubs: {
          NIcon: { template: '<i />' },
          RouterLink: { template: '<a><slot /></a>' },
          RouterView: { template: '<div data-testid="router-view-stub">BUSINESS</div>' },
        },
      },
    })
    await flushPromises()
    expect(wrapper.find('[data-testid="site-auth-shell"]').exists()).toBe(true)
    expect(wrapper.find('aside.sidebar').exists()).toBe(false)
    expect(wrapper.find('[data-testid="router-view-stub"]').exists()).toBe(false)

    // 登录后立即进入完整工作台并拉取系统状态。
    const auth = useAuthStore()
    auth.authenticated = true
    auth.username = 'amber'
    await flushPromises()
    expect(wrapper.find('[data-testid="site-auth-shell"]').exists()).toBe(false)
    expect(wrapper.find('aside.sidebar').exists()).toBe(true)
    expect(wrapper.find('[data-testid="router-view-stub"]').exists()).toBe(true)
    expect(useSystemStore().connected).toBe(true)

    // 退出后立刻回到独立登录屏并清空系统状态。
    auth.logout()
    await flushPromises()
    expect(wrapper.find('[data-testid="site-auth-shell"]').exists()).toBe(true)
    expect(useSystemStore().status).toBeNull()
    wrapper.unmount()
  })
})
