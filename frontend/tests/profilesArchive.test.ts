import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ArchivePanel from '../src/modules/indicators/components/IndicatorProfileArchivePanel.vue'
import ProfilePanel from '../src/modules/indicators/components/IndicatorProfilePanel.vue'
import { useAuthStore } from '../src/modules/auth/stores/auth'
import { setAccessToken } from '../src/shared/api/client'
import type { IndicatorProfile, ProfileDefault, ProfileRevision } from '../src/modules/indicators/types'

const p: IndicatorProfile = { id: 'profile-1', name: '参数一', timeframe: 'day', price_adjustment: 'raw', market_scope: 'ALL', parameters: { ma_period: 20, macd_fast: 6, macd_slow: 13, macd_signal: 5, kdj_lookback: 13, kdj_k: 5, kdj_d: 5, atr_period: 14 }, version: 3, algorithm_version: 'daily-v1', parameter_hash: 'hash', created_at: '2026-11-20T00:00:00Z', updated_at: '2026-11-20T00:00:00Z' }
const archived: ProfileRevision = { revision_id: 'revision-1', profile: p, archived_at: '2026-11-23T00:00:00Z', action: 'BASELINE', snapshot_sha256: 'a'.repeat(64) }
const context = { timeframe: 'day' as const, price_adjustment: 'raw' as const, market: 'CN' as const }
const unset: ProfileDefault = { context, revision: 0, status: 'UNSET', pinned: null }
const pinned: ProfileDefault = { ...unset, revision: 1, status: 'PINNED', pinned: archived }
const wrappers: VueWrapper[] = []
const response = (data: unknown, status = 200) => Response.json(data, { status })
function open(changes: Record<string, unknown> = {}) {
  const wrapper = mount(ArchivePanel, { props: { timeframe: 'day', adjustment: 'raw', market: 'CN', refreshKey: 0, selected: p, ...changes } })
  wrappers.push(wrapper); return wrapper
}
async function click(wrapper: VueWrapper, name: string) { await wrapper.findAll('button').find(x => x.text() === name)!.trigger('click'); await flushPromises() }
const sent = () => JSON.parse(String(vi.mocked(fetch).mock.calls.at(-1)![1]?.body))
beforeEach(() => {
  setActivePinia(createPinia()); useAuthStore().authenticated = true; setAccessToken('test-token')
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response(unset)))
})
afterEach(() => { wrappers.splice(0).forEach(w => w.unmount()); vi.unstubAllGlobals() })

