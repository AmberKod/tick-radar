<script setup lang="ts">
/** 币股独立观察页。
 *
 * 与 /market 完全分离：只读 GET 走 /exchange-quotes/*，不复用公共报价表格、不套用
 * 交易日历状态、不计算「日涨跌幅」、不进入组合/账本/日终。强制刷新需鉴权 POST。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { NAlert, NButton, NInput } from 'naive-ui'
import { useAuthStore } from '../../auth'
import { errorMessage } from '../../../shared/api/client'
import * as api from '../api'
import ExchangeQuoteTable from '../components/ExchangeQuoteTable.vue'
import ExchangeCandlePanel from '../components/ExchangeCandlePanel.vue'
import ExchangeRegistryPanel from '../components/ExchangeRegistryPanel.vue'
import type { ExchangeQuoteDTO } from '../types'

const DEFAULT_SYMBOLS = 'CX:BINANCE:PERP:NVDAUSDT,CX:BITGET:PERP:NVDAUSDT'
const SYMBOL_PATTERN = /^CX:(BINANCE|BITGET):(PERP|SPOT):[A-Z0-9\u4e00-\u9fff]{2,40}$/
const examples = [
  { label: '币安 · 股票永续', value: 'CX:BINANCE:PERP:NVDAUSDT' },
  { label: 'Bitget · 股票永续', value: 'CX:BITGET:PERP:NVDAUSDT' },
  { label: '币安 · 代币化现货（端点未实测）', value: 'CX:BINANCE:SPOT:NVDABUSDT' },
]

const auth = useAuthStore()
const input = ref(DEFAULT_SYMBOLS)
const authMode = ref<'password' | 'token'>('password')
const loginUsername = ref('')
const loginPassword = ref('')
const token = ref('')
const quotes = ref<ExchangeQuoteDTO[]>([])
const selected = ref('')
let selectionFromRegistry = false
const checkedAt = ref('')
const error = ref('')
const loading = ref(false)
const refreshing = ref(false)
let revision = 0
let controller: AbortController | undefined

const disclosure = computed(() => quotes.value[0]?.disclosure || '')
const warnings = computed(() => quotes.value[0]?.warnings || [])
const canRefresh = computed(() => auth.authenticated && quotes.value.length > 0 && !loading.value && !refreshing.value)
const checkedAtLabel = computed(() => time(checkedAt.value) || '—')

function time(value: string): string {
  if (!value) return '—'
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? value : `${parsed.toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })} GMT+8`
}

function parseSymbols(raw: string): { symbols: string[]; error: string } {
  const parts = raw.split(',').map(part => part.trim().toUpperCase()).filter(Boolean)
  const symbols = [...new Set(parts)]
  if (!symbols.length) return { symbols: [], error: '请输入至少一个 CX 标的。' }
  if (symbols.length > 20) return { symbols: [], error: '单次最多查询 20 个标的。' }
  const invalid = symbols.filter(symbol => !SYMBOL_PATTERN.test(symbol))
  if (invalid.length) {
    return { symbols: [], error: `标的代码无效：${invalid.join('、')}；格式为 CX:<BINANCE|BITGET>:<PERP|SPOT>:<平台原始符号>。` }
  }
  return { symbols, error: '' }
}

async function load(forceRefresh = false) {
  const parsed = parseSymbols(input.value)
  if (parsed.error) { error.value = parsed.error; return }
  if (forceRefresh && !auth.authenticated) { error.value = '强制刷新需要先验证访问 Token。'; return }
  const current = ++revision
  controller?.abort(); controller = new AbortController()
  error.value = ''
  loading.value = !forceRefresh
  refreshing.value = forceRefresh
  try {
    const response = forceRefresh
      ? await api.refreshExchangeQuotes(parsed.symbols, { signal: controller.signal })
      : await api.getExchangeQuotes(parsed.symbols, { signal: controller.signal })
    if (current !== revision) return
    const received: ExchangeQuoteDTO[] = Array.isArray(response.quotes) ? response.quotes : []
    if (!received.length || received.some(quote => !parsed.symbols.includes(quote.symbol))) {
      throw new Error('报价响应与本次请求的标的列表不一致，请重新查询。')
    }
    quotes.value = response.quotes
    checkedAt.value = response.checked_at
    if (selected.value && !parsed.symbols.includes(selected.value)) selected.value = ''
  } catch (cause) {
    if (current !== revision) return
    quotes.value = []
    checkedAt.value = ''
    error.value = errorMessage(cause)
  } finally {
    if (current === revision) { loading.value = false; refreshing.value = false }
  }
}

function useExample(value: string) { selectionFromRegistry = false; input.value = value; void load() }
// 私有清单只在显式操作后查询一个标的，不拉取全页报价、不加入股票自选。
function observeRegistered(symbol: string, kline: boolean) {
  if (!auth.authenticated) return
  selectionFromRegistry = true
  input.value = symbol
  selected.value = kline ? symbol : ''
  void load()
}
// 同一页内联展开 K 线；再次点击同一标的收起，不新增路由、不改现有看板。
function toggleCandles(symbol: string) { selected.value = selected.value === symbol ? '' : symbol }
async function submitToken() {
  const value = token.value
  token.value = ''
  await auth.login(value)
}
async function submitPassword() {
  const user = loginUsername.value.trim()
  const pass = loginPassword.value
  loginPassword.value = ''
  await auth.loginPassword(user, pass)
}
// 会话代数变化时取消在途请求并阻止迟到响应回填；公共只读报价不属私有数据，予以保留
// （登录流程内部也会派发 auth:cleared，清空报价会让刚验证完的强制刷新按钮一直禁用）。
function clearPrivate() {
  ++revision
  controller?.abort()
  loading.value = false
  refreshing.value = false
  loginPassword.value = ''
  token.value = ''
  if (selectionFromRegistry) { selected.value = ''; input.value = DEFAULT_SYMBOLS; selectionFromRegistry = false }
}
watch(() => auth.authenticated, value => { if (!value) refreshing.value = false })
onMounted(() => { window.addEventListener('auth:cleared', clearPrivate) })
onBeforeUnmount(() => { window.removeEventListener('auth:cleared', clearPrivate); ++revision; controller?.abort() })
</script>

<template>
  <div class="business-page cx-page">
    <section class="page-heading">
      <div>
        <div class="eyebrow">EXCHANGE QUOTES / CX</div>
        <h1>币股观察</h1>
        <p>币安 / Bitget 股票永续与代币化现货的独立只读报价。7×24、无收盘概念；时效、授权与源独立性均未验收，仅供观察。</p>
      </div>
      <div class="toolbar cx-head-actions">
        <NButton type="primary" :loading="refreshing" :disabled="!canRefresh" @click="load(true)">强制刷新</NButton>
      </div>
    </section>

    <NAlert v-if="disclosure" type="warning" class="cx-disclosure" data-testid="cx-disclosure">{{ disclosure }}</NAlert>
    <NAlert v-if="error" type="error" data-testid="cx-error">{{ error }}</NAlert>

    <section class="panel business-panel">
      <h2>标的查询 <small>独立只读快照 · 单次最多 20 个</small></h2>
      <form class="toolbar" @submit.prevent="load()">
        <NInput v-model:value="input" aria-label="CX 标的代码" placeholder="CX:BINANCE:PERP:NVDAUSDT，多个用逗号分隔" />
        <NButton type="primary" attr-type="submit" :loading="loading" :disabled="loading || refreshing || !input.trim()">查询报价</NButton>
      </form>
      <div class="sample-actions">
        <span>示例</span>
        <NButton v-for="example in examples" :key="example.value" text @click="useExample(example.value)">{{ example.label }}</NButton>
      </div>
      <p class="muted">格式 CX:&lt;场所&gt;:&lt;PERP|SPOT&gt;:&lt;平台原始符号&gt;；不推断标的归属。代币化现货端点尚未实测，会返回 ENDPOINT_UNVERIFIED。CX 标的不进入组合、账本与日终，也不纳入阶段 0 判定。</p>
    </section>

    <section class="panel business-panel">
      <h2>访问认证 <small>登记、私有清单和强制刷新需要；账号密码登录刷新不掉线，也兼容 API Token</small></h2>
      <template v-if="!auth.authenticated">
        <div v-if="auth.passwordEnabled && auth.tokenEnabled" class="toolbar">
          <NButton size="tiny" :type="authMode === 'password' ? 'primary' : 'default'" @click="authMode = 'password'; auth.error = ''">账号密码登录</NButton>
          <NButton size="tiny" :type="authMode === 'token' ? 'primary' : 'default'" @click="authMode = 'token'; auth.error = ''">API Token</NButton>
        </div>
        <form v-if="authMode === 'password' && auth.passwordEnabled" class="toolbar" @submit.prevent="submitPassword">
          <NInput v-model:value="loginUsername" name="username" :input-props="{ autocomplete: 'username' }" aria-label="登录账号" placeholder="输入账号" />
          <NInput v-model:value="loginPassword" name="password" type="password" show-password-on="click" :input-props="{ autocomplete: 'current-password' }" aria-label="登录密码" placeholder="输入密码" />
          <NButton type="primary" attr-type="submit" :loading="auth.loading" :disabled="auth.loading || !loginUsername.trim() || !loginPassword">登录</NButton>
        </form>
        <form v-else class="toolbar" @submit.prevent="submitToken">
          <NInput v-model:value="token" type="password" autocomplete="off" aria-label="访问 Token" placeholder="输入访问 Token" />
          <NButton attr-type="submit" :loading="auth.loading" :disabled="auth.loading || !token.trim()">验证</NButton>
        </form>
      </template>
      <p v-else class="muted">
        {{ auth.username ? `已登录账号 ${auth.username}（安全会话）` : '已验证访问 Token' }}，可登记标的、加载私有清单及强制刷新（POST /exchange-quotes/refresh）。
      </p>
      <NAlert v-if="auth.error" type="error">{{ auth.error }}</NAlert>
    </section>

    <ExchangeRegistryPanel @observe="observeRegistered" />

    <section class="panel business-panel">
      <h2>观察报价 <small>本次检查 {{ checkedAtLabel }}</small></h2>
      <p class="muted">显示供应商原文数值；缺失字段显示「—」并标注原因，不补零、不跨场所拼接。源端时点仅保留原文，未转 UTC 或推断时区。</p>
      <ul v-if="warnings.length" class="cx-warnings">
        <li v-for="warning in warnings" :key="warning">{{ warning }}</li>
      </ul>
      <ExchangeQuoteTable
        :quotes="quotes"
        :selected-symbol="selected"
        empty-text="尚未查询。可点击上方示例或使用默认组合查询。"
        @select="toggleCandles"
      />
      <p class="muted">点击每行的「K 线」可在下方展开该标的的独立观察 K 线。</p>
    </section>

    <ExchangeCandlePanel v-if="selected" :symbol="selected" :authenticated="auth.authenticated" />
  </div>
</template>

<style scoped>
.cx-head-actions { margin-bottom: 0; }
.cx-disclosure { line-height: 1.8; }
.cx-warnings { margin: 0 0 16px; padding-left: 18px; color: #8a6d1b; font-size: 12px; line-height: 1.9; }
</style>
