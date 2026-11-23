import { onBeforeUnmount, ref, watch } from 'vue'
import { useAuthStore } from '../../auth'
import { ApiError, errorMessage } from '../../../shared/api/client'
import * as api from '../api/consolidated'
import type { ConsolidatedCurrency, ConsolidatedValuationResponse, FxHistoryResponse, FxLatestResponse } from '../types/consolidated'

export function useConsolidated() {
  const auth = useAuthStore()
  const baseCurrency = ref<ConsolidatedCurrency>('CNY')
  const valuation = ref<ConsolidatedValuationResponse | null>(null)
  const fx = ref<FxLatestResponse | null>(null)
  const history = ref<FxHistoryResponse | null>(null)
  const historyOpen = ref(false)
  const valuationBusy = ref(false), fxBusy = ref(false), historyBusy = ref(false)
  const valuationError = ref(''), fxError = ref(''), historyError = ref('')
  const fxCooldownUntil = ref(0)
  const fxCooldownRemaining = ref(0)
  let controller = new AbortController(), revision = 0, historyRevision = 0, valuationRevision = 0, fxRevision = 0, timer: ReturnType<typeof setInterval> | undefined

  function clear() {
    controller.abort()
    controller = new AbortController()
    revision++
    historyRevision++
    valuation.value = null
    fx.value = null
    history.value = null
    historyOpen.value = false
    valuationBusy.value = false
    fxBusy.value = false
    historyBusy.value = false
    valuationError.value = ''
    fxError.value = ''
    historyError.value = ''
    fxCooldownUntil.value = 0
    fxCooldownRemaining.value = 0
    if (timer) clearInterval(timer)
  }
  const onAuthCleared = () => clear()
  window.addEventListener('auth:cleared', onAuthCleared)
  onBeforeUnmount(() => {
    clear()
    window.removeEventListener('auth:cleared', onAuthCleared)
  })

  function isCurrent(version: number, epoch: number, signal: AbortSignal) {
    return version === revision && epoch === auth.epoch && !signal.aborted
  }
  async function refreshValuation() {
    const request = ++valuationRevision, version = revision, epoch = auth.epoch, signal = controller.signal, currency = baseCurrency.value
    const valid = () => request === valuationRevision && isCurrent(version, epoch, signal)
    valuationBusy.value = true
    valuationError.value = ''
    try {
      const value = await api.getConsolidatedValuation(currency, { signal })
      if (valid() && currency === baseCurrency.value) valuation.value = value
    } catch (cause) {
      if (valid()) valuationError.value = errorMessage(cause)
    } finally {
      if (valid()) valuationBusy.value = false
    }
  }
  async function refreshLatestFx() {
    const request = ++fxRevision, version = revision, epoch = auth.epoch, signal = controller.signal
    try {
      const value = await api.getLatestFx({ signal })
      if (request === fxRevision && isCurrent(version, epoch, signal)) fx.value = value
    } catch (cause) {
      if (request === fxRevision && isCurrent(version, epoch, signal)) fxError.value = errorMessage(cause)
    }
  }
  async function selectCurrency(currency: ConsolidatedCurrency) {
    if (currency === baseCurrency.value) return
    controller.abort()
    controller = new AbortController()
    revision++
    historyRevision++
    baseCurrency.value = currency
    valuation.value = null
    history.value = null
    valuationError.value = ''
    historyError.value = ''
    valuationBusy.value = false
    fxBusy.value = false
    historyBusy.value = false
    await Promise.all([refreshValuation(), refreshLatestFx()])
  }
  async function refreshAll() {
    await Promise.all([refreshValuation(), refreshLatestFx()])
  }
  function startCooldown(seconds: number) {
    if (timer) clearInterval(timer)
    fxCooldownUntil.value = Date.now() + seconds * 1000
    const update = () => {
      fxCooldownRemaining.value = Math.max(0, Math.ceil((fxCooldownUntil.value - Date.now()) / 1000))
      if (!fxCooldownRemaining.value && timer) { clearInterval(timer); timer = undefined }
    }
    update()
    timer = setInterval(update, 1000)
  }
  async function fetchLatestFx() {
    if (fxBusy.value || fxCooldownRemaining.value) return
    const version = revision, epoch = auth.epoch, signal = controller.signal
    fxBusy.value = true
    fxError.value = ''
    ++fxRevision
    startCooldown(60)
    try {
      const value = await api.refreshFx({ signal })
      if (!isCurrent(version, epoch, signal)) return
      fx.value = value
      const followups: Promise<unknown>[] = [refreshValuation()]
      if (historyOpen.value) followups.push(loadHistory(history.value?.page ?? 1))
      await Promise.all(followups)
    } catch (cause) {
      if (isCurrent(version, epoch, signal)) {
        fxError.value = errorMessage(cause)
        if (cause instanceof ApiError && cause.status === 429) startCooldown(60)
      }
    } finally {
      if (isCurrent(version, epoch, signal)) fxBusy.value = false
    }
  }
  async function loadHistory(page = 1) {
    const request = ++historyRevision, epoch = auth.epoch, signal = controller.signal
    historyBusy.value = true
    historyError.value = ''
    try {
      const value = await api.getFxHistory(page, { signal })
      if (request === historyRevision && epoch === auth.epoch && !signal.aborted) history.value = value
    } catch (cause) {
      if (request === historyRevision && epoch === auth.epoch && !signal.aborted) historyError.value = errorMessage(cause)
    } finally {
      if (request === historyRevision && epoch === auth.epoch && !signal.aborted) historyBusy.value = false
    }
  }
  async function openHistory(open: boolean) {
    historyOpen.value = open
    if (open && !history.value && !historyBusy.value) await loadHistory()
  }
  watch(() => auth.epoch, () => clear())
  return { baseCurrency, valuation, fx, history, historyOpen, valuationBusy, fxBusy, historyBusy, valuationError, fxError, historyError, fxCooldownRemaining, refreshValuation, refreshAll, selectCurrency, fetchLatestFx, loadHistory, openHistory }
}
