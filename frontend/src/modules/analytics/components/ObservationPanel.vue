<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { NButton, NIcon, NInput } from 'naive-ui'
import { RefreshCw, Trash2, Bookmark } from 'lucide-vue-next'
import { deleteObservation, listObservations, type StrategyObservation } from '../api'
import { ApiError, errorMessage } from '../../../shared/api/client'

const props = defineProps<{ refreshKey?: number }>()

const items = ref<StrategyObservation[]>([])
const total = ref(0)
const loading = ref(false)
const error = ref('')
const symbolFilter = ref('')
const pendingDelete = ref('')
const deleting = ref('')

const shown = computed(() => items.value)
const summary = computed(() => {
  if (!total.value) return '暂无观察记录'
  return `${total.value} 条记录${symbolFilter.value.trim() ? '（已按标的过滤）' : ''}`
})

const pnlClass = (raw: string | null | undefined) => {
  const value = Number(raw ?? 0)
  return value > 0 ? 'up-txt' : value < 0 ? 'down-txt' : ''
}

const fmtTime = (raw: string) => raw.replace('T', ' ').slice(0, 16)

const STRATEGY_LABELS: Record<string, string> = {
  ma_cross: '均线交叉',
  rsi_reversal: 'RSI 反转',
}

const strategyLabel = (item: StrategyObservation) =>
  STRATEGY_LABELS[item.strategy] ?? item.strategy

// 不同策略的生效参数不同：均线看快慢线，RSI 看周期与阈值。
const describeParams = (item: StrategyObservation) =>
  item.strategy === 'rsi_reversal'
    ? `RSI(${item.params.rsi_period}) ${item.params.oversold}/${item.params.overbought}`
    : `${item.params.fast}/${item.params.slow} 均线`

const describe = (item: StrategyObservation) =>
  item.label.trim() || `${item.symbol} · ${describeParams(item)}`

async function load() {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    const data = await listObservations({
      symbol: symbolFilter.value.trim() || undefined,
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
    await deleteObservation(id)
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
  <section class="panel business-panel ob-card" data-testid="observation-panel">
    <header class="an-card-head">
      <div>
        <h2>策略观察台账</h2>
        <p class="an-sub">
          保存即冻结当时算出来的结果：参数、区间与数据源一起落库，重跑会生成新记录而不是覆盖旧的。
          同一标的多次观察可直接对照，用来看策略在不同窗口下的漂移。
        </p>
      </div>
      <span class="tr-pill neutral">观察研究 · 不构成建议</span>
    </header>

    <div class="ob-toolbar">
      <NInput
        v-model:value="symbolFilter"
        size="small"
        clearable
        placeholder="按标的过滤，如 CN:600519"
        data-testid="observation-filter"
        @keyup.enter="load"
      />
      <NButton size="small" :loading="loading" data-testid="observation-refresh" @click="load">
        <template #icon><NIcon :component="RefreshCw" /></template>
        刷新
      </NButton>
      <span class="ob-count tr-num">{{ summary }}</span>
    </div>

    <p v-if="error" role="alert" class="an-error">台账加载失败：{{ error }}</p>

    <div v-if="shown.length" class="table-scroll">
      <table class="data-table ob-table">
        <thead>
          <tr>
            <th>时间</th>
            <th>标的 / 观察名</th>
            <th>参数</th>
            <th>区间</th>
            <th class="num">总收益</th>
            <th class="num">最大回撤</th>
            <th class="num">夏普</th>
            <th class="num">成交</th>
            <th>数据源</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in shown" :key="item.id" :data-testid="`observation-row-${item.id}`">
            <td class="tr-num">{{ fmtTime(item.created_at) }}</td>
            <td>
              <strong>{{ item.symbol }}</strong>
              <small>{{ strategyLabel(item) }} · {{ describe(item) }}</small>
            </td>
            <td class="tr-num">
              {{ describeParams(item) }}
              <small>{{ item.params.limit }} 根 · {{ item.params.adjustment }}</small>
            </td>
            <td class="tr-num">
              {{ item.from_date }} → {{ item.to_date }}
              <small>{{ item.bars_used }} 根</small>
            </td>
            <td class="tr-num" :class="pnlClass(item.metrics.total_return_pct)">
              {{ item.metrics.total_return_pct }}%
            </td>
            <td class="tr-num down-txt">-{{ item.metrics.max_drawdown_pct }}%</td>
            <td class="tr-num">{{ item.metrics.sharpe ?? '—' }}</td>
            <td class="tr-num">
              {{ item.metrics.trade_count }}
              <small v-if="item.open_position">期末持仓</small>
            </td>
            <td class="ob-source">{{ item.data_source }}</td>
            <td class="ob-actions">
              <template v-if="pendingDelete === item.id">
                <NButton
                  size="tiny"
                  type="error"
                  :loading="deleting === item.id"
                  :data-testid="`observation-confirm-${item.id}`"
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
                :data-testid="`observation-delete-${item.id}`"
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
      还没有观察记录。在上方回测面板跑出结果后点「保存为观察」，这里会留下可回溯的一行。
    </p>
  </section>
</template>

<style scoped>
.ob-card { display: grid; gap: 14px; align-content: start; }
.ob-toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.ob-toolbar > :first-child { flex: 1 1 220px; min-width: 180px; max-width: 320px; }
.ob-count { font-size: 12px; color: var(--tr-text-secondary); }
.ob-table th.num, .ob-table td.num { text-align: right; }
.ob-table td small { display: block; font-size: 11px; color: var(--tr-text-muted); }
.ob-source { font-size: 11px; color: var(--tr-text-muted); word-break: break-all; }
.ob-actions { white-space: nowrap; display: flex; gap: 4px; justify-content: flex-end; }
.up-txt { color: var(--tr-up) !important; }
.down-txt { color: var(--tr-down) !important; }
</style>
