import { onBeforeUnmount, ref, watch } from 'vue'
import { useAuthStore } from '../../auth'
import { ApiError, errorMessage } from '../../../shared/api/client'
import { queryAsOf } from '../api/asOf'
import type { PortfolioAccount } from '../types'
import type { AsOfRequest, AsOfResponse } from '../types/asOf'

export const beijingLedgerNow = () => new Date(Date.now() + 8 * 3600_000).toISOString().slice(0, 19)
export function ledgerTimeToUtc(value: string): string {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?$/.test(value)) throw new Error('请输入有效的北京时间。')
  const normalized = value.length === 16 ? `${value}:00` : value
  const date = new Date(`${normalized}+08:00`)
  if (!Number.isFinite(date.getTime()) || normalized.slice(0, 4) < '1900' || new Date(date.getTime() + 8 * 3600_000).toISOString().slice(0, 19) !== normalized) throw new Error('请输入1900年起的有效北京时间。')
  if (date.getTime() > Date.now()) throw new Error('截止时间不能晚于现在。')
  return date.toISOString()
}

export function useHistoricalLedger(props: { accounts: PortfolioAccount[]; selected?: string }) {
  const auth = useAuthStore()
  const accountId = ref(props.accounts.find(item => item.id === props.selected)?.id || props.accounts[0]?.id || '')
  const cutoff = ref(beijingLedgerNow()), view = ref<'RECORDED' | 'RESTATED'>('RECORDED')
  const customKnownAt = ref(false), knownAt = ref('')
  const result = ref<AsOfResponse | null>(null), loading = ref(false), error = ref('')
  let controller = new AbortController(), serial = 0
  function invalidate() {
    controller.abort(); controller = new AbortController(); serial++
    result.value = null; loading.value = false; error.value = ''
  }
  function clear() {
    invalidate(); accountId.value = ''; cutoff.value = ''; view.value = 'RECORDED'; customKnownAt.value = false; knownAt.value = ''
  }
  watch([accountId, cutoff, view, customKnownAt, knownAt], invalidate, { flush: 'sync' })
  watch(view, value => { if (value === 'RESTATED') { customKnownAt.value = false; knownAt.value = '' } }, { flush: 'sync' })
  watch(() => props.accounts, accounts => {
    if (!accounts.some(item => item.id === accountId.value)) accountId.value = accounts.find(item => item.id === props.selected)?.id || accounts[0]?.id || ''
  })
  watch(() => auth.epoch, clear, { flush: 'sync' })
  window.addEventListener('auth:cleared', clear)
  onBeforeUnmount(() => { clear(); window.removeEventListener('auth:cleared', clear) })

  async function query() {
    if (loading.value) return
    invalidate()
    if (!props.accounts.some(item => item.id === accountId.value)) return
    if (!auth.authenticated) { error.value = '请先验证访问身份后查询历史账本。'; return }
    let body: AsOfRequest
    try {
      const utcCutoff = ledgerTimeToUtc(cutoff.value)
      body = { cutoff: utcCutoff, view: view.value }
      if (view.value === 'RECORDED' && customKnownAt.value) {
        const utcKnown = ledgerTimeToUtc(knownAt.value)
        if (utcKnown < utcCutoff) throw new Error('知悉截止时间不能早于业务截止时间。')
        body.known_at = utcKnown
      }
    } catch (cause) { error.value = errorMessage(cause); return }
    const id = accountId.value, epoch = auth.epoch, version = ++serial, signal = controller.signal
    const current = () => version === serial && epoch === auth.epoch && !signal.aborted
    loading.value = true
    try {
      const value = await queryAsOf(id, body, { signal })
      if (current()) {
        if (value.account_id !== id || value.view !== body.view) error.value = '返回的历史账本与查询条件不一致，请重新查询。'
        else result.value = value
      }
    } catch (cause) {
      if (current()) error.value = cause instanceof ApiError ? `${cause.message}（${cause.code}；请求 ID：${cause.requestId}）` : errorMessage(cause)
    } finally { if (current()) loading.value = false }
  }
  return { accountId, cutoff, view, customKnownAt, knownAt, result, loading, error, query }
}
