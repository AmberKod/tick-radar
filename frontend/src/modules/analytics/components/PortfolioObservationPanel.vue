<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { NButton, NIcon, NSelect } from 'naive-ui'
import { RefreshCw, Trash2, Bookmark } from 'lucide-vue-next'
import {
  deletePortfolioObservation,
  listPortfolioObservations,
  type PortfolioObservation,
} from '../api'
import { ApiError, errorMessage } from '../../../shared/api/client'

const props = defineProps<{ refreshKey?: number }>()

const items = ref<PortfolioObservation[]>([])
const total = ref(0)
const loading = ref(false)
const error = ref('')
const rebalanceFilter = ref<string | null>(null)
const pendingDelete = ref('')
const deleting = ref('')

const REBALANCE_OPTIONS = [
  { label: '全部再平衡频率', value: '' },
  { label: '仅建仓一次', value: 'none' },
  { label: '每周', value: 'weekly' },
  { label: '每月', value: 'monthly' },
  { label: '每季度', value: 'quarterly' },
]

const REBALANCE_LABELS: Record<string, string> = {
  none: '仅建仓一次',
  weekly: '每周',
  monthly: '每月',
  quarterly: '每季度',
}

const WEIGHT_MODE_LABELS: Record<string, string> = {
  signal: '信号驱动',
  static: '固定权重',
}

const STRATEGY_LABELS: Record<string, string> = {
  ma_cross: '均线交叉',
  rsi_reversal: 'RSI 反转',
}

const summary = computed(() => {
  if (!total.value) return '暂无组合观察记录'
  return `${total.value} 条记录${rebalanceFilter.value ? '（已按再平衡频率过滤）' : ''}`
})

const pnlClass = (raw: string | null | undefined) => {
  const value = Number(raw ?? 0)
  return value > 0 ? 'up-txt' : value < 0 ? 'down-txt' : ''
}

const fmtTime = (raw: string) => raw.replace('T', ' ').slice(0, 16)

// 组合的「配置」是标的与权重的一组，必须完整显示，否则两条记录看起来一模一样。
// 异构组合还要标出哪些标的单独指定了策略，否则「均线 + RSI」看起来像纯均线。
const describeLegs = (item: PortfolioObservation) =>
  item.legs
    .map(leg => {
      const base = `${leg.symbol} ${Math.round(Number(leg.weight) * 100)}%`
      return leg.strategy && leg.strategy !== item.strategy
        ? `${base}（${STRATEGY_LABELS[leg.strategy] ?? leg.strategy}）`
        : base
    })
    .join(' / ')

// 逐标的策略可能不同，口径栏不能用记录级的默认策略冒充整体策略。
const itemStrategyLabel = (item: PortfolioObservation) => {
  const names = [...new Set(item.assets.map(asset => asset.strategy))]
  // 明细缺失时退回记录级策略，避免口径栏整列空白。
  if (!names.length) names.push(item.strategy)
  return names.map(name => STRATEGY_LABELS[name] ?? name).join(' + ')
}

const describe = (item: PortfolioObservation) =>
  item.label.trim() || `${itemStrategyLabel(item)} · ${describeLegs(item)}`

async function load() {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    const data = await listPortfolioObservations({
      rebalance: rebalanceFilter.value || undefined,
      limit: 100,
    })
    items.value = data.items
    total.value = data.total
  } catch (cause) {
    items.value = []
    total.value = 0
    error.value =
      cause instanceof ApiError
        ? `${cause.message}（${cause.code}；请求 ID：${cause.requestId}）`
        : errorMessage(cause)
  } finally {
    loading.value = false
  }
}

async function remove(id: string) {
  if (deleting.value) return
  deleting.value = id
  error.value = ''
  try {
    await deletePortfolioObservation(id)
    pendingDelete.value = ''
    await load()
  } catch (cause) {
    error.value =
      cause instanceof ApiError
        ? `${cause.message}（${cause.code}；请求 ID：${cause.requestId}）`
        : errorMessage(cause)
  } finally {
    deleting.value = ''
  }
}

onMounted(load)
// 保存成功后由父级递增 key，触发重新拉取；不靠本地猜测插入顺序。
watch(() => props.refreshKey, load)
</script>

