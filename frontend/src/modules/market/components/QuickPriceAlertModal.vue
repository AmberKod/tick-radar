<script setup lang="ts">
import { ref, watch } from 'vue'
import { NAlert, NButton } from 'naive-ui'
import { createRule } from '../../alerts/api'
import { rulePayload } from '../../alerts/composables/ruleDraft'
import { searchSecurities } from '../../securities/api'
import { errorMessage } from '../../../shared/api/client'

const props = defineProps<{
  show: boolean
  symbol: string
  suggestedPrice: string
  referenceClose: string | null
}>()
const emit = defineEmits<{
  (e: 'update:show', value: boolean): void
  (e: 'created', message: string): void
}>()

const ruleType = ref<'PRICE_CROSS_UP' | 'PRICE_CROSS_DOWN'>('PRICE_CROSS_UP')
const threshold = ref('')
const resetThreshold = ref('')
const name = ref('')
const enabled = ref(true)
const busy = ref(false)
const error = ref('')

function formatPrice(val: number) {
  return val.toFixed(4).replace(/\.?0+$/, '')
}

function recalcReset(type: 'PRICE_CROSS_UP' | 'PRICE_CROSS_DOWN', targetStr: string) {
  const num = Number(targetStr)
  if (!Number.isFinite(num) || num <= 0) return ''
  // 默认 0.5% 滞回区间，防止价格在边界来回抖动反复触发。
  return formatPrice(type === 'PRICE_CROSS_UP' ? num * 0.995 : num * 1.005)
}

watch(
  () => [props.show, props.symbol, props.suggestedPrice, props.referenceClose] as const,
  ([open, sym, price, refClose]) => {
    if (!open) return
    error.value = ''
    const targetNum = Number(price)
    const refNum = Number(refClose)
    const direction: 'PRICE_CROSS_UP' | 'PRICE_CROSS_DOWN' =
      Number.isFinite(targetNum) && Number.isFinite(refNum) && targetNum < refNum
        ? 'PRICE_CROSS_DOWN'
        : 'PRICE_CROSS_UP'
    ruleType.value = direction
    threshold.value = price
    resetThreshold.value = recalcReset(direction, price)
    name.value = `${sym} ${direction === 'PRICE_CROSS_UP' ? '突破' : '跌破'} ${price}`
    enabled.value = true
  },
  { immediate: true },
)

watch(ruleType, type => {
  if (!props.show) return
  resetThreshold.value = recalcReset(type, threshold.value)
  name.value = `${props.symbol} ${type === 'PRICE_CROSS_UP' ? '突破' : '跌破'} ${threshold.value}`
})

async function submit() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    const page = await searchSecurities(props.symbol, '', 1, undefined, 'EQUITY')
    const matched = page.items.find(item => item.symbol === props.symbol)
    if (!matched) {
      error.value = `证券主数据中未找到 ${props.symbol}，请先在「自选股」或「证券主数据」登记该标的后再建预警。`
      return
    }
    const payload = rulePayload({
      name: name.value,
      security_id: matched.id,
      account_id: null,
      rule_type: ruleType.value,
      mode: 'OBSERVATION',
      threshold: threshold.value,
      reset_threshold: resetThreshold.value,
      cooldown_seconds: 300,
      max_triggers_per_day: 0,
      once: false,
      enabled: enabled.value,
    })
    await createRule(payload)
    emit('created', `已为 ${props.symbol} 创建${ruleType.value === 'PRICE_CROSS_UP' ? '上穿' : '下穿'} ${payload.threshold} 观察预警`)
    emit('update:show', false)
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div v-if="show" class="qa-backdrop" role="dialog" aria-modal="true" :aria-label="`快速价格预警 · ${symbol}`" @click.self="emit('update:show', false)">
    <div class="qa-card">
      <header class="qa-head">
        <h3>快速价格预警 · {{ symbol }}</h3>
        <button type="button" class="qa-close" aria-label="关闭弹窗" @click="emit('update:show', false)">×</button>
      </header>
      <form class="qa-form" data-testid="quick-alert-modal" @submit.prevent="submit">
        <NAlert v-if="error" type="error" style="margin-bottom: 10px">{{ error }}</NAlert>
        <label>
          <span>触发方向</span>
          <select v-model="ruleType" aria-label="触发方向">
            <option value="PRICE_CROSS_UP">价格上穿（突破目标价）</option>
            <option value="PRICE_CROSS_DOWN">价格下穿（跌破目标价）</option>
          </select>
        </label>
        <div class="qa-row">
          <label>
            <span>触发阈值</span>
            <input v-model="threshold" inputmode="decimal" aria-label="触发阈值" required />
          </label>
          <label>
            <span>滞回重置阈值</span>
            <input v-model="resetThreshold" inputmode="decimal" aria-label="滞回重置阈值" required />
          </label>
        </div>
        <label>
          <span>规则名称</span>
          <input v-model="name" maxlength="80" aria-label="规则名称" required />
        </label>
        <label class="qa-check">
          <input v-model="enabled" type="checkbox" aria-label="立即启用观察预警" />
          <span>立即启用（观察模式，5 分钟冷却）</span>
        </label>
        <p class="qa-hint">默认预填 0.5% 滞回区间防边界反复触发；可随时在「预警与通知」页修改。</p>
        <div class="qa-actions">
          <NButton @click="emit('update:show', false)">取消</NButton>
          <NButton type="primary" attr-type="submit" :loading="busy" data-testid="quick-alert-submit">创建观察预警</NButton>
        </div>
      </form>
    </div>
  </div>
</template>

<style scoped>
.qa-backdrop { position: fixed; inset: 0; z-index: 1200; background: rgba(15, 23, 42, 0.42); display: grid; place-items: center; padding: 16px; }
.qa-card { width: min(460px, 94vw); background: #fff; border-radius: 12px; border: 1px solid #e2e8f0; box-shadow: 0 20px 50px rgba(15, 23, 42, 0.22); padding: 18px 20px; }
.qa-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 14px; }
.qa-head h3 { margin: 0; font-size: 16px; color: #0f172a; }
.qa-close { border: 0; background: transparent; font-size: 20px; line-height: 1; color: #64748b; cursor: pointer; padding: 2px 6px; }
.qa-form { display: grid; gap: 12px; }
.qa-form label { display: grid; gap: 5px; font-size: 13px; color: #334155; }
.qa-form input, .qa-form select { padding: 8px 10px; border: 1px solid #cbd5e1; border-radius: 6px; font-size: 13px; }
.qa-row { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.qa-check { display: flex !important; align-items: center; gap: 8px; }
.qa-hint { margin: 0; font-size: 12px; color: #64748b; }
.qa-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 4px; }
</style>
