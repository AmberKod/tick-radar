<script setup lang="ts">
/** 仅用于预警编辑器的已登记 CX 股票永续选择器。
 *
 * 与股票默认 SecuritySearch（固定 EQUITY）完全分离，不把 CX 暴露给股票自选或组合账本；
 * 仅允许选择已启用的 STOCK_PERP，代币化现货（TOKEN_SPOT）端点未实测、显式禁选。
 */
import { onBeforeUnmount, ref, watch } from 'vue'
import { useAuthStore } from '../../auth'
import { errorMessage } from '../../../shared/api/client'
import { getExchangeSecurities, isExchangeSecurity, type ExchangeSecurity } from '../../exchange_quotes/registry'

const props = defineProps<{ disabled?: boolean }>()
const emit = defineEmits<{ select: [security: ExchangeSecurity] }>()
const auth = useAuthStore()
const q = ref('')
const items = ref<ExchangeSecurity[]>([])
const error = ref('')
const loading = ref(false)
const searched = ref(false)
const page = ref(1)
const total = ref(0)
let revision = 0
let controller: AbortController | undefined

function selectable(row: ExchangeSecurity): boolean {
  return auth.authenticated && !props.disabled && isExchangeSecurity(row) && row.status === 'ACTIVE' && row.security_type === 'STOCK_PERP'
}
function pick(row: ExchangeSecurity) {
  if (selectable(row)) emit('select', row)
}
async function search(reset = false) {
  if (!auth.authenticated || props.disabled) return
  if (reset) page.value = 1
  const version = ++revision
  const epoch = auth.epoch
  controller?.abort()
  controller = new AbortController()
  loading.value = true
  error.value = ''
  searched.value = true
  try {
    const result = await getExchangeSecurities(q.value.trim(), page.value, { signal: controller.signal })
    if (version !== revision || !auth.authenticated || epoch !== auth.epoch) return
    items.value = result.items.filter(row => isExchangeSecurity(row))
    total.value = result.total
  } catch (cause) {
    if (version === revision && auth.authenticated && epoch === auth.epoch) {
      items.value = []
      total.value = 0
      error.value = errorMessage(cause)
    }
  } finally {
    if (version === revision && epoch === auth.epoch) loading.value = false
  }
}
function clear() {
  revision++
  controller?.abort()
  controller = undefined
  q.value = ''
  items.value = []
  error.value = ''
  loading.value = false
  searched.value = false
  page.value = 1
  total.value = 0
}
watch(() => auth.epoch, clear, { flush: 'sync' })
onBeforeUnmount(() => { revision++; controller?.abort() })
</script>

<template>
  <div class="cx-alert-search" data-testid="cx-alert-search">
    <p class="muted">仅已登记的币股股票永续（EXCHANGE_DERIVATIVE）：7×24 观察级，仅支持价格上穿/下穿；代币化现货端点未实测，不可建规则。</p>
    <form class="toolbar" @submit.prevent="search(true)">
      <input v-model="q" placeholder="搜索已登记的币股代码或名称" aria-label="搜索已登记币股" :disabled="loading || disabled">
      <button type="submit" :disabled="loading || disabled">搜索币股</button>
    </form>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="searched && !loading && !items.length" class="muted">没有匹配的已登记币股，请先在「币股观察」显式登记。</p>
    <div v-for="security in items" :key="security.id" class="search-result" :data-cx-symbol="security.symbol">
      <div>
        <strong>{{ security.symbol }}</strong> {{ security.name }}
        <small>{{ security.exchange }} · USD（USDT 结算）<span v-if="security.security_type !== 'STOCK_PERP'"> · 代币化现货端点未实测，不可建规则</span><span v-else-if="security.status !== 'ACTIVE'"> · 已停用</span></small>
      </div>
      <button type="button" :disabled="!selectable(security)" @click="pick(security)">选择</button>
    </div>
    <div v-if="total > 20" class="toolbar">
      <button type="button" :disabled="loading || disabled || page <= 1" @click="page -= 1; search()">上一页</button>
      <span>第 {{ page }} 页 / 共 {{ Math.ceil(total / 20) }} 页</span>
      <button type="button" :disabled="loading || disabled || page * 20 >= total" @click="page += 1; search()">下一页</button>
    </div>
  </div>
</template>
