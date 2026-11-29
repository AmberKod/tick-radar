import { onBeforeUnmount, ref, watch, type Ref } from 'vue'
import * as api from '../api'
import { errorMessage } from '../../../shared/api/client'
import type { SparklineItem } from '../types'

// 收盘序列一天只变一次，页面停留期间每 5 分钟同步一次即可。
const REFRESH_INTERVAL_MS = 300_000
const DEBOUNCE_MS = 250

/**
 * 批量拉取看板成员的近 N 日收盘走势。
 * - 只在已登录且成员变化时请求，最多 20 只（后端上限）；
 * - 单只失败由后端按标的返回 error，不影响其他行；
 * - 组件卸载、成员切换或请求取消时丢弃迟到响应。
 */
export function useSparklines(symbols: Ref<string[]>, enabled: Ref<boolean>, points = 20) {
  const items = ref<Record<string, SparklineItem>>({})
  const error = ref('')
  const loading = ref(false)
  let controller: AbortController | undefined
  let debounce: ReturnType<typeof setTimeout> | undefined
  let revision = 0
  let stopped = false

  async function load() {
    if (!enabled.value) {
      items.value = {}
      return
    }
    const wanted = [...new Set(symbols.value.filter(Boolean))].slice(0, 20)
    if (!wanted.length) {
      items.value = {}
      return
    }
    const request = api as unknown as {
      getSparklines?: (list: string[], size: number, options?: { signal?: AbortSignal }) => Promise<{ items: SparklineItem[] }>
    }
    // 单元测试会以显式函数清单替换 api 模块，缺失能力时静默跳过。
    if (typeof request.getSparklines !== 'function') return
    const version = ++revision
    controller?.abort()
    const current = new AbortController()
    controller = current
    loading.value = true
    error.value = ''
    try {
      const result = await request.getSparklines(wanted, points, { signal: current.signal })
      if (stopped || version !== revision || current.signal.aborted) return
      const next: Record<string, SparklineItem> = {}
      for (const item of result.items) next[item.symbol] = item
      items.value = next
    } catch (cause) {
      if (!stopped && version === revision && !current.signal.aborted) error.value = errorMessage(cause)
    } finally {
      if (!stopped && version === revision) loading.value = false
    }
  }

  function schedule() {
    clearTimeout(debounce)
    debounce = setTimeout(() => void load(), DEBOUNCE_MS)
  }

  watch(
    [() => symbols.value.join(','), enabled],
    () => {
      if (!enabled.value) {
        items.value = {}
        error.value = ''
        return
      }
      schedule()
    },
    { immediate: true },
  )

  const timer = setInterval(() => {
    if (enabled.value) void load()
  }, REFRESH_INTERVAL_MS)

  onBeforeUnmount(() => {
    stopped = true
    clearTimeout(debounce)
    clearInterval(timer)
    controller?.abort()
  })

  return { items, error, loading, reload: load }
}
