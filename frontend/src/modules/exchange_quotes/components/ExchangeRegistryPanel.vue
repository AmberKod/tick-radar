<script setup lang="ts">
/** CX 主数据独立私有面板：登记→分页清单→显式观察。
 * 不预置目录、不以登记证明挂牌、不自动采集或启用规则。
 * 列表/写请求共享会话代数隔离；退出后清空私有草稿、清单和消息。
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useAuthStore } from '../../auth'
import { errorMessage } from '../../../shared/api/client'
import {
  emptyRegistration, getExchangeSecurities, isExchangeSecurity, registerExchangeSecurity,
  registrationBody, setExchangeSecurityStatus, type ExchangeSecurity,
} from '../registry'
import { assetClassLabels, venueLabels } from '../types'

const emit = defineEmits<{ observe: [symbol: string, kline: boolean] }>()
const auth = useAuthStore()
const draft = ref(emptyRegistration())
const q = ref(''), page = ref(1), total = ref(0), rows = ref<ExchangeSecurity[]>([])
const loading = ref(false), saving = ref(false), error = ref(''), message = ref('')
const confirmation = ref('')
let revision = 0, mutationVersion = 0, alive = true
let listController: AbortController | undefined, writeController: AbortController | undefined
const pages = computed(() => Math.max(1, Math.ceil(total.value / 20)))
const busy = computed(() => loading.value || saving.value)
const draftSymbol = computed(() => `CX:${draft.value.venue}:${draft.value.product}:${draft.value.venueSymbol.trim().toUpperCase()}`)
const maxVenueSymbolLength = computed(() => draft.value.venue === 'BINANCE' ? 24 : 25)

function resetPrivate() {
  ++revision; ++mutationVersion
  listController?.abort(); writeController?.abort()
  draft.value = emptyRegistration(); q.value = ''; page.value = 1; total.value = 0; rows.value = []
  loading.value = false; saving.value = false; error.value = ''; message.value = ''; confirmation.value = ''
}
async function load(reset = false) {
  if (!auth.authenticated) return
  if (reset) page.value = 1
  const current = ++revision, epoch = auth.epoch, requestedPage = page.value
  listController?.abort(); listController = new AbortController()
  loading.value = true; error.value = ''; rows.value = []; total.value = 0; confirmation.value = ''
  const active = () => alive && current === revision && auth.authenticated && epoch === auth.epoch
  try {
    const result = await getExchangeSecurities(q.value.trim(), requestedPage, { signal: listController.signal })
    if (!active()) return
    if (!Array.isArray(result.items) || result.items.some(row => !isExchangeSecurity(row))
      || result.page !== requestedPage || result.page_size !== 20 || !Number.isInteger(result.total) || result.total < 0) {
      throw new Error('主数据响应身份或分页信息异常，已拒绝显示。')
    }
    rows.value = result.items; total.value = result.total
  } catch (cause) { if (active()) error.value = errorMessage(cause) }
  finally { if (active()) loading.value = false }
}
async function save() {
  if (!auth.authenticated || busy.value) return
  error.value = ''; message.value = ''
  let body
  try { body = registrationBody(draft.value) }
  catch (cause) { error.value = errorMessage(cause); return }
  const version = ++mutationVersion, epoch = auth.epoch
  writeController?.abort(); writeController = new AbortController(); saving.value = true
  const active = () => alive && version === mutationVersion && auth.authenticated && epoch === auth.epoch
  try {
    const registered = await registerExchangeSecurity(body, { signal: writeController.signal })
    if (!active()) return
    if (!isExchangeSecurity(registered) || registered.symbol !== body.symbol) throw new Error('登记响应身份异常，请刷新清单核对，勿重复提交。')
    draft.value = emptyRegistration(); q.value = ''
    message.value = `${registered.symbol} 已登记；未加入股票自选、未启用告警或自动采集。`
    await load(true)
  } catch (cause) {
    if (active()) error.value = `登记未确认：${errorMessage(cause)}。若请求已发出，请先刷新清单核对；重复代码不会覆盖旧记录。`
  } finally { if (active()) saving.value = false }
}
async function changeStatus(row: ExchangeSecurity) {
  if (!auth.authenticated || busy.value || !isExchangeSecurity(row)) return
  const status = row.status === 'ACTIVE' ? 'INACTIVE' : 'ACTIVE'
  const version = ++mutationVersion, epoch = auth.epoch
  saving.value = true; error.value = ''; message.value = ''; confirmation.value = ''
  writeController?.abort(); writeController = new AbortController()
  const active = () => alive && version === mutationVersion && auth.authenticated && epoch === auth.epoch
  try {
    const updated = await setExchangeSecurityStatus(row.id, status, { signal: writeController.signal })
    if (!active()) return
    if (!isExchangeSecurity(updated) || updated.id !== row.id || updated.symbol !== row.symbol || updated.status !== status) {
      throw new Error('状态响应异常，请刷新清单核对。')
    }
    message.value = `${row.symbol} 已${status === 'ACTIVE' ? '启用' : '停用'}；仅更新主数据状态，不创建或删除规则。`
    await load()
  } catch (cause) { if (active()) error.value = `状态更新未确认：${errorMessage(cause)}；请刷新清单核对。` }
  finally { if (active()) saving.value = false }
}
function observe(row: ExchangeSecurity, kline: boolean) {
  if (busy.value || !auth.authenticated || row.status !== 'ACTIVE' || !isExchangeSecurity(row)) return
  emit('observe', row.symbol, kline)
}
function navigate(next: number) { if (busy.value || next < 1 || next > pages.value) return; page.value = next; void load() }
watch(() => auth.epoch, resetPrivate, { flush: 'sync' })
watch(() => auth.authenticated, value => { if (value) void load(true); else resetPrivate() }, { immediate: true })
onBeforeUnmount(() => { alive = false; resetPrivate() })
</script>

<template>
  <section class="panel business-panel cx-registry" data-testid="cx-registry">
    <h2>币股标的登记与清单 <small>保存到主数据 · 需要 Token</small></h2>
    <p class="muted">显式登记场所和产品，不自动导入平台目录。名称和对应正股由你填写，登记不证明真实挂牌或价格等价；只用独立币股端点观察，不进入股票自选、账本或日终。</p>
    <p v-if="!auth.authenticated" class="small-empty" data-testid="cx-registry-locked">先在上方验证访问 Token，才可登记及加载已登记清单。公共报价和 K 线仍可匿名查询。</p>
    <template v-else>
      <details class="cx-registration-form" open>
        <summary>登记一个币股标的（不预置标的）</summary>
        <form data-testid="cx-register-form" @submit.prevent="save">
          <fieldset :disabled="busy">
            <div class="cx-registry-fields">
              <label>场所<select v-model="draft.venue" aria-label="登记场所"><option value="BINANCE">币安</option><option value="BITGET">Bitget</option></select></label>
              <label>产品<select v-model="draft.product" aria-label="登记产品"><option value="PERP">股票永续</option><option value="SPOT">代币化现货（端点未验证）</option></select></label>
              <label>平台原始符号<input v-model="draft.venueSymbol" aria-label="登记平台符号" placeholder="请填写平台原始符号" :maxlength="maxVenueSymbolLength" required /></label>
              <label>显示名称<input v-model="draft.name" aria-label="登记显示名称" maxlength="120" required /></label>
              <label>对应正股（可选）<input v-model="draft.underlyingSymbol" aria-label="登记对应正股" placeholder="例如 US:NVDA；不核验映射" maxlength="64" /></label>
            </div>
            <p class="muted" data-testid="cx-draft-symbol">标准代码 {{ draftSymbol }} · 总长不超过 40 字符</p>
            <p v-if="draft.product === 'SPOT'" class="cx-registry-note">代币化现货目前仅可登记身份；公开报价与 K 线端点未验证，将返回 ENDPOINT_UNVERIFIED，不补数。</p>
            <button type="submit" class="cx-registry-button">{{ saving ? '正在提交…' : '确认登记' }}</button>
          </fieldset>
        </form>
      </details>
      <p v-if="error" role="alert" class="cx-registry-error" data-testid="cx-registry-error">{{ error }}</p>
      <p v-if="message" role="status" class="cx-registry-message" data-testid="cx-registry-message">{{ message }}</p>
      <form class="cx-registry-search" @submit.prevent="load(true)">
        <input v-model="q" maxlength="120" aria-label="已登记币股搜索" placeholder="搜索已登记的标准代码或名称" :disabled="busy" />
        <button type="submit" :disabled="busy" class="cx-registry-button">搜索清单</button>
        <button type="button" :disabled="busy" class="cx-registry-button secondary" @click="load()">刷新清单</button>
      </form>
      <p class="muted">{{ loading ? '正在读取…' : `共 ${total} 个已登记标的 · 第 ${page} / ${pages} 页` }} · 不自动请求整页报价或启动采集</p>
      <div class="table-scroll">
        <table class="data-table cx-registry-table" data-testid="cx-registry-table">
          <thead><tr><th>标的 / 名称</th><th>类别 / 来源</th><th>对应正股 / 结算</th><th>状态</th><th>操作</th></tr></thead>
          <tbody>
            <tr v-for="row in rows" :key="row.id" :data-symbol="row.symbol">
              <td><strong>{{ row.symbol }}</strong><small>{{ row.name }}</small></td>
              <td>{{ assetClassLabels[row.asset_class] }}<small>{{ venueLabels[row.exchange] }} · 显式登记 EXCHANGE_MANUAL</small></td>
              <td>{{ row.underlying_symbol || '未登记对应正股' }}<small>价格数值 USD · 结算资产 {{ row.settle_asset }}</small></td>
              <td>{{ row.status === 'ACTIVE' ? '启用' : '停用' }}<small v-if="row.security_type === 'TOKEN_SPOT'">报价 / K线端点未验证</small></td>
              <td>
                <div class="cx-registry-row-actions">
                  <button type="button" :disabled="busy || row.status !== 'ACTIVE'" @click="observe(row, false)">查看报价</button>
                  <button type="button" :disabled="busy || row.status !== 'ACTIVE'" @click="observe(row, true)">查看 K 线</button>
                  <button v-if="confirmation !== row.id" type="button" :disabled="busy" @click="confirmation = row.id">{{ row.status === 'ACTIVE' ? '停用标的' : '启用标的' }}</button>
                  <template v-else><button type="button" :disabled="busy" @click="changeStatus(row)">确认{{ row.status === 'ACTIVE' ? '停用' : '启用' }}</button><button type="button" :disabled="busy" @click="confirmation = ''">取消</button></template>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="!loading && !error && !rows.length" class="small-empty">暂无已登记的币股标的，请显式登记；这里不是平台全量目录。</p>
      <div class="cx-registry-pagination"><button type="button" :disabled="busy || page <= 1" @click="navigate(page - 1)">上一页</button><span>{{ page }} / {{ pages }}</span><button type="button" :disabled="busy || page >= pages" @click="navigate(page + 1)">下一页</button></div>
    </template>
  </section>
</template>

<style scoped>
.cx-registry small { font-size: 12px; color: #64748b; }
.cx-registry p { line-height: 1.8; overflow-wrap: anywhere; }
.cx-registration-form { margin: 12px 0; border: 1px solid #dbe3ee; border-radius: 5px; padding: 12px; }
.cx-registration-form summary { cursor: pointer; color: #263750; }
.cx-registry fieldset { border: 0; margin: 0; padding: 12px 0 0; min-width: 0; }
.cx-registry-fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; }
.cx-registry-fields label { display: flex; flex-direction: column; gap: 5px; font-size: 12px; }
.cx-registry input, .cx-registry select { min-width: 0; width: 100%; box-sizing: border-box; padding: 8px; background: #fff; color: #263750; border: 1px solid #ccd6e4; border-radius: 4px; }
.cx-registry-button, .cx-registry-row-actions button, .cx-registry-pagination button { padding: 7px 10px; border: 1px solid #2f6fd0; border-radius: 4px; color: #2f6fd0; background: #fff; cursor: pointer; }
.cx-registry-button:not(.secondary) { background: #2f6fd0; color: #fff; }
.cx-registry button:disabled { opacity: .5; cursor: not-allowed; }
.cx-registry-search, .cx-registry-row-actions, .cx-registry-pagination { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.cx-registry-search input { flex: 1; min-width: 160px; }
.cx-registry-search { margin: 14px 0 8px; }
.cx-registry-table { min-width: 760px; }
.cx-registry-pagination { margin-top: 12px; }
.cx-registry-error { color: #b54b41; }
.cx-registry-message { color: #176145; }
.cx-registry-note { color: #8a6d1b; }
</style>
