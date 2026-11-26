<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { NAlert, NButton, NInput, NPagination } from 'naive-ui'
import { searchSecurities } from '../api'
import type { SecurityDTO } from '../types'
import { useAuthStore } from '../../auth/stores/auth'
import { errorMessage } from '../../../shared/api/client'
const props = defineProps<{ disabled?: boolean }>()
const emit = defineEmits<{ select: [security: SecurityDTO] }>()
const auth = useAuthStore()
const q = ref(''), items = ref<SecurityDTO[]>([]), error = ref(''), loading = ref(false), searched = ref(false), page = ref(1), total = ref(0)
let revision = 0
let controller: AbortController | undefined
function isEquity(security: SecurityDTO) {
  // 已提交生成类型尚无0015字段；按运行时响应核对，不假定缺失字段为EQUITY。
  const assetClass = (security as SecurityDTO & { asset_class?: unknown }).asset_class
  return assetClass === 'EQUITY' && ['CN', 'HK', 'US'].includes(security.market) && !security.symbol.startsWith('CX:')
}
function canSelect(security: SecurityDTO) {
  return auth.authenticated && !props.disabled && security.status === 'ACTIVE' && isEquity(security)
}
function select(security: SecurityDTO) {
  if (canSelect(security)) emit('select', security)
}
async function search(reset = false) {
  if (!auth.authenticated || props.disabled) return
  if (reset) page.value = 1
  const version = ++revision
  controller?.abort(); controller = new AbortController(); loading.value = true; error.value = ''; searched.value = true
  try { const result = await searchSecurities(q.value, '', page.value, { signal: controller.signal }, 'EQUITY'); if (version === revision) { items.value = result.items; total.value = result.total } }
  catch (cause) { if (version === revision) { items.value = []; total.value = 0; error.value = errorMessage(cause) } }
  finally { if (version === revision) loading.value = false }
}
function clear() {
  revision++
  controller?.abort()
  controller = undefined
  q.value = ''; items.value = []; error.value = ''; loading.value = false; searched.value = false; page.value = 1; total.value = 0
}
watch(() => auth.epoch, clear, { flush: 'sync' })
onBeforeUnmount(() => { revision++; controller?.abort() })
</script>
<template>
  <div class="security-search">
    <p class="muted">仅股票域（EQUITY）：用于股票自选、组合与规则；不支持币股或资产类别未知的标的。</p>
    <form class="toolbar" @submit.prevent="search(true)"><NInput v-model:value="q" placeholder="搜索股票域证券代码或名称" aria-label="搜索股票主数据" /><NButton attr-type="submit" :loading="loading" :disabled="loading || disabled">搜索</NButton></form>
    <NAlert v-if="error" type="error">{{ error }}</NAlert>
    <p v-else-if="searched && !loading && !items.length" class="muted">没有匹配的股票域证券，请先在证券主数据中手工录入。</p>
    <div v-for="security in items" :key="security.id" class="search-result"><div><strong>{{ security.symbol }}</strong> {{ security.name }}<small>{{ security.exchange }} · {{ security.currency }}<span v-if="!isEquity(security)"> · 非股票域或资产类别未知，不可添加</span></small></div><NButton size="small" :disabled="!canSelect(security)" @click="select(security)">添加</NButton></div>
    <NPagination v-if="total > 20" v-model:page="page" :item-count="total" :page-size="20" :disabled="loading || disabled" @update:page="search()" />
  </div>
</template>
