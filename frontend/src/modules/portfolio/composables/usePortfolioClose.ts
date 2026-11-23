import { onBeforeUnmount, ref, watch } from 'vue'
import { useAuthStore } from '../../auth'
import { ApiError, errorMessage } from '../../../shared/api/client'
import { queryPortfolioClose } from '../api/portfolioClose'
import { beijingLedgerNow, ledgerTimeToUtc } from './useHistoricalLedger'
import type { PortfolioCloseCurrency, PortfolioCloseRequest, PortfolioCloseResponse, PortfolioCloseView } from '../types/portfolioClose'

export function usePortfolioClose() {
  const auth = useAuthStore()
  const cutoff = ref(beijingLedgerNow()), view = ref<PortfolioCloseView>('RECORDED')
  const customKnownAt = ref(false), knownAt = ref(''), baseCurrency = ref<PortfolioCloseCurrency>('CNY')
  const result = ref<PortfolioCloseResponse | null>(null), loading = ref(false), error = ref('')
  let controller: AbortController | undefined
  let serial = 0

  function invalidate() {
    serial++
    controller?.abort()
    controller = undefined
    result.value = null
    loading.value = false
    error.value = ''
  }
  function clear() {
    invalidate()
    cutoff.value = ''; view.value = 'RECORDED'; customKnownAt.value = false; knownAt.value = ''; baseCurrency.value = 'CNY'
  }
  watch([cutoff, view, customKnownAt, knownAt, baseCurrency], invalidate, { flush: 'sync' })
  watch(view, value => {
    if (value === 'RESTATED') { customKnownAt.value = false; knownAt.value = '' }
  }, { flush: 'sync' })
  watch(() => auth.epoch, clear, { flush: 'sync' })
  window.addEventListener('auth:cleared', clear)
  onBeforeUnmount(() => { window.removeEventListener('auth:cleared', clear); clear() })

  async function query() {
    if (loading.value) return
    invalidate()
    if (!auth.authenticated) { error.value = '请先验证访问身份后查询组合预检。'; return }
    let body: PortfolioCloseRequest
    try {
      const utcCutoff = ledgerTimeToUtc(cutoff.value)
      body = { cutoff: utcCutoff, view: view.value, base_currency: baseCurrency.value }
      if (view.value === 'RECORDED' && customKnownAt.value) {
        const utcKnownAt = ledgerTimeToUtc(knownAt.value)
        if (utcKnownAt < utcCutoff) throw new Error('知悉截止时间不能早于业务截止时间。')
        body.known_at = utcKnownAt
      }
    } catch (cause) { error.value = errorMessage(cause); return }
    controller = new AbortController()
    const { signal } = controller
    const version = serial, epoch = auth.epoch
    const current = () => version === serial && epoch === auth.epoch && !signal.aborted
    loading.value = true
    try {
      const value = await queryPortfolioClose(body, { signal })
      if (!current()) return
      if (!value || value.view !== body.view || value.base_currency !== body.base_currency || Date.parse(value.cutoff) !== Date.parse(body.cutoff)
        || (body.known_at && Date.parse(value.known_at) !== Date.parse(body.known_at))) {
        error.value = '返回的组合预检与查询条件不一致，请重新查询。'
      } else result.value = value
    } catch (cause) {
      if (current()) error.value = cause instanceof ApiError
        ? `${cause.message}（${cause.code}；请求 ID：${cause.requestId}）`
        : errorMessage(cause)
    } finally {
      if (current()) { controller = undefined; loading.value = false }
    }
  }
  return { cutoff, view, customKnownAt, knownAt, baseCurrency, result, loading, error, query }
}
