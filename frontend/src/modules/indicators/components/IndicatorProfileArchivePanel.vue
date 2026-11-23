<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useAuthStore } from '../../auth/stores/auth'
import { ApiError } from '../../../shared/api/client'
import { clearProfileDefault, getProfileDefault, getProfileVersion, listProfileVersions, setProfileDefault } from '../api'
import type { IndicatorParameters, IndicatorProfile, ProfileContext, ProfileDefault, ProfileRevisionPage } from '../types'

const props = defineProps<{
  selected?: IndicatorProfile
  timeframe: 'day' | 'm15'
  adjustment: 'raw' | 'qfq' | 'hfq' | 'vendor_unverified'
  market: 'CN' | 'HK' | 'US' | null
  refreshKey: number
  disabled?: boolean
}>()
const emit = defineEmits<{ load: [parameters: IndicatorParameters]; archiveSelection: [selected: boolean]; busy: [value: boolean] }>()
const auth = useAuthStore()
const defaultValue = ref<ProfileDefault | null>(null)
const history = ref<ProfileRevisionPage | null>(null)
const selectedVersion = ref('')
const historyOpen = ref(false)
const message = ref(''), error = ref('')
const defaultStale = ref(false)
const defaultBusy = ref(false), historyBusy = ref(false)
const context = computed<ProfileContext | null>(() => {
  if (!props.market) return null
  const valid = props.timeframe === 'm15'
    ? props.market === 'CN' && props.adjustment === 'vendor_unverified'
    : props.adjustment !== 'vendor_unverified' && !(props.market === 'US' && props.adjustment === 'hfq')
  return valid ? { timeframe: props.timeframe, price_adjustment: props.adjustment, market: props.market } : null
})
const archived = computed(() => history.value?.items.find(item => String(item.profile.version) === selectedVersion.value))
const candidate = computed(() => selectedVersion.value ? archived.value?.profile : props.selected)
const busy = computed(() => defaultBusy.value || historyBusy.value || props.disabled)
watch(() => defaultBusy.value || historyBusy.value, value => emit('busy', value), { flush: 'sync' })
const pinned = computed(() => defaultValue.value?.status === 'PINNED' ? defaultValue.value.pinned : null)
let epoch = 0
const lanes = {
  default: { revision: 0, controller: undefined as AbortController | undefined },
  history: { revision: 0, controller: undefined as AbortController | undefined },
}
function cancel(lane: keyof typeof lanes) {
  lanes[lane].revision++
  lanes[lane].controller?.abort()
  lanes[lane].controller = undefined
  if (lane === 'default') defaultBusy.value = false
  else historyBusy.value = false
}
function clearHistory() {
  cancel('history'); history.value = null; historyOpen.value = false; selectedVersion.value = ''
  emit('archiveSelection', false)
}
function reset() {
  epoch++; cancel('default'); clearHistory()
  defaultValue.value = null; defaultStale.value = false; message.value = ''; error.value = ''
}
function compatible(item: IndicatorProfile) {
  return !!context.value && item.timeframe === props.timeframe && item.price_adjustment === props.adjustment
    && (item.market_scope === 'ALL' || item.market_scope === props.market)
    && item.algorithm_version === (props.timeframe === 'day' ? 'daily-v1' : 'm15-v1')
}
function validate(item: IndicatorProfile) {
  if (!compatible(item)) throw new Error('配置周期、复权、市场或算法版本不兼容，请刷新后选择兼容配置。')
}
function validateDefault(value: ProfileDefault, expected: ProfileContext) {
  if (value.context.timeframe !== expected.timeframe || value.context.price_adjustment !== expected.price_adjustment || value.context.market !== expected.market) {
    throw new Error('默认配置上下文不匹配，请刷新配置。')
  }
}
async function run(lane: keyof typeof lanes, action: (signal: AbortSignal, current: () => boolean) => Promise<void>) {
  if (!auth.authenticated) return
  cancel(lane)
  const state = lanes[lane], currentEpoch = epoch, revision = state.revision
  const request = new AbortController()
  state.controller = request
  const current = () => epoch === currentEpoch && revision === state.revision && !request.signal.aborted && auth.authenticated
  if (lane === 'default') defaultBusy.value = true
  else historyBusy.value = true
  error.value = ''; message.value = ''
  try { await action(request.signal, current) }
  catch (cause) {
    if (!current()) return
    error.value = cause instanceof ApiError ? `${cause.message}（${cause.code}）` : cause instanceof Error ? cause.message : '归档操作失败。'
    if (cause instanceof ApiError && cause.code === 'DEFAULT_VERSION_CONFLICT') {
      defaultStale.value = true
      error.value += ' 请刷新配置后重试；当前参数与名称草稿已保留。'
    }
  } finally {
    if (current()) {
      state.controller = undefined
      if (lane === 'default') defaultBusy.value = false
      else historyBusy.value = false
    }
  }
}
function refreshDefault(load = false) {
  const active = context.value
  if (!active) return
  void run('default', async (signal, current) => {
    const value = await getProfileDefault(active, { signal })
    if (!current()) return
    validateDefault(value, active)
    defaultValue.value = value; defaultStale.value = false
    if (load) {
      if (value.status !== 'PINNED' || !value.pinned) throw new Error('当前市场尚未设置默认配置。')
      validate(value.pinned.profile)
      emit('load', { ...value.pinned.profile.parameters })
      message.value = `已载入默认“${value.pinned.profile.name}” v${value.pinned.profile.version}，点击查询后应用。`
    }
  })
}
function setDefault() {
  const active = context.value, item = candidate.value, value = defaultValue.value
  if (!active || !item || !value || defaultStale.value || busy.value) return
  void run('default', async (signal, current) => {
    validate(item)
    const saved = await setProfileDefault({ ...active, expected_revision: value.revision, profile_id: item.id, profile_version: item.version }, { signal })
    if (!current()) return
    validateDefault(saved, active); defaultValue.value = saved
    message.value = `已固定“${item.name}” v${item.version} 为 ${active.market} 市场默认，当前参数与图表不变。`
  })
}
function clearDefault() {
  const active = context.value, value = defaultValue.value
  if (!active || !value || defaultStale.value || busy.value) return
  void run('default', async (signal, current) => {
    const saved = await clearProfileDefault({ ...active, expected_revision: value.revision }, { signal })
    if (!current()) return
    validateDefault(saved, active); defaultValue.value = saved
    message.value = '已清除当前上下文默认配置，当前参数与图表不变。'
  })
}
function showHistory(page = 1) {
  const item = props.selected
  if (!item || busy.value) return
  selectedVersion.value = ''; emit('archiveSelection', false)
  void run('history', async (signal, current) => {
    const result = await listProfileVersions(item.id, page, 20, { signal })
    if (!current()) return
    history.value = result; historyOpen.value = true
  })
}
function chooseVersion() { message.value = ''; error.value = ''; emit('archiveSelection', !!selectedVersion.value) }
function loadArchive() {
  const item = archived.value
  if (!item || busy.value) return
  void run('history', async (signal, current) => {
    const value = await getProfileVersion(item.profile.id, item.profile.version, { signal })
    if (!current()) return
    if (value.profile.id !== item.profile.id || value.profile.version !== item.profile.version || value.revision_id !== item.revision_id) throw new Error('返回的历史版本与选择不一致，请刷新后重试。')
    validate(value.profile)
    emit('load', { ...value.profile.parameters })
    message.value = `已载入历史“${value.profile.name}” v${value.profile.version}，点击查询后应用。`
  })
}
watch(() => [auth.epoch, auth.authenticated, props.timeframe, props.adjustment, props.market, props.refreshKey], () => {
  reset()
  if (auth.authenticated) refreshDefault()
}, { immediate: true, flush: 'sync' })
watch(() => [props.selected?.id, props.selected?.version], clearHistory, { flush: 'sync' })
onBeforeUnmount(reset)
</script>

