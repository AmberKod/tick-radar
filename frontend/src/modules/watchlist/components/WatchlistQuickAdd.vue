<script setup lang="ts">
/** 自选页按代码一键登记并加入当前分组。
 *
 * 仅覆盖股票域（CN/HK/US），拒绝 CX 币股（引导至独立币股观察页）；
 * 沪深京与港股按代码前缀预选交易所（可核对），美股不猜测交易所、必须手工确认；
 * 调用幂等 POST /securities/from-quote 后加入分组，退出或切组自动取消在途请求并清空草稿。
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { NAlert, NButton, NInput, NSelect } from 'naive-ui'
import { useAuthStore } from '../../auth/stores/auth'
import { errorMessage } from '../../../shared/api/client'
import * as api from '../api'
import type { EquityExchange, EquitySecurityType } from '../api'

type EquityMarket = 'CN' | 'HK' | 'US'

const props = defineProps<{ groupId: string; disabled?: boolean }>()
const emit = defineEmits<{ added: [symbol: string] }>()

const auth = useAuthStore()
const symbolInput = ref('')
const exchange = ref<EquityExchange | null>(null)
const securityType = ref<EquitySecurityType>('STOCK')
const submitting = ref(false)
const error = ref('')
const feedback = ref('')

let revision = 0
let controller: AbortController | undefined

const EXCHANGES: Record<EquityMarket, EquityExchange[]> = {
  CN: ['SSE', 'SZSE', 'BSE'],
  HK: ['HKEX'],
  US: ['NASDAQ', 'NYSE', 'AMEX'],
}

const normalizedSymbol = computed(() => symbolInput.value.trim().toUpperCase())

const detected = computed<{ market: EquityMarket | null; validationError: string }>(() => {
  const raw = normalizedSymbol.value
  if (!raw) return { market: null, validationError: '' }
  if (raw.startsWith('CX:')) {
    return {
      market: null,
      validationError: '币股（CX）属于独立观察域，不能加入股票自选；请前往左侧「币股观察」登记与查看。',
    }
  }
  if (/^CN:[0-9]{6}$/.test(raw)) return { market: 'CN', validationError: '' }
  if (/^HK:[0-9]{5}$/.test(raw)) return { market: 'HK', validationError: '' }
  if (/^US:[A-Z][A-Z0-9]*(?:[.-][A-Z0-9]+)*$/.test(raw)) return { market: 'US', validationError: '' }
  return {
    market: null,
    validationError: '请输入标准股票代码，例如 CN:600519、HK:00700 或 US:AAPL。',
  }
})

const exchangeOptions = computed(() =>
  detected.value.market
    ? EXCHANGES[detected.value.market].map(value => ({ label: value, value }))
    : [],
)

const typeOptions = computed(() => {
  const list: EquitySecurityType[] =
    detected.value.market === 'CN' ? ['STOCK', 'ETF'] : ['STOCK', 'ETF', 'ADR']
  return list.map(value => ({ label: value, value }))
})

watch(normalizedSymbol, value => {
  error.value = ''
  if (value) feedback.value = ''
  const market = detected.value.market
  if (!market) {
    exchange.value = null
    securityType.value = 'STOCK'
    return
  }
  const code = value.split(':')[1] || ''
  if (market === 'HK') {
    exchange.value = 'HKEX'
    securityType.value = 'STOCK'
  } else if (market === 'CN') {
    exchange.value = /^(4|8|92)/.test(code)
      ? 'BSE'
      : /^[65]/.test(code)
        ? 'SSE'
        : /^(0|3|15)/.test(code)
          ? 'SZSE'
          : null
    securityType.value = /^(5|15)/.test(code) ? 'ETF' : 'STOCK'
  } else {
    // 美股不猜测交易所，留空要求手工确认。
    if (!exchange.value || !EXCHANGES.US.includes(exchange.value)) exchange.value = null
  }
})

const canSubmit = computed(
  () =>
    auth.authenticated
    && !props.disabled
    && !submitting.value
    && !!detected.value.market
    && !!exchange.value,
)

function reset() {
  revision++
  controller?.abort()
  controller = undefined
  symbolInput.value = ''
  exchange.value = null
  securityType.value = 'STOCK'
  submitting.value = false
  error.value = ''
  feedback.value = ''
}

async function submit() {
  if (!auth.authenticated || props.disabled || submitting.value) return
  if (detected.value.validationError) {
    error.value = detected.value.validationError
    return
  }
  if (!detected.value.market) {
    error.value = '请输入标准股票代码，例如 CN:600519、HK:00700 或 US:AAPL。'
    return
  }
  if (!exchange.value) {
    error.value = detected.value.market === 'US' ? '美股请先手动选择交易所（NASDAQ / NYSE / AMEX）。' : '请确认证券交易所。'
    return
  }
  const current = ++revision
  const epoch = auth.epoch
  controller?.abort()
  controller = new AbortController()
  submitting.value = true
  error.value = ''
  feedback.value = ''
  let registered = false
  try {
    const security = await api.registerEquityFromQuote(
      {
        symbol: normalizedSymbol.value,
        exchange: exchange.value,
        security_type: securityType.value,
      },
      { signal: controller.signal },
    )
    registered = true
    if (current !== revision || epoch !== auth.epoch || !auth.authenticated) return
    await api.addItem(props.groupId, security.id, { signal: controller.signal })
    if (current !== revision || epoch !== auth.epoch || !auth.authenticated) return
    symbolInput.value = ''
    exchange.value = null
    securityType.value = 'STOCK'
    feedback.value = `${security.symbol}（${security.name}）已加入当前自选分组。`
    emit('added', security.symbol)
  } catch (cause) {
    if (current !== revision || epoch !== auth.epoch) return
    error.value = `${registered ? '证券已登记，但加入分组失败' : '登记并加入自选失败'}：${errorMessage(cause)}`
  } finally {
    if (current === revision) submitting.value = false
  }
}

watch(() => props.groupId, reset)
watch(() => auth.epoch, reset, { flush: 'sync' })
onBeforeUnmount(() => {
  revision++
  controller?.abort()
})
</script>

<template>
  <div class="quick-add-box" data-testid="watchlist-quick-add">
    <p class="muted quick-add-hint">
      按标准代码一键登记并加入当前分组（自动查询公开行情补齐名称；美股需手选交易所；币股 CX 请到「币股观察」）。
    </p>
    <form class="quick-add-form" @submit.prevent="submit">
      <NInput
        v-model:value="symbolInput"
        placeholder="输入代码，如 CN:600519 / HK:00700 / US:AAPL"
        aria-label="快速加入股票代码"
        :disabled="disabled || submitting"
      />
      <NSelect
        v-model:value="exchange"
        :options="exchangeOptions"
        :placeholder="detected.market === 'US' ? '手选美股交易所' : '交易所'"
        aria-label="快速加入交易所"
        :disabled="disabled || submitting || !detected.market"
      />
      <NSelect
        v-model:value="securityType"
        :options="typeOptions"
        aria-label="快速加入证券类型"
        :disabled="disabled || submitting || !detected.market"
      />
      <NButton
        type="primary"
        attr-type="submit"
        :loading="submitting"
        :disabled="!canSubmit"
      >
        按代码加入
      </NButton>
    </form>
    <p v-if="detected.validationError" class="quick-add-warn" role="alert">{{ detected.validationError }}</p>
    <NAlert v-if="error" type="error">{{ error }}</NAlert>
    <NAlert v-if="feedback" type="success">{{ feedback }}</NAlert>
  </div>
</template>

<style scoped>
.quick-add-box {
  margin: 10px 0 16px;
  padding: 12px 14px;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  background: #f8fafc;
}
.quick-add-hint { margin: 0 0 8px; font-size: 12px; }
.quick-add-form {
  display: grid;
  grid-template-columns: minmax(210px, 1fr) 140px 100px auto;
  gap: 8px;
  align-items: center;
}
.quick-add-warn { margin: 8px 0 0; font-size: 12px; color: #b54b41; }
@media (max-width: 720px) {
  .quick-add-form { grid-template-columns: 1fr 1fr; }
  .quick-add-form > :first-child { grid-column: 1 / -1; }
}
</style>
