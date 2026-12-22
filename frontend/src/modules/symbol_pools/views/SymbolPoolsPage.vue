<script setup lang="ts">
/** 标的池实时监控页：混合标的池（合约/现货/股票）、实时阈值规则、即时检查与触发历史。 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { NAlert, NButton, NIcon } from 'naive-ui'
import { BellRing, Eye, Plus, Radar, RefreshCw, Trash2, X } from 'lucide-vue-next'
import { errorMessage } from '../../../shared/api/client'
import { beijingTime } from '../../portfolio/composables/format'
import {
  channelTypeLabels,
  isPushChannel,
  listNotificationChannels,
  type NotificationChannelItem,
} from '../../notifications/api/channels'
import { getExchangeTrends } from '../../exchange_trends/api'
import * as api from '../api'
import {
  CONDITION_LABELS,
  KIND_LABELS,
  MATCH_MODE_LABELS,
  RULE_STATUS_LABELS,
  VENUE_LABELS,
  WINDOW_LABELS,
  type ConditionType,
  type ConditionWindow,
  type PoolDTO,
  type PoolEventDTO,
  type PoolKind,
  type PoolMemberDTO,
  type PoolPreviewResponse,
  type PoolRuleDTO,
  type PoolRuleInput,
  type PoolVenue,
  type RuleCondition,
} from '../types'

const KIND_OPTIONS: PoolKind[] = ['EXCHANGE_CONTRACT', 'CRYPTO_SPOT', 'SECURITY']
const VENUE_OPTIONS: PoolVenue[] = ['BITGET', 'BINANCE']
const CONDITION_OPTIONS: ConditionType[] = [
  'PRICE_ABOVE',
  'PRICE_BELOW',
  'CHANGE_ABOVE',
  'CHANGE_BELOW',
  'FUNDING_RATE_ABOVE',
  'FUNDING_RATE_BELOW',
  'VOLUME24H_ABOVE',
]
const WINDOW_OPTIONS: ConditionWindow[] = ['5m', '1h', '24h', '7d']

function defaultCondition(): RuleCondition {
  return { type: 'CHANGE_ABOVE', window: '1h', threshold: '2' }
}

function defaultRuleForm(): PoolRuleInput {
  return {
    pool_id: '',
    name: '',
    enabled: true,
    match_mode: 'ANY',
    conditions: [defaultCondition()],
    cooldown_seconds: 1800,
    quiet_start: null,
    quiet_end: null,
    channel_ids: [],
    include_in_app: true,
  }
}

const pools = ref<PoolDTO[]>([])
const selectedPoolId = ref('')
const members = ref<PoolMemberDTO[]>([])
const rules = ref<PoolRuleDTO[]>([])
const events = ref<PoolEventDTO[]>([])
const eventTotal = ref(0)
const channelInstances = ref<NotificationChannelItem[]>([])

const loading = ref(false)
const detailLoading = ref(false)
const saving = ref(false)
const busyId = ref('')
const busyAction = ref<'' | 'toggle' | 'preview' | 'remove'>('')
const error = ref('')
const notice = ref('')

const poolModalOpen = ref(false)
const poolEditingId = ref('')
const poolForm = ref({ name: '', description: '' })

const memberForm = ref<{ kind: PoolKind; venue: PoolVenue; symbol: string }>({
  kind: 'EXCHANGE_CONTRACT',
  venue: 'BITGET',
  symbol: '',
})
const addingMember = ref(false)

const ruleModalOpen = ref(false)
const ruleEditingId = ref('')
const ruleForm = ref<PoolRuleInput>(defaultRuleForm())
const quietStartInput = ref('')
const quietEndInput = ref('')

const preview = ref<PoolPreviewResponse | null>(null)
const expandedEventId = ref('')
const contractSymbols = ref<Record<PoolVenue, string[]>>({ BITGET: [], BINANCE: [] })
const contractLoading = ref<Record<PoolVenue, boolean>>({ BITGET: false, BINANCE: false })

let revision = 0
let controller: AbortController | undefined
const contractLoaded: Partial<Record<PoolVenue, boolean>> = {}

const selectedPool = computed(
  () => pools.value.find(item => item.id === selectedPoolId.value) ?? null,
)
const memberKindIsSecurity = computed(() => memberForm.value.kind === 'SECURITY')
const memberKindIsContract = computed(() => memberForm.value.kind === 'EXCHANGE_CONTRACT')
const memberContractOptions = computed(() => contractSymbols.value[memberForm.value.venue] ?? [])

async function ensureContractOptions(venue: PoolVenue) {
  if (contractLoaded[venue] || contractLoading.value[venue]) return
  contractLoading.value[venue] = true
  try {
    const res = await getExchangeTrends(venue)
    contractSymbols.value[venue] = res.contracts.map(item => item.symbol)
    contractLoaded[venue] = true
  } catch {
    // 合约列表加载失败只影响输入联想，不阻断手工输入代码
  } finally {
    contractLoading.value[venue] = false
  }
}

watch(
  () => [memberForm.value.kind, memberForm.value.venue] as const,
  ([kind, venue]) => {
    if (kind === 'EXCHANGE_CONTRACT') void ensureContractOptions(venue)
  },
  { immediate: true },
)

function clearMessages() {
  error.value = ''
  notice.value = ''
}

function pctText(value: string | null | undefined): string {
  if (value === null || value === undefined || value === '') return '—'
  const num = Number(value)
  if (!Number.isFinite(num)) return '—'
  const fixed = num.toFixed(2)
  if (Number(fixed) === 0) return '0.00%'
  return `${num > 0 ? '+' : ''}${fixed}%`
}

function priceText(value: string | null | undefined): string {
  if (value === null || value === undefined || value === '') return '—'
  const num = Number(value)
  if (!Number.isFinite(num)) return value
  return num.toLocaleString('en-US', { maximumFractionDigits: 8 })
}

function amountText(value: string | null | undefined): string {
  if (value === null || value === undefined || value === '') return '—'
  const num = Number(value)
  if (!Number.isFinite(num)) return value
  if (Math.abs(num) >= 1e8) return `${(num / 1e8).toFixed(2)} 亿`
  if (Math.abs(num) >= 1e4) return `${(num / 1e4).toFixed(2)} 万`
  return num.toFixed(2)
}

function changeClass(value: string | null | undefined): string {
  if (value === null || value === undefined || value === '') return ''
  const num = Number(value)
  if (!Number.isFinite(num) || Number(num.toFixed(2)) === 0) return ''
  return num > 0 ? 'up' : 'down'
}

function kindText(kind: string): string {
  return KIND_LABELS[kind as PoolKind] ?? kind
}

function venueText(venue: string | null | undefined): string {
  if (!venue) return '—'
  return VENUE_LABELS[venue as PoolVenue] ?? venue
}

function conditionText(condition: RuleCondition): string {
  if (condition.type.startsWith('CHANGE_')) {
    const window = condition.window ?? ''
    const op = condition.type === 'CHANGE_ABOVE' ? '>' : '<'
    return `${window} 涨跌幅 ${op} ${condition.threshold}%`
  }
  if (condition.type.startsWith('FUNDING_RATE')) {
    const op = condition.type === 'FUNDING_RATE_ABOVE' ? '>' : '<'
    return `资金费率 ${op} ${condition.threshold}%`
  }
  if (condition.type === 'VOLUME24H_ABOVE') {
    return `24h 成交额 > ${condition.threshold} U`
  }
  const op = condition.type === 'PRICE_ABOVE' ? '>' : '<'
  return `价格 ${op} ${condition.threshold}`
}

function beijingCompact(value: string | null | undefined): string {
  return beijingTime(value).replace(' GMT+8', '')
}

function memberPrimaryName(member: PoolMemberDTO): string {
  const full = member.display_name || member.symbol
  const suffix = ` ${member.symbol}`
  return full.endsWith(suffix) ? full.slice(0, -suffix.length) : full
}

function memberCode(member: PoolMemberDTO): string {
  return member.display_name && member.display_name !== member.symbol ? member.symbol : ''
}

function eventRuleName(event: PoolEventDTO): string {
  return rules.value.find(item => item.id === event.rule_id)?.name ?? event.rule_name
}

function describeRuleChannels(rule: PoolRuleDTO): string {
  const names: string[] = []
  for (const cid of rule.channel_ids ?? []) {
    const found = channelInstances.value.find(item => item.id === cid)
    names.push(found ? found.name : cid.slice(0, 8))
  }
  if (rule.include_in_app) names.push('站内通知')
  return names.join(' / ') || '未选择'
}

function quietText(rule: PoolRuleDTO): string {
  return rule.quiet_start && rule.quiet_end ? `${rule.quiet_start}–${rule.quiet_end}` : ''
}

async function loadPools() {
  const current = ++revision
  controller?.abort()
  const request = new AbortController()
  controller = request
  loading.value = true
  try {
    const [poolRes, channelRes] = await Promise.all([
      api.listPools({ signal: request.signal }),
      listNotificationChannels({ signal: request.signal }).catch(() => ({ items: [] })),
    ])
    if (request.signal.aborted || current !== revision) return
    pools.value = poolRes.items
    channelInstances.value = channelRes.items.filter(isPushChannel)
    if (!pools.value.some(item => item.id === selectedPoolId.value)) {
      selectedPoolId.value = pools.value[0]?.id ?? ''
    }
  } catch (cause) {
    if (request.signal.aborted || current !== revision) return
    error.value = errorMessage(cause)
  } finally {
    if (current === revision) loading.value = false
  }
}

async function loadPoolDetail(poolId: string) {
  if (!poolId) {
    members.value = []
    rules.value = []
    events.value = []
    eventTotal.value = 0
    return
  }
  detailLoading.value = true
  try {
    const [memberRes, ruleRes, eventRes] = await Promise.all([
      api.listPoolMembers(poolId),
      api.listPoolRules(poolId),
      api.listPoolEvents({ pool_id: poolId, page_size: 20 }),
    ])
    if (selectedPoolId.value !== poolId) return
    members.value = memberRes.items
    rules.value = ruleRes.items
    events.value = eventRes.items
    eventTotal.value = eventRes.total
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    detailLoading.value = false
  }
}

function selectPool(poolId: string) {
  if (selectedPoolId.value === poolId) return
  selectedPoolId.value = poolId
  preview.value = null
  expandedEventId.value = ''
  clearMessages()
  void loadPoolDetail(poolId)
}

async function refreshAll() {
  clearMessages()
  await loadPools()
  if (selectedPoolId.value) await loadPoolDetail(selectedPoolId.value)
}

function openCreatePool() {
  poolEditingId.value = ''
  poolForm.value = { name: '', description: '' }
  clearMessages()
  poolModalOpen.value = true
}

function openEditPool(pool: PoolDTO) {
  poolEditingId.value = pool.id
  poolForm.value = { name: pool.name, description: pool.description ?? '' }
  clearMessages()
  poolModalOpen.value = true
}

function closePoolModal() {
  if (saving.value) return
  poolModalOpen.value = false
  poolEditingId.value = ''
}

async function submitPool() {
  if (saving.value) return
  const name = poolForm.value.name.trim()
  if (!name) {
    error.value = '请填写标的池名称'
    return
  }
  saving.value = true
  clearMessages()
  try {
    const payload = {
      name,
      description: poolForm.value.description.trim() || null,
    }
    if (poolEditingId.value) {
      await api.updatePool(poolEditingId.value, payload)
      notice.value = `已更新标的池「${name}」。`
    } else {
      const created = await api.createPool(payload)
      selectedPoolId.value = created.id
      notice.value = `已创建标的池「${name}」，现在可以添加合约、现货或股票标的。`
    }
    poolModalOpen.value = false
    poolEditingId.value = ''
    await loadPools()
    if (selectedPoolId.value) await loadPoolDetail(selectedPoolId.value)
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    saving.value = false
  }
}

async function removePool(pool: PoolDTO) {
  if (busyId.value) return
  if (!window.confirm(`删除标的池「${pool.name}」会同时删除其成员、规则与触发历史，且不可恢复。确定删除吗？`)) return
  busyId.value = pool.id
  clearMessages()
  try {
    await api.deletePool(pool.id)
    if (selectedPoolId.value === pool.id) {
      selectedPoolId.value = ''
      preview.value = null
    }
    notice.value = `已删除标的池「${pool.name}」及其规则与触发历史。`
    await loadPools()
    if (selectedPoolId.value) await loadPoolDetail(selectedPoolId.value)
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    busyId.value = ''
  }
}

async function addMember() {
  if (addingMember.value || !selectedPoolId.value) return
  const symbol = memberForm.value.symbol.trim().toUpperCase()
  if (!symbol) {
    error.value = '请填写标的代码，例如 BTCUSDT、CN:600519、US:AAPL'
    return
  }
  addingMember.value = true
  clearMessages()
  try {
    const created = await api.addPoolMember(selectedPoolId.value, {
      kind: memberForm.value.kind,
      venue: memberForm.value.kind === 'SECURITY' ? null : memberForm.value.venue,
      symbol,
    })
    notice.value = `已加入 ${created.display_name}（${kindText(created.kind)}）。`
    memberForm.value.symbol = ''
    await loadPoolDetail(selectedPoolId.value)
    await loadPools()
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    addingMember.value = false
  }
}

async function removeMember(member: PoolMemberDTO) {
  if (busyId.value || !selectedPoolId.value) return
  if (!window.confirm(`确定从标的池中移除 ${member.display_name} 吗？`)) return
  busyId.value = member.id
  clearMessages()
  try {
    await api.removePoolMember(selectedPoolId.value, member.id)
    notice.value = `已移除 ${member.display_name}。`
    await loadPoolDetail(selectedPoolId.value)
    await loadPools()
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    busyId.value = ''
  }
}

function openCreateRule() {
  if (!selectedPoolId.value) {
    error.value = '请先创建或选择一个标的池'
    return
  }
  ruleEditingId.value = ''
  ruleForm.value = { ...defaultRuleForm(), pool_id: selectedPoolId.value }
  quietStartInput.value = ''
  quietEndInput.value = ''
  clearMessages()
  ruleModalOpen.value = true
}

function openEditRule(rule: PoolRuleDTO) {
  ruleEditingId.value = rule.id
  ruleForm.value = {
    pool_id: rule.pool_id,
    name: rule.name,
    enabled: rule.enabled,
    match_mode: rule.match_mode,
    conditions: rule.conditions.map(item => ({ ...item })),
    cooldown_seconds: rule.cooldown_seconds,
    quiet_start: rule.quiet_start,
    quiet_end: rule.quiet_end,
    channel_ids: [...(rule.channel_ids ?? [])],
    include_in_app: Boolean(rule.include_in_app),
  }
  quietStartInput.value = rule.quiet_start ?? ''
  quietEndInput.value = rule.quiet_end ?? ''
  clearMessages()
  ruleModalOpen.value = true
}

function closeRuleModal() {
  if (saving.value) return
  ruleModalOpen.value = false
  ruleEditingId.value = ''
}

function addCondition() {
  if (ruleForm.value.conditions.length >= 5) return
  ruleForm.value.conditions.push(defaultCondition())
}

function removeCondition(index: number) {
  if (ruleForm.value.conditions.length <= 1) return
  ruleForm.value.conditions.splice(index, 1)
}

function onConditionTypeChange(condition: RuleCondition) {
  if (condition.type.startsWith('CHANGE_')) {
    condition.window = condition.window ?? '1h'
  } else {
    condition.window = null
  }
}

function toggleChannelId(id: string) {
  const list = ruleForm.value.channel_ids
  ruleForm.value.channel_ids = list.includes(id)
    ? list.filter(item => item !== id)
    : [...list, id]
}

async function submitRule() {
  if (saving.value || !selectedPoolId.value) return
  const name = ruleForm.value.name.trim()
  if (!name) {
    error.value = '请填写规则名称'
    return
  }
  if (!ruleForm.value.conditions.length) {
    error.value = '请至少添加一个触发条件'
    return
  }
  for (const condition of ruleForm.value.conditions) {
    if (!condition.threshold.trim()) {
      error.value = '请填写每个条件的阈值'
      return
    }
  }
  if (!ruleForm.value.channel_ids.length && !ruleForm.value.include_in_app) {
    error.value = '请至少选择一个推送渠道或勾选站内通知'
    return
  }
  const start = quietStartInput.value.trim()
  const end = quietEndInput.value.trim()
  if (Boolean(start) !== Boolean(end)) {
    error.value = '静默时段开始与结束时间必须同时填写或同时留空'
    return
  }
  saving.value = true
  clearMessages()
  try {
    const payload: PoolRuleInput = {
      pool_id: selectedPoolId.value,
      name,
      enabled: Boolean(ruleForm.value.enabled),
      match_mode: ruleForm.value.match_mode,
      conditions: ruleForm.value.conditions.map(condition => ({
        type: condition.type,
        window: condition.type.startsWith('CHANGE_') ? condition.window : null,
        threshold: condition.threshold.trim(),
      })),
      cooldown_seconds: Number(ruleForm.value.cooldown_seconds) || 0,
      quiet_start: start || null,
      quiet_end: end || null,
      channel_ids: [...ruleForm.value.channel_ids],
      include_in_app: Boolean(ruleForm.value.include_in_app),
    }
    if (ruleEditingId.value) {
      await api.updatePoolRule(ruleEditingId.value, payload)
      notice.value = `已更新监控规则「${name}」。`
    } else {
      await api.createPoolRule(payload)
      notice.value = `已创建监控规则「${name}」。`
    }
    ruleModalOpen.value = false
    ruleEditingId.value = ''
    await loadPoolDetail(selectedPoolId.value)
    await loadPools()
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    saving.value = false
  }
}

function ruleToPayload(rule: PoolRuleDTO): PoolRuleInput {
  return {
    pool_id: rule.pool_id,
    name: rule.name,
    enabled: !rule.enabled,
    match_mode: rule.match_mode,
    conditions: rule.conditions.map(item => ({
      type: item.type,
      window: item.window,
      threshold: item.threshold,
    })),
    cooldown_seconds: rule.cooldown_seconds,
    quiet_start: rule.quiet_start,
    quiet_end: rule.quiet_end,
    channel_ids: [...(rule.channel_ids ?? [])],
    include_in_app: Boolean(rule.include_in_app),
  }
}

async function toggleRule(rule: PoolRuleDTO) {
  if (busyId.value) return
  busyId.value = rule.id
  busyAction.value = 'toggle'
  clearMessages()
  try {
    await api.updatePoolRule(rule.id, ruleToPayload(rule))
    notice.value = `已${rule.enabled ? '停用' : '启用'}规则「${rule.name}」。`
    await loadPoolDetail(selectedPoolId.value)
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    busyId.value = ''
    busyAction.value = ''
  }
}

async function removeRule(rule: PoolRuleDTO) {
  if (busyId.value) return
  if (!window.confirm(`确定删除监控规则「${rule.name}」吗？该规则的状态与冷却记录会一并清除。`)) return
  busyId.value = rule.id
  busyAction.value = 'remove'
  clearMessages()
  try {
    await api.deletePoolRule(rule.id)
    if (preview.value?.rule_id === rule.id) preview.value = null
    notice.value = `已删除监控规则「${rule.name}」。`
    await loadPoolDetail(selectedPoolId.value)
    await loadPools()
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    busyId.value = ''
    busyAction.value = ''
  }
}

async function runPreview(rule: PoolRuleDTO) {
  if (busyId.value) return
  const poolId = selectedPoolId.value
  busyId.value = rule.id
  busyAction.value = 'preview'
  clearMessages()
  try {
    const result = await api.previewPoolRule(rule.id)
    if (selectedPoolId.value === poolId) preview.value = result
  } catch (cause) {
    error.value = errorMessage(cause)
  } finally {
    busyId.value = ''
    busyAction.value = ''
  }
}

function toggleEvent(event: PoolEventDTO) {
  expandedEventId.value = expandedEventId.value === event.id ? '' : event.id
}

function matchedText(event: PoolEventDTO): string {
  const first = event.items[0]
  if (!first) return '—'
  return first.matched.map(item => item.text || item.value || '').filter(Boolean).join('；') || '—'
}

onMounted(async () => {
  await loadPools()
  if (selectedPoolId.value) await loadPoolDetail(selectedPoolId.value)
})

onBeforeUnmount(() => {
  ++revision
  controller?.abort()
})
</script>

<template>
  <div class="business-page pools-page" data-testid="symbol-pools-page">
    <section class="page-heading">
      <div>
        <div class="eyebrow">SYMBOL POOL MONITOR</div>
        <h1>标的池监控 <span class="heading-tag">实时阈值触发</span></h1>
        <p>混合管理 Bitget / 币安永续合约、加密现货与股票/ETF；Worker 每 15 秒按规则评估，命中后推送飞书卡片与 K 线图。</p>
      </div>
      <div class="pools-head-actions">
        <NButton size="small" :loading="loading" data-testid="pools-refresh-btn" @click="refreshAll">
          <template #icon><NIcon :component="RefreshCw" /></template>
          刷新
        </NButton>
        <NButton type="primary" size="small" data-testid="pool-open-create-btn" @click="openCreatePool">
          <template #icon><NIcon :component="Plus" /></template>
          新建标的池
        </NButton>
      </div>
    </section>

    <NAlert v-if="error && !poolModalOpen && !ruleModalOpen" type="error" title="操作失败" class="pools-alert">
      {{ error }}
    </NAlert>
    <NAlert v-if="notice" type="success" title="操作完成" class="pools-alert">{{ notice }}</NAlert>

    <div class="pools-layout">
      <aside class="panel pools-sidebar">
        <header class="pools-panel-head">
          <div>
            <h2><NIcon :component="Radar" size="16" /> 标的池</h2>
            <p>{{ pools.length }} 个标的池</p>
          </div>
        </header>
        <div v-if="pools.length" class="pools-pool-list" data-testid="pool-list">
          <div
            v-for="pool in pools"
            :key="pool.id"
            class="pools-pool-item"
            :class="{ active: pool.id === selectedPoolId }"
            data-testid="pool-item"
          >
            <button
              type="button"
              class="pools-pool-select"
              :aria-pressed="pool.id === selectedPoolId"
              @click="selectPool(pool.id)"
            >
              <strong>{{ pool.name }}</strong>
              <small>{{ pool.member_count }} 个标的 · {{ pool.rule_count }} 条规则</small>
              <small v-if="pool.description">{{ pool.description }}</small>
            </button>
            <div class="pools-pool-actions">
              <button type="button" class="pools-link" @click="openEditPool(pool)">编辑</button>
              <button type="button" class="pools-link danger" @click="removePool(pool)">删除</button>
            </div>
          </div>
        </div>
        <div v-else-if="!loading" class="pools-empty">
          <p>尚未创建标的池。</p>
          <NButton type="primary" size="small" @click="openCreatePool">
            <template #icon><NIcon :component="Plus" /></template>
            创建第一个标的池
          </NButton>
        </div>
      </aside>

      <div v-if="selectedPool" class="pools-main">
        <section class="panel pools-section">
          <header class="pools-panel-head">
            <div>
              <h2><NIcon :component="BellRing" size="16" /> {{ selectedPool.name }} · 成员标的</h2>
              <p>共 {{ members.length }} 个标的，行情为当前只读观察快照</p>
            </div>
          </header>

          <form class="pools-member-form" @submit.prevent="addMember">
            <label class="pools-field">类型
              <select v-model="memberForm.kind" data-testid="member-kind-select">
                <option v-for="kind in KIND_OPTIONS" :key="kind" :value="kind">{{ KIND_LABELS[kind] }}</option>
              </select>
            </label>
            <label class="pools-field">交易所
              <select v-model="memberForm.venue" :disabled="memberKindIsSecurity" data-testid="member-venue-select">
                <option v-for="venue in VENUE_OPTIONS" :key="venue" :value="venue">{{ VENUE_LABELS[venue] }}</option>
              </select>
            </label>
            <label class="pools-field grow">标的代码
              <input
                v-model.trim="memberForm.symbol"
                maxlength="40"
                :list="memberKindIsContract ? 'pool-contract-options' : undefined"
                :placeholder="memberKindIsSecurity ? '如 CN:600519 / HK:00700 / US:AAPL' : memberKindIsContract ? '输入代码筛选，如 AAPLUSDT / MUUSDT' : '如 BTCUSDT / ETHUSDT'"
                data-testid="member-symbol-input"
              >
            </label>
            <NButton class="pools-member-add" type="primary" size="small" :loading="addingMember" attr-type="submit" data-testid="member-add-btn">
              <template #icon><NIcon :component="Plus" /></template>
              添加标的
            </NButton>
            <small v-if="memberKindIsContract" class="pools-sub pools-member-hint" data-testid="member-contract-hint">
              <template v-if="memberContractOptions.length">已加载 {{ memberContractOptions.length }} 个 {{ VENUE_LABELS[memberForm.venue] }} 合约，可直接输入代码筛选</template>
              <template v-else-if="contractLoading[memberForm.venue]">正在加载 {{ VENUE_LABELS[memberForm.venue] }} 合约列表…</template>
              <template v-else>可直接输入合约代码（合约列表暂不可用，可稍后刷新重试）</template>
            </small>
            <datalist v-if="memberKindIsContract" id="pool-contract-options">
              <option v-for="symbol in memberContractOptions" :key="symbol" :value="symbol" />
            </datalist>
          </form>

          <div v-if="members.length" class="table-scroll">
            <table class="data-table pools-table">
              <thead>
                <tr>
                  <th>标的</th>
                  <th>类型 / 交易所</th>
                  <th>现价</th>
                  <th>5m</th>
                  <th>1h</th>
                  <th>24h</th>
                  <th>资金费率</th>
                  <th>24h 成交额</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="member in members" :key="member.id" data-testid="member-row">
                  <td>
                    <strong>{{ memberPrimaryName(member) }}</strong>
                    <small v-if="memberCode(member)" class="pools-sub">{{ memberCode(member) }}</small>
                  </td>
                  <td>{{ kindText(member.kind) }}<small v-if="member.venue" class="pools-sub">{{ venueText(member.venue) }}</small></td>
                  <td>{{ priceText(member.quote?.price) }}</td>
                  <td :class="changeClass(member.quote?.change_5m)">{{ pctText(member.quote?.change_5m) }}</td>
                  <td :class="changeClass(member.quote?.change_1h)">{{ pctText(member.quote?.change_1h) }}</td>
                  <td :class="changeClass(member.quote?.change_24h)">{{ pctText(member.quote?.change_24h) }}</td>
                  <td>{{ pctText(member.quote?.funding_rate) }}</td>
                  <td>{{ amountText(member.quote?.volume_24h) }}</td>
                  <td>
                    <NButton size="tiny" :loading="busyId === member.id" data-testid="member-remove-btn" @click="removeMember(member)">
                      <template #icon><NIcon :component="Trash2" /></template>
                      移除
                    </NButton>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <div v-else class="pools-empty-inline">
            <p>该标的池还没有成员。可添加 Bitget / 币安永续合约、加密现货，或证券主数据中已维护的股票/ETF。</p>
          </div>
        </section>

        <section class="panel pools-section">
          <header class="pools-panel-head">
            <div>
              <h2><NIcon :component="BellRing" size="16" /> 监控规则</h2>
              <p>任一/全部条件满足时触发，冷却时间与静默时段内不重复推送</p>
            </div>
            <NButton type="primary" size="small" data-testid="rule-open-create-btn" @click="openCreateRule">
              <template #icon><NIcon :component="Plus" /></template>
              新建规则
            </NButton>
          </header>

          <div v-if="rules.length" class="table-scroll">
            <table class="data-table pools-table pools-rule-table">
              <thead>
                <tr>
                  <th>规则名称</th>
                  <th>触发条件</th>
                  <th>冷却 / 静默</th>
                  <th>推送渠道</th>
                  <th>状态</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="rule in rules" :key="rule.id" data-testid="rule-row">
                  <td class="pools-rule-name"><strong>{{ rule.name }}</strong></td>
                  <td class="pools-rule-conditions">
                    <span class="pools-badge">{{ MATCH_MODE_LABELS[rule.match_mode] }}</span>
                    <div class="pools-condition-list" data-testid="rule-conditions">
                      <span v-for="(condition, index) in rule.conditions" :key="index" class="pools-condition-chip">{{ conditionText(condition) }}</span>
                    </div>
                  </td>
                  <td>
                    {{ rule.cooldown_seconds > 0 ? `冷却 ${rule.cooldown_seconds} 秒` : '不冷却' }}
                    <small v-if="quietText(rule)" class="pools-sub">静默 {{ quietText(rule) }}（北京时间）</small>
                  </td>
                  <td class="pools-rule-channels">{{ describeRuleChannels(rule) }}</td>
                  <td class="pools-rule-status">
                    <span class="pools-pill" :class="rule.enabled ? 'on' : 'off'">
                      {{ rule.enabled ? '已启用' : '已停用' }}
                    </span>
                    <small v-if="rule.last_status" class="pools-sub pools-nowrap">
                      {{ RULE_STATUS_LABELS[rule.last_status] || rule.last_status }}
                      <template v-if="rule.last_triggered_at"> · {{ beijingCompact(rule.last_triggered_at) }}</template>
                    </small>
                  </td>
                  <td class="pools-rule-actions">
                    <div class="pools-row-actions">
                      <NButton size="tiny" :loading="busyId === rule.id && busyAction === 'toggle'" @click="toggleRule(rule)">
                        {{ rule.enabled ? '停用' : '启用' }}
                      </NButton>
                      <NButton size="tiny" :loading="busyId === rule.id && busyAction === 'preview'" data-testid="rule-preview-btn" @click="runPreview(rule)">
                        <template #icon><NIcon :component="Eye" /></template>
                        检查
                      </NButton>
                      <NButton size="tiny" @click="openEditRule(rule)">编辑</NButton>
                      <NButton size="tiny" :loading="busyId === rule.id && busyAction === 'remove'" data-testid="rule-delete-btn" title="删除规则" aria-label="删除规则" @click="removeRule(rule)">
                        <template #icon><NIcon :component="Trash2" /></template>
                      </NButton>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <div v-else class="pools-empty-inline">
            <p>尚未配置监控规则。规则仅在启用后由 Worker 实时评估，未启用时不会发送通知。</p>
          </div>

          <div v-if="preview" class="pools-preview" data-testid="preview-box">
            <div class="pools-preview-head">
              <strong>即时检查结果 · 命中 {{ preview.matched_count }} / {{ preview.member_count }} 个标的</strong>
              <span>{{ beijingTime(preview.checked_at) }}</span>
              <NButton size="tiny" @click="preview = null">关闭</NButton>
            </div>
            <div v-if="preview.items.length" class="table-scroll">
              <table class="data-table pools-table">
                <thead>
                  <tr>
                    <th>标的</th>
                    <th>现价</th>
                    <th>5m</th>
                    <th>1h</th>
                    <th>24h</th>
                    <th>命中条件</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="item in preview.items" :key="item.item_key" data-testid="preview-row">
                    <td><strong>{{ item.display_name }}</strong></td>
                    <td>{{ item.price }}</td>
                    <td>{{ item.change_5m }}</td>
                    <td>{{ item.change_1h }}</td>
                    <td>{{ item.change_24h }}</td>
                    <td>{{ item.matched.map(m => m.text || m.value || '').join('；') }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p v-else class="pools-empty-inline">按当前行情快照，该规则未命中任何标的（不会写入状态或发送通知）。</p>
          </div>
        </section>

        <section class="panel pools-section">
          <header class="pools-panel-head">
            <div>
              <h2><NIcon :component="BellRing" size="16" /> 触发历史</h2>
              <p>共 {{ eventTotal }} 条，展示最近 20 条；点击行可展开命中详情</p>
            </div>
          </header>
          <div v-if="events.length" class="table-scroll">
            <table class="data-table pools-table">
              <thead>
                <tr>
                  <th>触发时间</th>
                  <th>规则</th>
                  <th>命中标的</th>
                  <th>数量</th>
                  <th>首条命中条件</th>
                </tr>
              </thead>
              <tbody>
                <template v-for="event in events" :key="event.id">
                  <tr class="pools-event-row" data-testid="event-row" @click="toggleEvent(event)">
                    <td>{{ beijingTime(event.created_at) }}</td>
                    <td><strong>{{ eventRuleName(event) }}</strong></td>
                    <td>{{ event.symbols_summary }}</td>
                    <td>{{ event.item_count }}</td>
                    <td>{{ matchedText(event) }}</td>
                  </tr>
                  <tr v-if="expandedEventId === event.id" class="pools-event-detail">
                    <td colspan="5">
                      <p class="pools-event-title">{{ event.title }}</p>
                      <div class="table-scroll">
                        <table class="data-table pools-table">
                          <thead>
                            <tr>
                              <th>标的</th>
                              <th>现价</th>
                              <th>1h</th>
                              <th>24h</th>
                              <th>命中条件</th>
                            </tr>
                          </thead>
                          <tbody>
                            <tr v-for="item in event.items" :key="item.item_key">
                              <td>{{ item.display_name }}</td>
                              <td>{{ item.price }}</td>
                              <td>{{ item.change_1h }}</td>
                              <td>{{ item.change_24h }}</td>
                              <td>{{ item.matched.map(m => m.text || m.value || '').join('；') }}</td>
                            </tr>
                          </tbody>
                        </table>
                      </div>
                    </td>
                  </tr>
                </template>
              </tbody>
            </table>
          </div>
          <div v-else class="pools-empty-inline">
            <p>暂无触发记录。规则启用后，满足条件的标的会聚合成一条通知并记录在这里。</p>
          </div>
        </section>
      </div>
      <div v-else class="panel pools-placeholder">
        <p>请选择或创建一个标的池，开始配置成员与实时监控规则。</p>
      </div>
    </div>

    <!-- 新建 / 编辑标的池弹窗 -->
    <div v-if="poolModalOpen" class="pools-modal-backdrop" data-testid="pool-editor-modal" @click.self="closePoolModal">
      <section class="pools-modal-card" role="dialog" aria-modal="true" :aria-label="poolEditingId ? '编辑标的池' : '新建标的池'">
        <header class="pools-modal-head">
          <h3>{{ poolEditingId ? '编辑标的池' : '新建标的池' }}</h3>
          <button type="button" class="pools-close-btn" aria-label="关闭弹窗" @click="closePoolModal">
            <NIcon :component="X" size="18" />
          </button>
        </header>
        <NAlert v-if="error" type="error" title="保存失败" class="pools-alert">{{ error }}</NAlert>
        <form class="pools-form" @submit.prevent="submitPool">
          <label>标的池名称
            <input v-model.trim="poolForm.name" required maxlength="80" placeholder="例如：核心观察池 / 高波动合约池" data-testid="pool-name-input">
          </label>
          <label>描述（可选）
            <input v-model.trim="poolForm.description" maxlength="200" placeholder="例如：重点关注的美股 RWA 与主流币" data-testid="pool-desc-input">
          </label>
          <div class="pools-form-foot">
            <NButton size="small" :disabled="saving" @click="closePoolModal">取消</NButton>
            <NButton type="primary" size="small" :loading="saving" attr-type="submit" data-testid="pool-save-btn">
              {{ poolEditingId ? '保存修改' : '确认创建' }}
            </NButton>
          </div>
        </form>
      </section>
    </div>

    <!-- 新建 / 编辑监控规则弹窗 -->
    <div v-if="ruleModalOpen" class="pools-modal-backdrop" data-testid="rule-editor-modal" @click.self="closeRuleModal">
      <section class="pools-modal-card wide" role="dialog" aria-modal="true" :aria-label="ruleEditingId ? '编辑监控规则' : '新建监控规则'">
        <header class="pools-modal-head">
          <h3>{{ ruleEditingId ? '编辑监控规则' : '新建监控规则' }}</h3>
          <button type="button" class="pools-close-btn" aria-label="关闭弹窗" @click="closeRuleModal">
            <NIcon :component="X" size="18" />
          </button>
        </header>
        <NAlert v-if="error" type="error" title="保存失败" class="pools-alert">{{ error }}</NAlert>
        <form class="pools-form" @submit.prevent="submitRule">
          <div class="pools-grid">
            <label>规则名称
              <input v-model.trim="ruleForm.name" required maxlength="80" placeholder="例如：1 小时合约异动" data-testid="rule-name-input">
            </label>
            <label>匹配方式
              <select v-model="ruleForm.match_mode" data-testid="rule-match-mode">
                <option value="ANY">{{ MATCH_MODE_LABELS.ANY }}</option>
                <option value="ALL">{{ MATCH_MODE_LABELS.ALL }}</option>
              </select>
            </label>
            <label>冷却时间（秒，同一标的触发后多少秒内不重复提醒）
              <input v-model.number="ruleForm.cooldown_seconds" type="number" min="0" max="86400" step="1">
            </label>
            <label>静默开始（北京时间 HH:MM，可选）
              <input v-model.trim="quietStartInput" placeholder="如 01:00" data-testid="rule-quiet-start">
            </label>
            <label>静默结束（北京时间 HH:MM，可选）
              <input v-model.trim="quietEndInput" placeholder="如 08:00" data-testid="rule-quiet-end">
            </label>
          </div>

          <fieldset class="pools-conditions">
            <legend>触发条件（1–5 个，任一/全部满足即触发）</legend>
            <div v-for="(condition, index) in ruleForm.conditions" :key="index" class="pools-condition-row" data-testid="rule-condition-row">
              <select
                v-model="condition.type"
                aria-label="条件类型"
                data-testid="rule-condition-type"
                @change="onConditionTypeChange(condition)"
              >
                <option v-for="type in CONDITION_OPTIONS" :key="type" :value="type">{{ CONDITION_LABELS[type] }}</option>
              </select>
              <select
                v-if="condition.type.startsWith('CHANGE_')"
                v-model="condition.window"
                aria-label="统计窗口"
                data-testid="rule-condition-window"
              >
                <option v-for="window in WINDOW_OPTIONS" :key="window" :value="window">{{ WINDOW_LABELS[window] }}</option>
              </select>
              <input
                v-model.trim="condition.threshold"
                aria-label="阈值"
                placeholder="阈值"
                data-testid="rule-condition-threshold"
              >
              <span class="pools-unit">{{ condition.type.startsWith('CHANGE_') || condition.type.startsWith('FUNDING_RATE') ? '%' : condition.type === 'VOLUME24H_ABOVE' ? 'U' : '' }}</span>
              <NButton size="tiny" :disabled="ruleForm.conditions.length <= 1" @click="removeCondition(index)">
                <template #icon><NIcon :component="Trash2" /></template>
              </NButton>
            </div>
            <NButton size="tiny" :disabled="ruleForm.conditions.length >= 5" data-testid="rule-add-condition-btn" @click="addCondition">
              <template #icon><NIcon :component="Plus" /></template>
              添加条件
            </NButton>
          </fieldset>

          <fieldset class="pools-checks">
            <legend>推送渠道（从已建通知渠道列表中自由多选）</legend>
            <label v-for="ch in channelInstances" :key="ch.id" class="pools-check" :class="{ muted: !ch.enabled }">
              <input
                type="checkbox"
                :disabled="!ch.enabled"
                :checked="ruleForm.channel_ids.includes(ch.id)"
                @change="toggleChannelId(ch.id)"
              >
              <span>{{ ch.name }} <small>({{ channelTypeLabels[ch.channel_type] }})</small></span>
            </label>
            <label class="pools-check">
              <input v-model="ruleForm.include_in_app" type="checkbox" data-testid="rule-include-in-app">
              <span>站内通知</span>
            </label>
            <small v-if="!channelInstances.length" class="pools-sub">请先在「通知渠道」页添加外部通知渠道。</small>
          </fieldset>

          <div class="pools-form-foot">
            <label class="pools-check">
              <input v-model="ruleForm.enabled" type="checkbox" data-testid="rule-enabled">
              <span>保存后立即启用实时监控</span>
            </label>
            <div class="pools-row-actions">
              <NButton size="small" :disabled="saving" @click="closeRuleModal">取消</NButton>
              <NButton type="primary" size="small" :loading="saving" attr-type="submit" data-testid="rule-save-btn">
                {{ ruleEditingId ? '保存修改' : '确认创建' }}
              </NButton>
            </div>
          </div>
        </form>
      </section>
    </div>
  </div>
</template>

<style scoped>
.pools-page { min-width: 0; display: grid; gap: 16px; }
.pools-head-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.pools-alert { margin-bottom: 4px; }
.pools-layout { display: grid; grid-template-columns: minmax(220px, 280px) minmax(0, 1fr); gap: 18px; align-items: start; }
@media (max-width: 900px) { .pools-layout { grid-template-columns: minmax(0, 1fr); } }
.pools-sidebar { padding: 16px; display: grid; gap: 12px; }
.pools-main { display: grid; gap: 18px; min-width: 0; }
.pools-section { padding: 16px; display: grid; gap: 12px; min-width: 0; }
.pools-panel-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.pools-panel-head h2 { margin: 0; font-size: 14px; font-weight: 600; color: #0f172a; display: flex; align-items: center; gap: 6px; }
.pools-panel-head p { margin: 4px 0 0; font-size: 12px; color: #64748b; }
.pools-pool-list { display: grid; gap: 8px; }
.pools-pool-item { display: grid; gap: 4px; border: 1px solid #e2e8f0; background: #fff; border-radius: 9px; padding: 8px 10px; }
.pools-pool-item:hover { border-color: #bfdbfe; background: #f8fbff; }
.pools-pool-item.active { border-color: #2563eb; background: #eff6ff; }
.pools-pool-select { display: grid; gap: 4px; text-align: left; border: 0; background: transparent; padding: 2px; cursor: pointer; color: #1e293b; font: inherit; }
.pools-pool-select strong { font-size: 13px; }
.pools-pool-select small { font-size: 11.5px; color: #64748b; }
.pools-pool-actions { display: flex; gap: 6px; margin-top: 2px; }
.pools-link { border: 1px solid #dbe4f0; background: #fff; padding: 2px 8px; border-radius: 6px; font: inherit; font-size: 11.5px; line-height: 1.5; color: #2563eb; cursor: pointer; }
.pools-link:hover { border-color: #bfdbfe; background: #eff6ff; }
.pools-link.danger { color: #b91c1c; }
.pools-link.danger:hover { border-color: #fecaca; background: #fef2f2; }
.pools-empty, .pools-empty-inline { color: #64748b; font-size: 12.5px; }
.pools-empty { display: grid; gap: 10px; justify-items: center; padding: 18px 8px; text-align: center; }
.pools-empty-inline { padding: 12px 4px; }
.pools-empty-inline p { margin: 0; }
.pools-placeholder { padding: 40px 20px; text-align: center; color: #64748b; font-size: 13px; }
.pools-member-form { display: grid; grid-template-columns: minmax(128px, max-content) minmax(96px, max-content) minmax(200px, 1fr) auto; align-items: end; gap: 4px 10px; }
.pools-member-form .pools-field { display: grid; gap: 4px; font-size: 12px; color: #334155; min-width: 0; }
.pools-member-form .pools-field.grow { min-width: 0; }
.pools-member-form input, .pools-member-form select { height: 34px; padding: 7px 9px; border: 1px solid #cbd5e1; border-radius: 7px; font-size: 13px; background: #fff; color: #0f172a; box-sizing: border-box; }
.pools-member-form .pools-member-add { align-self: end; }
.pools-member-hint { grid-column: 3 / -1; margin: 0; }
@media (max-width: 720px) {
  .pools-member-form { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
  .pools-member-form .pools-field.grow { grid-column: 1 / -1; }
  .pools-member-form .pools-member-add { grid-column: 1 / -1; justify-self: start; }
  .pools-member-hint { grid-column: 1 / -1; }
}
.pools-table { width: 100%; border-collapse: collapse; }
.pools-table th, .pools-table td { text-align: left; padding: 9px 8px; border-bottom: 1px solid #e6ebf1; font-size: 12.5px; vertical-align: middle; white-space: nowrap; }
.pools-table th { font-size: 11.5px; color: #64748b; font-weight: 600; background: #f8fafc; }
.pools-table td.up { color: #dc2626; font-weight: 600; }
.pools-table td.down { color: #16a34a; font-weight: 600; }
.pools-sub { display: block; margin-top: 2px; font-size: 11px; color: #64748b; font-weight: 400; white-space: normal; }
.pools-badge { display: inline-block; font-size: 11px; padding: 2px 7px; border-radius: 999px; background: #eef2ff; color: #3730a3; }
.pools-rule-table { min-width: 0; }
.pools-rule-table th, .pools-rule-table td { padding-left: 6px; padding-right: 6px; }
.pools-rule-table td { vertical-align: top; }
.pools-table td.pools-rule-name { white-space: normal; min-width: 150px; max-width: 180px; line-height: 1.45; }
.pools-table td.pools-rule-conditions { white-space: normal; min-width: 170px; max-width: 215px; }
.pools-condition-list { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 5px; }
.pools-condition-chip { display: inline-flex; align-items: center; padding: 1px 6px; border-radius: 6px; background: #f1f5f9; color: #334155; font-size: 11px; line-height: 1.6; white-space: nowrap; }
.pools-table td.pools-rule-channels { white-space: normal; word-break: keep-all; min-width: 110px; max-width: 150px; line-height: 1.45; }
.pools-table td.pools-rule-status { white-space: normal; min-width: 150px; }
.pools-table td .pools-sub.pools-nowrap { white-space: nowrap; }
.pools-table td.pools-rule-actions { white-space: nowrap; }
.pools-pill { display: inline-block; font-size: 11px; padding: 2px 8px; border-radius: 999px; }
.pools-pill.on { background: #dcfce7; color: #166534; }
.pools-pill.off { background: #f1f5f9; color: #475569; }
.pools-row-actions { display: flex; align-items: center; gap: 4px; flex-wrap: nowrap; }
.pools-preview { padding: 12px; border: 1px solid #bfdbfe; border-radius: 10px; background: #eff6ff; display: grid; gap: 8px; }
.pools-preview-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; font-size: 12px; color: #1e3a8a; }
.pools-event-row { cursor: pointer; }
.pools-event-row:hover { background: #f8fbff; }
.pools-event-detail td { background: #f8fafc; white-space: normal; }
.pools-event-title { margin: 0 0 8px; font-size: 12.5px; font-weight: 600; color: #0f172a; }
.pools-modal-backdrop { position: fixed; inset: 0; z-index: 1200; background: rgba(15, 23, 42, 0.45); display: flex; align-items: center; justify-content: center; padding: 16px; }
.pools-modal-card { width: min(560px, 100%); max-height: 90vh; overflow: auto; background: #fff; border-radius: 12px; border: 1px solid #dbe4f0; box-shadow: 0 20px 50px rgba(15, 23, 42, 0.2); padding: 18px 20px; display: grid; gap: 12px; }
.pools-modal-card.wide { width: min(720px, 100%); }
.pools-modal-head { display: flex; align-items: center; justify-content: space-between; }
.pools-modal-head h3 { margin: 0; font-size: 16px; color: #0f172a; }
.pools-close-btn { border: 0; background: transparent; color: #64748b; cursor: pointer; padding: 4px; border-radius: 6px; }
.pools-close-btn:hover { background: #f1f5f9; color: #0f172a; }
.pools-form { display: grid; gap: 12px; }
.pools-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
@media (max-width: 640px) { .pools-grid { grid-template-columns: 1fr; } }
.pools-grid label, .pools-form > label { display: grid; gap: 4px; font-size: 12px; color: #334155; }
.pools-grid input, .pools-grid select, .pools-form > label input, .pools-condition-row select, .pools-condition-row input { padding: 7px 9px; border: 1px solid #cbd5e1; border-radius: 7px; font-size: 13px; background: #fff; color: #0f172a; }
.pools-conditions, .pools-checks { border: 1px solid #e2e8f0; border-radius: 8px; padding: 8px 10px; margin: 0; display: grid; gap: 8px; }
.pools-conditions legend, .pools-checks legend { font-size: 12px; color: #475569; padding: 0 4px; }
.pools-condition-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.pools-condition-row input { width: 120px; }
.pools-unit { font-size: 12px; color: #64748b; min-width: 14px; }
.pools-checks { display: flex; flex-wrap: wrap; gap: 12px; }
.pools-check { display: inline-flex; align-items: center; gap: 6px; font-size: 13px; color: #1e293b; cursor: pointer; }
.pools-check.muted { opacity: 0.55; }
.pools-check small { color: #64748b; }
.pools-form-foot { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; padding-top: 8px; border-top: 1px solid #e2e8f0; }
</style>