<template>
  <section aria-label="默认配置与历史版本" class="archive-panel">
    <h4>固定版本默认配置</h4>
    <p>上下文：{{ market || '未确定市场' }} · {{ timeframe }} · {{ adjustment }}</p>
    <p v-if="!context">请先确定实际市场并选择兼容的周期与复权口径。</p>
    <p v-else-if="pinned">默认：{{ pinned.profile.name }} · v{{ pinned.profile.version }} · {{ pinned.profile.algorithm_version }}（修订 {{ defaultValue?.revision }}）</p>
    <p v-else>{{ defaultValue ? '尚未设置默认配置。' : '默认配置尚未读取。' }}</p>
    <div class="archive-controls">
      <button type="button" :disabled="busy || !context || !pinned || defaultStale" @click="refreshDefault(true)">载入默认</button>
      <button type="button" :disabled="busy || !context || !candidate || !compatible(candidate) || !defaultValue || defaultStale" @click="setDefault">设为此市场默认</button>
      <button type="button" :disabled="busy || !context || !pinned || defaultStale" @click="clearDefault">清除默认</button>
      <button type="button" :disabled="busy || !selected" @click="showHistory()">查看历史版本</button>
    </div>
    <p v-if="candidate">待固定版本：{{ candidate.name }} · v{{ candidate.version }} · {{ candidate.algorithm_version }}</p>
    <div v-if="historyOpen && history" aria-label="历史版本归档">
      <p>仅显示已归档的基线及之后版本，未归档的早期版本不可恢复。历史快照只可载入或固定为默认。</p>
      <label>历史版本
        <select v-model="selectedVersion" aria-label="历史版本" :disabled="busy" @change="chooseVersion">
          <option value="">请选择历史版本</option>
          <option v-for="item in history.items" :key="item.revision_id" :value="String(item.profile.version)">v{{ item.profile.version }} · {{ item.profile.name }} · {{ item.action }} · {{ item.archived_at }}</option>
        </select>
      </label>
      <p v-if="archived">快照算法：{{ archived.profile.algorithm_version }} · MA {{ archived.profile.parameters.ma_period }} · SHA256 {{ archived.snapshot_sha256 }}</p>
      <p v-if="!history.items.length">没有已归档版本。</p>
      <div class="archive-controls">
        <button type="button" :disabled="busy || !archived" @click="loadArchive">载入历史版本</button>
        <button type="button" :disabled="busy || history.page <= 1" @click="showHistory(history.page - 1)">上一页</button>
        <span>第 {{ history.page }} 页 · 共 {{ history.total }} 条</span>
        <button type="button" :disabled="busy || history.page * history.page_size >= history.total" @click="showHistory(history.page + 1)">下一页</button>
      </div>
    </div>
    <p>默认指向固定历史版本，覆盖或删除原配置后不会跟随变化。载入仅填写参数，查询后才计算。</p>
    <p v-if="busy" role="status">正在读取或更新归档…</p>
    <p v-if="message" role="status">{{ message }}</p>
    <p v-if="error" role="alert" class="archive-error">{{ error }}</p>
  </section>
</template>

<style scoped>
.archive-panel { border-top: 1px solid #dce3ed; margin-top: 16px; padding-top: 12px; font-size: 12px; line-height: 1.7; }
h4 { margin: 0 0 8px; font-size: 14px; }
.archive-controls { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin: 10px 0; }
select { display: block; width: 100%; min-width: 0; box-sizing: border-box; padding: 8px; }
button { padding: 8px 12px; border: 1px solid #cbd5e1; border-radius: 6px; background: white; color: #243247; cursor: pointer; }
button:disabled { opacity: .5; cursor: default; }
.archive-error { color: #b4233e; }
</style>
