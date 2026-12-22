<script setup lang="ts">
import { computed, inject, onBeforeUnmount, onMounted, ref } from 'vue'
import { routerKey } from 'vue-router'
import {
  channelTypeLabels,
  isPushChannel,
  listNotificationChannels,
  type NotificationChannelItem,
} from '../api/channels'

const props = withDefaults(
  defineProps<{
    modelValue: string[] | null | undefined
    /** rule: 支持「跟随默认 / 仅站内 / 指定渠道」三模式；direct: 直接多选渠道实例 */
    mode?: 'rule' | 'direct'
    disabled?: boolean
  }>(),
  { mode: 'rule', disabled: false },
)

const emit = defineEmits<{
  'update:modelValue': [value: string[] | null]
}>()

const channels = ref<NotificationChannelItem[]>([])
const loading = ref(false)
const router = inject(routerKey, null)
let controller: AbortController | undefined

function goManage(event: MouseEvent) {
  if (!router) return
  event.preventDefault()
  void router.push('/notification-channels')
}

const routeMode = computed<'default' | 'in_app_only' | 'custom'>(() => {
  if (props.mode === 'direct') return 'custom'
  if (props.modelValue == null) return 'default'
  if (props.modelValue.length === 0) return 'in_app_only'
  return 'custom'
})

const selectedIds = computed<string[]>(() => (Array.isArray(props.modelValue) ? props.modelValue : []))

function setRouteMode(next: 'default' | 'in_app_only' | 'custom') {
  if (next === 'default') {
    emit('update:modelValue', null)
  } else if (next === 'in_app_only') {
    emit('update:modelValue', [])
  } else {
    const defaults = channels.value.filter(item => item.enabled).map(item => item.id)
    emit('update:modelValue', selectedIds.value.length ? [...selectedIds.value] : defaults.slice(0, 1))
  }
}

function toggleChannel(id: string) {
  const current = selectedIds.value
  const next = current.includes(id) ? current.filter(item => item !== id) : [...current, id]
  emit('update:modelValue', next)
}

async function load() {
  controller?.abort()
  const request = new AbortController()
  controller = request
  loading.value = true
  try {
    const res = await listNotificationChannels({ signal: request.signal })
    if (!request.signal.aborted) channels.value = res.items.filter(isPushChannel)
  } catch {
    // 渠道列表暂不可用时不阻塞规则表单保存（可走默认渠道）
  } finally {
    if (!request.signal.aborted) loading.value = false
  }
}

onMounted(() => { void load() })
onBeforeUnmount(() => { controller?.abort() })
</script>

<template>
  <div class="channel-selector" data-testid="channel-selector">
    <div class="cs-head">
      <strong>通知渠道路由</strong>
      <a href="/notification-channels" class="cs-manage-link" @click="goManage">管理通知渠道 →</a>
    </div>

    <div v-if="mode === 'rule'" class="cs-modes" role="radiogroup" aria-label="通知渠道路由模式">
      <label class="cs-radio">
        <input type="radio" :disabled="disabled" :checked="routeMode === 'default'" @change="setRouteMode('default')">
        <span>跟随默认渠道（站内 + 默认外部渠道）</span>
      </label>
      <label class="cs-radio">
        <input type="radio" :disabled="disabled" :checked="routeMode === 'in_app_only'" @change="setRouteMode('in_app_only')">
        <span>仅站内通知</span>
      </label>
      <label class="cs-radio">
        <input type="radio" :disabled="disabled" :checked="routeMode === 'custom'" @change="setRouteMode('custom')">
        <span>指定外部渠道（多选）</span>
      </label>
    </div>

    <div v-if="routeMode === 'custom'" class="cs-list">
      <p v-if="loading" class="cs-muted">正在加载已配置的通知渠道…</p>
      <p v-else-if="!channels.length" class="cs-muted">
        尚未添加任何通知渠道，请先前往 <a href="/notification-channels" class="cs-manage-link" @click="goManage">通知渠道页</a> 新增飞书、邮箱或 Telegram 渠道。
      </p>
      <label
        v-for="item in channels"
        v-else
        :key="item.id"
        class="cs-item"
        :class="{ inactive: !item.enabled }"
      >
        <input
          type="checkbox"
          :disabled="disabled || !item.enabled"
          :checked="selectedIds.includes(item.id)"
          :data-testid="`channel-opt-${item.id}`"
          @change="toggleChannel(item.id)"
        >
        <span class="cs-name">{{ item.name }}</span>
        <span class="cs-tag">{{ channelTypeLabels[item.channel_type] }}</span>
        <span v-if="!item.enabled" class="cs-off">已停用</span>
      </label>
    </div>
  </div>
</template>

<style scoped>
.channel-selector { padding: 10px 12px; border: 1px solid #dce5f2; border-radius: 8px; background: #f8fafd; display: grid; gap: 8px; }
.cs-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; font-size: 13px; color: #0f172a; }
.cs-manage-link { font-size: 12px; color: #2563eb; text-decoration: none; }
.cs-manage-link:hover { text-decoration: underline; }
.cs-modes { display: flex; flex-wrap: wrap; gap: 12px; }
.cs-radio, .cs-item { display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; color: #334155; cursor: pointer; }
.cs-radio input, .cs-item input { width: auto; margin: 0; }
.cs-list { display: flex; flex-wrap: wrap; gap: 8px 14px; padding-top: 4px; border-top: 1px dashed #cbd5e1; }
.cs-item.inactive { opacity: 0.55; }
.cs-name { font-weight: 600; color: #0f172a; }
.cs-tag { font-size: 11px; padding: 1px 6px; border-radius: 999px; background: #e0e7ff; color: #3730a3; }
.cs-off { font-size: 11px; color: #94a3b8; }
.cs-muted { margin: 0; font-size: 12px; color: #64748b; }
</style>