describe('固定版本默认及历史参数', () => {
  it('只读取实际市场默认，不自动载入；设置固定所选版本并携CAS', async () => {
    const wrapper = open(); await flushPromises()
    expect(fetch).toHaveBeenCalledWith('/api/v1/indicators/profile-default?timeframe=day&price_adjustment=raw&market=CN', expect.objectContaining({ method: 'GET' }))
    expect(wrapper.emitted('load')).toBeUndefined()
    vi.mocked(fetch).mockResolvedValueOnce(response(pinned))
    await click(wrapper, '设为此市场默认')
    expect(sent()).toEqual({ ...context, expected_revision: 0, profile_id: p.id, profile_version: 3 })
    expect(wrapper.text()).toContain('v3'); expect(wrapper.emitted('load')).toBeUndefined()
  })
  it('载入默认重新GET固定档案，仅填写参数；当前配置删除后仍可载入', async () => {
    vi.mocked(fetch).mockImplementation(async () => response(pinned))
    const wrapper = open({ selected: undefined }); await flushPromises()
    await click(wrapper, '载入默认')
    expect(wrapper.emitted('load')).toEqual([[p.parameters]])
    expect(fetch).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('查询后应用')
  })
  it('清除默认不改变参数，使用当前修订号', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(response(pinned))
    const wrapper = open(); await flushPromises()
    vi.mocked(fetch).mockResolvedValueOnce(response({ ...unset, revision: 2 }))
    await click(wrapper, '清除默认')
    expect(sent()).toEqual({ ...context, expected_revision: 1 })
    expect(vi.mocked(fetch).mock.calls.at(-1)![0]).toBe('/api/v1/indicators/profile-default/clear')
    expect(wrapper.emitted('load')).toBeUndefined()
  })
  it('CAS冲突保留草稿且禁重试，刷新后读取新修订', async () => {
    const wrapper = open(); await flushPromises()
    vi.mocked(fetch).mockResolvedValueOnce(response({ code: 'DEFAULT_VERSION_CONFLICT', message: '默认已改变' }, 409))
    await click(wrapper, '设为此市场默认')
    expect(wrapper.text()).toContain('刷新配置后重试')
    expect(wrapper.findAll('button').find(b => b.text() === '设为此市场默认')!.attributes('disabled')).toBeDefined()
    expect(fetch).toHaveBeenCalledTimes(2)
    vi.mocked(fetch).mockResolvedValueOnce(response({ ...unset, revision: 4 }))
    await wrapper.setProps({ refreshKey: 1 }); await flushPromises()
    vi.mocked(fetch).mockResolvedValueOnce(response({ ...pinned, revision: 5 }))
    await click(wrapper, '设为此市场默认'); expect(sent().expected_revision).toBe(4)
  })
  it('历史选择不载入，显式GET版本后载入，固定历史而非当前版本', async () => {
    const wrapper = open(); await flushPromises()
    const old = { ...archived, profile: { ...p, version: 1, parameters: { ...p.parameters, ma_period: 12 } } }
    vi.mocked(fetch).mockResolvedValueOnce(response({ items: [archived, old], total: 2, page: 1, page_size: 20 }))
    await click(wrapper, '查看历史版本')
    await wrapper.get('[aria-label="历史版本"]').setValue('1')
    expect(wrapper.emitted('load')).toBeUndefined()
    expect(wrapper.emitted('archiveSelection')?.at(-1)).toEqual([true])
    vi.mocked(fetch).mockResolvedValueOnce(response(old)); await click(wrapper, '载入历史版本')
    expect(vi.mocked(fetch).mock.calls.at(-1)![0]).toBe('/api/v1/indicators/profiles/profile-1/versions/1')
    expect(wrapper.emitted('load')).toEqual([[old.profile.parameters]])
    vi.mocked(fetch).mockResolvedValueOnce(response({ ...pinned, pinned: old }))
    await click(wrapper, '设为此市场默认'); expect(sent().profile_version).toBe(1)
  })
  it('历史响应身份或版本不符不得载入', async () => {
    const wrapper = open(); await flushPromises()
    vi.mocked(fetch).mockResolvedValueOnce(response({ items: [archived], total: 1, page: 1, page_size: 20 }))
    await click(wrapper, '查看历史版本'); await wrapper.get('[aria-label="历史版本"]').setValue('3')
    vi.mocked(fetch).mockResolvedValueOnce(response({ ...archived, profile: { ...p, version: 2 } }))
    await click(wrapper, '载入历史版本')
    expect(wrapper.emitted('load')).toBeUndefined()
    expect(wrapper.text()).toContain('返回的历史版本与选择不一致')
  })
  it('分页携带页码，不把新页自动载入或设为默认', async () => {
    const wrapper = open(); await flushPromises()
    vi.mocked(fetch).mockResolvedValueOnce(response({ items: [archived], total: 21, page: 1, page_size: 20 }))
    await click(wrapper, '查看历史版本')
    vi.mocked(fetch).mockResolvedValueOnce(response({ items: [archived], total: 21, page: 2, page_size: 20 }))
    await click(wrapper, '下一页')
    expect(vi.mocked(fetch).mock.calls.at(-1)![0]).toContain('page=2&page_size=20')
    expect(wrapper.emitted('load')).toBeUndefined()
  })
  it.each(['logout', 'epoch', 'context', 'unmount'])('%s中止请求且迟到私有档案不回填', async action => {
    let resolve!: (r: Response) => void
    vi.mocked(fetch).mockImplementationOnce(() => new Promise(done => { resolve = done }))
    const wrapper = open(); await flushPromises()
    const signal = vi.mocked(fetch).mock.calls[0]![1]!.signal!
    if (action === 'logout') useAuthStore().logout()
    else if (action === 'epoch') useAuthStore().epoch++
    else if (action === 'context') { vi.mocked(fetch).mockResolvedValueOnce(response({ ...unset, context: { ...context, market: 'US' } })); await wrapper.setProps({ market: 'US' }) }
    else { wrapper.unmount(); wrappers.splice(wrappers.indexOf(wrapper), 1) }
    resolve(response(pinned)); await flushPromises()
    expect(signal.aborted).toBe(true); expect(wrapper.emitted('load')).toBeUndefined()
    if (action !== 'unmount') expect(wrapper.text()).not.toContain('默认：参数一')
  })
  it.each([{ market: null }, { timeframe: 'm15', market: 'HK', adjustment: 'vendor_unverified' }, { market: 'US', adjustment: 'hfq' }])('不兼容上下文不读默认 %j', async changes => {
    const wrapper = open(changes); await flushPromises()
    expect(fetch).not.toHaveBeenCalled(); expect(wrapper.text()).toContain('确定实际市场')
  })
  it('返回上下文不符或算法不符不得载入', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(response({ ...pinned, context: { ...context, market: 'US' } }))
    const wrapper = open(); await flushPromises(); expect(wrapper.text()).toContain('上下文不匹配')
    vi.mocked(fetch).mockResolvedValueOnce(response(pinned)); await wrapper.setProps({ refreshKey: 1 }); await flushPromises()
    vi.mocked(fetch).mockResolvedValueOnce(response({ ...pinned, pinned: { ...archived, profile: { ...p, algorithm_version: 'm15-v1' } } }))
    await click(wrapper, '载入默认'); expect(wrapper.emitted('load')).toBeUndefined(); expect(wrapper.text()).toContain('不兼容')
  })
  it('完整管理面板挂载档案且历史选择禁覆盖旧版本', async () => {
    vi.mocked(fetch).mockImplementation(async url => String(url).includes('profile-default') ? response(unset) : response({ items: [p] }))
    const wrapper = mount(ProfilePanel, { props: { parameters: p.parameters, timeframe: 'day', adjustment: 'raw', market: 'CN' } }); wrappers.push(wrapper)
    await flushPromises(); await wrapper.get('[aria-label="已保存配置"]').setValue(p.id)
    vi.mocked(fetch).mockResolvedValueOnce(response({ items: [archived], total: 1, page: 1, page_size: 20 }))
    await click(wrapper, '查看历史版本'); await wrapper.get('[aria-label="历史版本"]').setValue('3')
    expect(wrapper.findAll('button').find(b => b.text() === '覆盖更新')!.attributes('disabled')).toBeDefined()
    expect(wrapper.emitted('load')).toBeUndefined()
  })
})
