import { onBeforeUnmount, ref, watch } from 'vue'
import { useAuthStore } from '../../auth'
import { ApiError } from '../../../shared/api/client'
import { queryClosePreview } from '../api/closePreview'
import type { ClosePreviewExchange, ClosePreviewRequest, ClosePreviewResponse } from '../types/closePreview'

export const beijingToday = () => new Date(Date.now() + 8 * 3600_000).toISOString().slice(0, 10)

function buildRequest(rawSymbol: string, exchange: ClosePreviewExchange | '', date: string): ClosePreviewRequest {
  const symbol = rawSymbol.trim().toUpperCase()
  if (!/^(?:CN:[0-9]{6}|HK:0[0-9]{4}|US:[A-Z][A-Z0-9]*(?:[.-][A-Z0-9]+)*)$/.test(symbol) || (symbol.startsWith('US:') && symbol.length > 23)) {
    throw new Error('请输入标准证券代码，如 CN:600519、HK:00700 或 US:AAPL。')
  }
  if (symbol.startsWith('US:') && exchange !== 'NASDAQ' && exchange !== 'NYSE' && exchange !== 'AMEX') {
    throw new Error('查询美股时请选择 NASDAQ、NYSE 或 AMEX。')
  }
  const parsed = new Date(`${date}T00:00:00Z`)
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date) || date < '1900-01-01' || !Number.isFinite(parsed.getTime()) || parsed.toISOString().slice(0, 10) !== date) {
    throw new Error('请输入 1900 年起的有效日期。')
  }
  if (date > beijingToday()) throw new Error('估值日期不能晚于北京时间今天。')
  return { symbol, valuation_date: date, ...(exchange ? { exchange } : {}) }
}

export function useClosePreview() {
  const auth = useAuthStore()
  const symbol = ref('')
  const exchange = ref<ClosePreviewExchange | ''>('')
  const valuationDate = ref(beijingToday())
  const result = ref<ClosePreviewResponse | null>(null)
  const loading = ref(false)
  const error = ref('')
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
    symbol.value = ''
    exchange.value = ''
    valuationDate.value = ''
  }

  watch([symbol, exchange, valuationDate], invalidate, { flush: 'sync' })
  watch(() => auth.epoch, clear, { flush: 'sync' })
  window.addEventListener('auth:cleared', clear)
  onBeforeUnmount(() => {
    window.removeEventListener('auth:cleared', clear)
    clear()
  })

  async function query() {
    if (loading.value) return
    invalidate()
    if (!auth.authenticated) {
      error.value = '请先验证访问身份后查询日终预检。'
      return
    }
    let body: ClosePreviewRequest
    try {
      body = buildRequest(symbol.value, exchange.value, valuationDate.value)
    } catch (cause) {
      error.value = cause instanceof Error ? cause.message : '请检查证券代码和估值日期。'
      return
    }

    controller = new AbortController()
    const { signal } = controller
    const version = serial
    const epoch = auth.epoch
    const current = () => version === serial && epoch === auth.epoch && !signal.aborted
    loading.value = true
    try {
      const value = await queryClosePreview(body, { signal })
      if (!current()) return
      if (!value || value.symbol !== body.symbol || value.valuation_date !== body.valuation_date || (body.exchange && value.exchange !== body.exchange)) {
        error.value = '返回的日终预检与查询条件不一致，请重新查询。'
        return
      }
      result.value = value
    } catch (cause) {
      if (current()) error.value = cause instanceof ApiError
        ? `${cause.message}（${cause.code}；请求 ID：${cause.requestId}）`
        : '日终预检查询失败，请重试。'
    } finally {
      if (current()) {
        controller = undefined
        loading.value = false
      }
    }
  }

  return { symbol, exchange, valuationDate, result, loading, error, query }
}