<template>
  <section class="panel business-panel po-card" data-testid="portfolio-observation-panel">
    <header class="an-card-head">
      <div>
        <h2>组合观察台账</h2>
        <p class="an-sub">
          保存即冻结当时的配置与结果：目标权重、再平衡频率、逐标的贡献与基准一起落库，
          重跑会生成新记录而不是覆盖旧的。同一批配置可并排对照，用来看不同标的组合与再平衡频率的差异。
        </p>
      </div>
      <span class="tr-pill neutral">观察研究 · 不构成建议</span>
    </header>

    <div class="po-toolbar">
      <NSelect
        v-model:value="rebalanceFilter"
        size="small"
        :options="REBALANCE_OPTIONS"
        data-testid="portfolio-observation-filter"
      />
      <NButton size="small" :loading="loading" data-testid="portfolio-observation-refresh" @click="load">
        <template #icon><NIcon :component="RefreshCw" /></template>
        刷新
      </NButton>
      <span class="po-count tr-num">{{ summary }}</span>
    </div>

    <p v-if="error" role="alert" class="an-error">台账加载失败：{{ error }}</p>

    <div v-if="items.length" class="table-scroll">
      <table class="data-table po-table">
        <thead>
          <tr>
            <th>时间</th>
            <th>配置 / 观察名</th>
            <th>口径</th>
            <th>区间</th>
            <th class="num">总收益</th>
            <th class="num">最大回撤</th>
            <th class="num">夏普</th>
            <th class="num">超额</th>
            <th class="num">换手</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in items" :key="item.id" :data-testid="`portfolio-observation-row-${item.id}`">
            <td class="tr-num">{{ fmtTime(item.created_at) }}</td>
            <td>
              <strong>{{ describe(item) }}</strong>
              <small>{{ describeLegs(item) }}</small>
            </td>
            <td class="tr-num">
              {{ itemStrategyLabel(item) }} ·
              {{ WEIGHT_MODE_LABELS[item.weight_mode] ?? item.weight_mode }}
              <small>
                {{ REBALANCE_LABELS[item.rebalance] ?? item.rebalance }} ·
                再平衡 {{ item.metrics.rebalance_count }} 次 · {{ item.params.adjustment }}
              </small>
            </td>
            <td class="tr-num">
              {{ item.from_date }} → {{ item.to_date }}
              <small>{{ item.trading_days }} 个交易日</small>
            </td>
            <td class="tr-num" :class="pnlClass(item.metrics.total_return_pct)">
              {{ item.metrics.total_return_pct }}%
            </td>
            <td class="tr-num down-txt">-{{ item.metrics.max_drawdown_pct }}%</td>
            <td class="tr-num">{{ item.metrics.sharpe ?? '—' }}</td>
            <td class="tr-num" :class="pnlClass(item.benchmark.excess_pct)">
              {{ item.benchmark.excess_pct }}%
            </td>
            <td class="tr-num">{{ item.metrics.turnover_pct == null ? '—' : `${item.metrics.turnover_pct}%` }}</td>
            <td class="po-actions">
              <template v-if="pendingDelete === item.id">
                <NButton
                  size="tiny"
                  type="error"
                  :loading="deleting === item.id"
                  :data-testid="`portfolio-observation-confirm-${item.id}`"
                  @click="remove(item.id)"
                >
                  确认删除
                </NButton>
                <NButton size="tiny" quaternary @click="pendingDelete = ''">取消</NButton>
              </template>
              <NButton
                v-else
                size="tiny"
                quaternary
                :data-testid="`portfolio-observation-delete-${item.id}`"
                @click="pendingDelete = item.id"
              >
                <template #icon><NIcon :component="Trash2" /></template>
              </NButton>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <p v-else-if="!loading" class="an-empty">
      <NIcon :component="Bookmark" size="16" />
      还没有组合观察记录。在上方组合回测面板跑出结果后点「保存为观察」，这里会留下可对照的一行。
    </p>
  </section>
</template>

<style scoped>
.po-card { display: grid; gap: 14px; align-content: start; }
.po-toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.po-toolbar > :first-child { min-width: 180px; max-width: 220px; }
.po-count { font-size: 12px; color: var(--tr-text-secondary); }
.po-table th.num, .po-table td.num { text-align: right; }
.po-table td small { display: block; font-size: 11px; color: var(--tr-text-muted); }
.po-actions { white-space: nowrap; display: flex; gap: 4px; justify-content: flex-end; }
.up-txt { color: var(--tr-up) !important; }
.down-txt { color: var(--tr-down) !important; }
</style>
