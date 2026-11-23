import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useAuthStore } from '../../auth'
import { ApiError, errorMessage } from '../../../shared/api/client'
import * as api from '../api/snapshots'
import type { ConsolidatedCurrency } from '../types/consolidated'
import type { FxReferenceResponse, ObservationSnapshot, SnapshotCreate, SnapshotPage } from '../types/snapshots'

export const snapshotStatusLabel = (status: string) => ({ FIRST_SNAPSHOT: '首次快照，暂无区间差额', COMPARABLE: '区间观察差额', INCOMPLETE_VALUATION: '估值不完整，无法比较', LEDGER_REVISED: '账本追溯调整，无法比较', MISSING_FLOW_FX: '缺少历史资金流汇率，无法比较' }[status] || status)

export function useSnapshots() {
  const auth = useAuthStore()
  const baseCurrency = ref<ConsolidatedCurrency>('CNY'), page = ref(1)
  const list = ref<SnapshotPage | null>(null), detail = ref<ObservationSnapshot | null>(null)
  const loading = ref(false), detailBusy = ref(false), saving = ref(false), uncertain = ref(false)
  const error = ref(''), detailError = ref(''), createError = ref('')
  const note = ref(''), confirmation = ref<SnapshotCreate | null>(null)
  const referenceDate = ref(''), archiveBusy = ref(false), archiveError = ref(''), archiveResult = ref<FxReferenceResponse | null>(null), cooldown = ref(0)
  const busy = computed(() => saving.value || uncertain.value || archiveBusy.value)
  let controller = new AbortController(), revision = 0, listRevision = 0, detailRevision = 0
  let requestId = crypto.randomUUID(), cooldownUntil = 0, timer: ReturnType<typeof setInterval> | undefined
  const valid = (version: number, epoch: number, signal: AbortSignal) => version === revision && epoch === auth.epoch && !signal.aborted
  function clear() {
    controller.abort(); controller = new AbortController(); revision++; listRevision++; detailRevision++
    list.value = null; detail.value = null; page.value = 1; baseCurrency.value = 'CNY'
    loading.value = false; detailBusy.value = false; saving.value = false; uncertain.value = false
    error.value = ''; detailError.value = ''; createError.value = ''; note.value = ''; confirmation.value = null
    requestId = crypto.randomUUID(); referenceDate.value = ''; archiveBusy.value = false; archiveError.value = ''; archiveResult.value = null
    cooldown.value = 0; cooldownUntil = 0
    if (timer) clearInterval(timer)
  }
  window.addEventListener('auth:cleared', clear)
  watch(() => auth.epoch, clear)
  onBeforeUnmount(() => { clear(); window.removeEventListener('auth:cleared', clear) })

  async function load() {
    const read = ++listRevision, version = revision, epoch = auth.epoch, signal = controller.signal, currency = baseCurrency.value, selectedPage = page.value
    const current = () => valid(version, epoch, signal) && read === listRevision && currency === baseCurrency.value && selectedPage === page.value
    loading.value = true; error.value = ''
    try { const value = await api.getSnapshots(currency, selectedPage, { signal }); if (current()) list.value = value }
    catch (cause) { if (current()) { list.value = null; error.value = errorMessage(cause) } }
    finally { if (current()) loading.value = false }
  }
  async function selectSnapshot(id: string) {
    if (busy.value) return
    const read = ++detailRevision, version = revision, epoch = auth.epoch, signal = controller.signal, currency = baseCurrency.value
    const current = () => valid(version, epoch, signal) && read === detailRevision && currency === baseCurrency.value
    detail.value = null; detailBusy.value = true; detailError.value = ''
    try {
      const value = await api.getSnapshot(id, { signal })
      if (current()) {
        if (value.base_currency === currency) detail.value = value
        else detailError.value = '该快照不属于当前基准币种。'
      }
    } catch (cause) { if (current()) detailError.value = errorMessage(cause) }
    finally { if (current()) detailBusy.value = false }
  }
  function editNote(value: string) {
    if (busy.value || value === note.value) return
    note.value = value; confirmation.value = null; requestId = crypto.randomUUID(); createError.value = ''
  }
  async function selectCurrency(currency: ConsolidatedCurrency) {
    if (busy.value || currency === baseCurrency.value) return
    controller.abort(); controller = new AbortController(); revision++; detailRevision++
    baseCurrency.value = currency; page.value = 1; list.value = null; detail.value = null; detailBusy.value = false; detailError.value = ''
    confirmation.value = null; requestId = crypto.randomUUID(); createError.value = ''
    await load()
  }
  async function changePage(value: number) {
    if (busy.value || value < 1) return
    page.value = value; list.value = null; await load()
  }
  function preview() {
    if (busy.value) return
    createError.value = ''
    if (note.value.length > 300) { createError.value = '备注最多300字。'; return }
    confirmation.value = { request_id: requestId, base_currency: baseCurrency.value, note: note.value }
  }
  function cancelPreview() { if (!busy.value) confirmation.value = null }
  async function confirmCreate() {
    if (saving.value || archiveBusy.value || !confirmation.value) return
    const body = { ...confirmation.value }, version = revision, epoch = auth.epoch, signal = controller.signal
    saving.value = true; createError.value = ''; ++detailRevision; detailBusy.value = false
    let created: ObservationSnapshot
    try {
      created = await api.createSnapshot(body, { signal })
    } catch (cause) {
      if (valid(version, epoch, signal)) {
        // 网络、服务端或冲突结果不能确定是否落库，冻结载荷并复用 UUID。
        uncertain.value = !(cause instanceof ApiError && cause.status >= 400 && cause.status < 500 && cause.status !== 409 && cause.status !== 408)
        createError.value = errorMessage(cause)
        saving.value = false
      }
      return
    }
    if (!valid(version, epoch, signal)) return
    detail.value = created; detailError.value = ''; uncertain.value = false; confirmation.value = null
    note.value = ''; requestId = crypto.randomUUID(); page.value = 1
    await load()
    if (valid(version, epoch, signal)) saving.value = false
  }
  async function archiveReference() {
    if (busy.value || cooldown.value) return
    const date = referenceDate.value
    if (!/^\d{4}-\d{2}-\d{2}$/.test(date) || !Number.isFinite(Date.parse(`${date}T00:00:00Z`)) || new Date(`${date}T00:00:00Z`).toISOString().slice(0, 10) !== date || date < '1999-01-04' || date > new Date().toISOString().slice(0, 10)) {
      archiveError.value = '请输入1999-01-04至当前 UTC 日期之间的有效日期。'; return
    }
    const version = revision, epoch = auth.epoch, signal = controller.signal
    archiveBusy.value = true; archiveError.value = ''; archiveResult.value = null
    cooldownUntil = Date.now() + 60000
    const tick = () => { cooldown.value = Math.max(0, Math.ceil((cooldownUntil - Date.now()) / 1000)); if (!cooldown.value && timer) { clearInterval(timer); timer = undefined } }
    tick(); if (timer) clearInterval(timer); timer = setInterval(tick, 1000)
    try { const value = await api.archiveFxReference(date, { signal }); if (valid(version, epoch, signal)) archiveResult.value = value }
    catch (cause) { if (valid(version, epoch, signal)) archiveError.value = errorMessage(cause) }
    finally { if (valid(version, epoch, signal)) archiveBusy.value = false }
  }
  return { baseCurrency, page, list, detail, loading, detailBusy, saving, uncertain, busy, error, detailError, createError, note, confirmation, referenceDate, archiveBusy, archiveError, archiveResult, cooldown, load, selectSnapshot, editNote, selectCurrency, changePage, preview, cancelPreview, confirmCreate, archiveReference }
}
