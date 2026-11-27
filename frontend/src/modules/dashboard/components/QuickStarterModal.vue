<script setup lang="ts">
import { computed, ref } from 'vue'
import { NAlert, NButton, NCheckbox, NInput, NModal } from 'naive-ui'
import { errorMessage } from '../../../shared/api/client'
import {
  STARTER_STOCKS,
  addStarterWatchlistItem,
  createStarterGroup,
  registerStarterSecurity,
  type StarterSecurity,
} from '../api'

const props = defineProps<{ show: boolean }>()
const emit = defineEmits<{ 'update:show': [value: boolean]; completed: [] }>()

const groupName = ref('核心观察')
const selectedSymbols = ref<string[]>(STARTER_STOCKS.map(item => item.symbol))
const busy = ref(false)
const error = ref('')
const progress = ref('')
const results = ref<{ symbol: string; ok: boolean; detail: string }[]>([])

const canSubmit = computed(() => !busy.value && groupName.value.trim().length > 0 && selectedSymbols.value.length > 0)

function toggle(symbol: string, checked: boolean) {
  selectedSymbols.value = checked
    ? [...new Set([...selectedSymbols.value, symbol])]
    : selectedSymbols.value.filter(item => item !== symbol)
}

async function runSetup() {
  if (!canSubmit.value) return
  busy.value = true
  error.value = ''
  results.value = []
  try {
    progress.value = '正在创建自选分组…'
    const group = await createStarterGroup(groupName.value.trim())
    const chosen: StarterSecurity[] = STARTER_STOCKS.filter(item => selectedSymbols.value.includes(item.symbol))
    let succeeded = 0
    for (const item of chosen) {
      progress.value = `正在登记并加入 ${item.symbol}（${item.name}）…`
      try {
        const security = await registerStarterSecurity(item)
        await addStarterWatchlistItem(group.id, security.id)
        succeeded++
        results.value.push({ symbol: item.symbol, ok: true, detail: '已加入自选' })
      } catch (cause) {
        results.value.push({ symbol: item.symbol, ok: false, detail: errorMessage(cause) })
      }
    }
    progress.value = `初始化完成：成功加入 ${succeeded} / ${chosen.length} 只标的。`
    if (succeeded > 0) {
      emit('completed')
      emit('update:show', false)
    } else {
      error.value = '所选标的未能成功加入，请检查网络连接后重试。'
    }
  } catch (cause) {
    error.value = `初始化失败：${errorMessage(cause)}`
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <NModal
    :show="props.show"
    preset="card"
    title="快速初始化自选观察清单"
    class="editor-modal starter-modal"
    @update:show="value => { if (!busy) emit('update:show', value) }"
  >
    <div class="starter-body" data-testid="starter-modal">
      <p class="starter-desc">
        由你显式确认后创建自选分组，并调用真实公开行情接口补全名称、登记到主数据与自选列表（不自动启用任何预警规则）。
      </p>
      <label class="starter-field">
        <span>分组名称</span>
        <NInput v-model:value="groupName" :disabled="busy" placeholder="例如：核心观察" maxlength="40" />
      </label>
      <div class="starter-list">
        <div class="starter-list-head">
          <span>勾选要加入的标的（{{ selectedSymbols.length }} / {{ STARTER_STOCKS.length }}）</span>
        </div>
        <label v-for="item in STARTER_STOCKS" :key="item.symbol" class="starter-row">
          <NCheckbox
            :checked="selectedSymbols.includes(item.symbol)"
            :disabled="busy"
            @update:checked="value => toggle(item.symbol, value)"
          />
          <div class="starter-meta">
            <strong>{{ item.symbol }} · {{ item.name }}</strong>
            <small>{{ item.exchange }} · {{ item.security_type }} · {{ item.note }}</small>
          </div>
        </label>
      </div>
      <p v-if="progress" class="starter-progress">{{ progress }}</p>
      <NAlert v-if="error" type="error">{{ error }}</NAlert>
      <ul v-if="results.length" class="starter-results">
        <li v-for="row in results" :key="row.symbol" :class="row.ok ? 'ok' : 'fail'">
          <span>{{ row.symbol }}</span>
          <small>{{ row.detail }}</small>
        </li>
      </ul>
      <div class="starter-actions">
        <NButton :disabled="busy" @click="emit('update:show', false)">取消</NButton>
        <NButton type="primary" :loading="busy" :disabled="!canSubmit" data-testid="starter-confirm" @click="runSetup">
          确认初始化自选
        </NButton>
      </div>
    </div>
  </NModal>
</template>

<style scoped>
.starter-body { display: grid; gap: 14px; }
.starter-desc { font-size: 12px; line-height: 1.7; color: var(--tr-text-secondary); margin: 0; }
.starter-field { display: grid; gap: 6px; font-size: 12px; font-weight: 600; color: var(--tr-text-secondary); }
.starter-list { border: 1px solid var(--tr-border); border-radius: 10px; overflow: hidden; }
.starter-list-head { padding: 9px 12px; background: var(--tr-surface-soft); font-size: 12px; font-weight: 600; color: var(--tr-text-secondary); border-bottom: 1px solid var(--tr-border); }
.starter-row { display: flex; align-items: center; gap: 10px; padding: 10px 12px; border-top: 1px solid #f0f4f9; cursor: pointer; }
.starter-row:first-of-type { border-top: 0; }
.starter-row:hover { background: #fafcff; }
.starter-meta { display: grid; gap: 2px; min-width: 0; }
.starter-meta strong { font-size: 13px; color: var(--tr-text); }
.starter-meta small { font-size: 11px; color: var(--tr-text-muted); }
.starter-progress { font-size: 12px; color: var(--tr-brand); margin: 0; }
.starter-results { list-style: none; padding: 0; margin: 0; display: grid; gap: 4px; font-size: 12px; }
.starter-results li { display: flex; justify-content: space-between; gap: 8px; padding: 4px 8px; border-radius: 6px; background: var(--tr-surface-soft); }
.starter-results li.ok small { color: var(--tr-down); }
.starter-results li.fail small { color: var(--tr-up); }
.starter-actions { display: flex; justify-content: flex-end; gap: 10px; margin-top: 4px; }
</style>
