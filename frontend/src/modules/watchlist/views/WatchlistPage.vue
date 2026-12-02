<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { NAlert, NButton } from 'naive-ui'
import { SecuritySearch } from '../../securities'
import { QuoteTable } from '../../market'
import GroupSummaryBar from '../../market/components/GroupSummaryBar.vue'
import { useSparklines } from '../../market/composables/useSparklines'
import { useAuthStore } from '../../auth'
import { createQuoteSubscription } from '../../market/stores/subscription'
import { listRules } from '../../alerts/api'
import type { AlertRule } from '../../alerts/types'
import { useWatchlistStore } from '../stores/watchlist'
import * as api from '../api'
import GroupList from '../components/GroupList.vue'
import MemberTable from '../components/MemberTable.vue'
import NextActionBoard from '../components/NextActionBoard.vue'
import WatchlistQuickAdd from '../components/WatchlistQuickAdd.vue'
const store = useWatchlistStore()
const busy = computed(() => store.loading || store.saving)
const subscription = createQuoteSubscription()
const { quotes, error: quoteError, stateLabel } = subscription
// 分组概览与迷你走势只读取当前分组成员报价，不额外请求上游行情。
const auth = useAuthStore()
const boardSymbols = computed(() => quotes.value.map(item => item.symbol))
const { items: sparklineItems, error: sparklineError } = useSparklines(
  boardSymbols,
  computed(() => auth.authenticated && boardSymbols.value.length > 0),
)
watch(() => store.selected, () => subscription.stop(), { flush: 'sync' })
watch(() => store.items, () => subscription.subscribe(store.items.map(item => item.security.symbol)), { flush: 'sync' })
window.addEventListener('auth:cleared', subscription.stop)
// 预警规则只用来判断「下一步」里是否已有规则覆盖；读取失败不阻塞报价与成员管理。
const rules = ref<AlertRule[]>([])
const ruleCounts = computed(() => {
  const counts: Record<string, number> = {}
  for (const rule of rules.value) {
    if (rule.enabled) counts[rule.symbol] = (counts[rule.symbol] || 0) + 1
  }
  return counts
})
async function loadRules() {
  try {
    const data = await listRules()
    rules.value = data.items
  } catch {
    rules.value = []
  }
}
onMounted(() => { void store.load(); void loadRules() })
onBeforeUnmount(() => { window.removeEventListener('auth:cleared', subscription.stop); subscription.stop(); store.clear() })
</script>
<template>
  <div class="business-page">
    <section class="page-heading">
      <div>
        <div class="eyebrow">WATCHLIST</div>
        <h1>自选股</h1>
        <p>管理股票域（CN / HK / US）关注证券与观察备注，共享报价自动读取；延迟状态未知，如需条件提醒请前往「预警与通知」（实时风控未启用）。</p>
      </div>
      <div class="toolbar">
        <RouterLink class="watchlist-sec-link" to="/securities">证券主数据</RouterLink>
        <NButton :loading="store.loading" :disabled="busy" @click="store.load()">刷新列表</NButton>
      </div>
    </section>
    <NAlert v-if="store.error" type="error">{{ store.error }}</NAlert>
    <div class="watchlist-grid">
      <GroupList :groups="store.groups" :selected="store.selected" :busy="busy" @select="store.select" @create="name => store.mutate(() => api.createGroup(name))" @rename="(id,name) => store.mutate(() => api.renameGroup(id,name))" @remove="id => store.mutate(() => api.deleteGroup(id))" @order="(index,direction) => store.reorder('groups',index,direction)" />
      <section class="panel business-panel">
        <h2>{{ store.groups.find(group => group.id === store.selected)?.name || '分组成员' }} <small>{{ store.items.length }} / 500</small></h2>
        <template v-if="store.selected !== null">
          <h3>观察报价</h3>
          <p class="muted">{{ stateLabel }}</p>
          <NAlert v-if="quoteError" type="warning">报价暂不可读，成员管理不受影响：{{ quoteError }}</NAlert>
          <GroupSummaryBar v-if="quotes.length" :quotes="quotes" label="当前分组概览" />
          <NextActionBoard v-if="quotes.length" :quotes="quotes" :rule-counts="ruleCounts" />
          <p v-if="sparklineError" class="muted sparkline-error">迷你走势读取失败：{{ sparklineError }}</p>
          <QuoteTable :quotes="quotes" :sparklines="sparklineItems" :sparkline-points="20" empty-text="添加证券后显示观察报价；失败或时效未知将明确标注。" />
          <p v-if="store.items.length > 50" class="muted">当前只观察前50个成员；完整列表仍可管理。</p>
          <h3 class="watchlist-manage-heading">添加与管理成员</h3>
          <WatchlistQuickAdd :group-id="store.selected" :disabled="busy || store.items.length >= 500" @added="() => void store.load(false)" />
          <SecuritySearch :key="store.selected" :disabled="busy || store.items.length >= 500" @select="security => store.mutate(() => api.addItem(store.selected!,security.id))" />
          <MemberTable :items="store.items" :groups="store.groups" :busy="busy" :loading="store.loading" @note="(id,note) => store.mutate(() => api.updateNote(id,note))" @move="(id,group) => store.mutate(() => api.moveItem(id,group))" @remove="id => store.mutate(() => api.deleteItem(id))" @order="(index,direction) => store.reorder('items',index,direction)" />
        </template>
        <div v-if="store.selected === null" class="small-empty">{{ store.loading ? '正在加载分组…' : store.error ? '分组加载失败，请刷新列表。' : '先创建一个自选分组，再按代码一键加入或搜索证券主数据添加成员。' }}</div>
      </section>
    </div>
  </div>
</template>
<style scoped>
.watchlist-sec-link { display: inline-block; padding: 6px 12px; border: 1px solid #2f6fd0; border-radius: 4px; color: #2f6fd0; background: #fff; font-size: 13px; text-decoration: none; white-space: nowrap; }
.watchlist-sec-link:hover { background: #2f6fd0; color: #fff; }
.sparkline-error { font-size: 12px; }
</style>
