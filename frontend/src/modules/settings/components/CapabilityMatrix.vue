<script setup lang="ts">
import { computed } from 'vue'
import { NIcon } from 'naive-ui'
import { Layers } from 'lucide-vue-next'
import type { CapabilitiesResponse, CapabilityStatus } from '../../market/types'

const props = defineProps<{ capabilities: CapabilitiesResponse | null }>()

const marketLabels: Record<string, string> = { CN: '沪深京', HK: '港股', US: '美股', CX: '币股' }
const priorityLabels: Record<string, string> = {
  'cn.realtime': '沪深实时报价',
  'hk.realtime': '港股实时报价',
  'us.realtime': '美股实时报价',
  'daily.generic': '日线 K 线',
  'cn.minute': '沪深 15 分钟',
  'hk.minute': '港股 15 分钟',
  'us.minute': '美股 15 分钟',
  'cx.quote': '币股报价',
  'cx.kline': '币股 K 线',
}

const statusMeta: Record<CapabilityStatus, { cls: string; text: string }> = {
  ok: { cls: 'down', text: '可用' },
  degraded: { cls: 'warn', text: '降级' },
  unknown: { cls: 'neutral', text: '未知' },
  unconfigured: { cls: 'neutral', text: '未配置' },
  unavailable: { cls: 'up', text: '不可用' },
}

function statusOf(status: CapabilityStatus) {
  return statusMeta[status] || { cls: 'neutral', text: status }
}

const providerLabels = computed(() => {
  const map: Record<string, string> = {}
  for (const provider of props.capabilities?.providers || []) map[provider.name] = provider.label
  return map
})

const providerName = (name: string) => providerLabels.value[name] || name

const activeProviderCount = computed(
  () => (props.capabilities?.providers || []).filter(item => item.enabled && item.configured).length,
)

const degradedDatasets = computed(
  () => (props.capabilities?.datasets || []).filter(item => item.status === 'degraded' || item.status === 'unavailable').length,
)
</script>

<template>
  <section class="panel business-panel set-card" data-testid="settings-capabilities">
    <header class="set-card-head">
      <div class="set-title-row">
        <NIcon :component="Layers" size="18" class="set-icon" />
        <div>
          <h2>数据能力矩阵（数据集 × 市场）</h2>
          <p class="set-sub">只从配置与进程内熔断快照推导，构建过程不发起任何上游请求</p>
        </div>
      </div>
      <span class="tr-pill" :class="degradedDatasets ? 'warn' : 'down'">
        {{ degradedDatasets ? `${degradedDatasets} 类数据集需关注` : '全部数据集无降级' }}
      </span>
    </header>

    <div v-if="capabilities" class="cap-grid">
      <article
        v-for="dataset in capabilities.datasets"
        :key="dataset.name"
        class="cap-card"
        :data-testid="`cap-dataset-${dataset.name}`"
      >
        <div class="task-top">
          <strong>{{ dataset.label }}</strong>
          <span class="tr-pill" :class="statusOf(dataset.status).cls">{{ statusOf(dataset.status).text }}</span>
        </div>
        <ul class="cap-markets">
          <li
            v-for="entry in dataset.markets"
            :key="entry.market"
            class="cap-market"
            :data-testid="`cap-market-${dataset.name}-${entry.market}`"
          >
            <span class="cap-market-head">
              <em>{{ marketLabels[entry.market] || entry.market }}</em>
              <span class="tr-pill" :class="statusOf(entry.status).cls">{{ statusOf(entry.status).text }}</span>
            </span>
            <span class="cap-source">{{ entry.source ? providerName(entry.source) : '无可用源' }}</span>
            <small v-if="entry.note" class="cap-note">{{ entry.note }}</small>
          </li>
        </ul>
      </article>
    </div>
    <p v-else class="set-muted">正在读取数据能力矩阵…</p>

    <div v-if="capabilities" class="cap-priorities">
      <div class="cap-prio-head">
        <strong>当前生效的源优先级</strong>
        <span class="set-muted">已配置且未熔断的源才会出现在顺序中（{{ activeProviderCount }} / {{ capabilities.providers.length }} 源就绪）</span>
      </div>
      <ul class="cap-prio-list">
        <li v-for="item in capabilities.priorities" :key="item.name">
          <span class="cap-prio-name">{{ priorityLabels[item.name] || item.name }}</span>
          <span class="cap-prio-order">
            <template v-if="item.order.length">
              <span v-for="(source, index) in item.order" :key="source" class="cap-prio-source">
                {{ providerName(source) }}<i v-if="index < item.order.length - 1">→</i>
              </span>
            </template>
            <span v-else class="cap-prio-empty">无可尝试源</span>
          </span>
        </li>
      </ul>
    </div>

    <p class="set-tip">
      「未知」表示该源尚无成功调用证据，<strong>不等同于可用</strong>；「降级」表示前置优先源被跳过、已回退到后续源。
      这里不展示任何密钥或代理地址。
    </p>
  </section>
</template>

<style scoped>
.cap-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }
.cap-card { padding: 13px 14px; border-radius: 10px; background: var(--tr-surface-soft); border: 1px solid var(--tr-border); display: grid; gap: 10px; align-content: start; }
.cap-markets { list-style: none; margin: 0; padding: 0; display: grid; gap: 8px; }
.cap-market { display: grid; gap: 3px; padding: 7px 9px; border-radius: 8px; background: var(--tr-surface); border: 1px solid var(--tr-border); }
.cap-market-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.cap-market-head em { font-style: normal; font-size: 12px; font-weight: 600; color: var(--tr-text); }
.cap-source { font-size: 12px; color: var(--tr-text-secondary); }
.cap-note { font-size: 11px; color: var(--tr-text-muted); line-height: 1.5; }
.cap-priorities { display: grid; gap: 8px; padding-top: 4px; border-top: 1px dashed var(--tr-border); }
.cap-prio-head { display: flex; justify-content: space-between; align-items: baseline; gap: 10px; flex-wrap: wrap; }
.cap-prio-head strong { font-size: 13px; color: var(--tr-text); }
.cap-prio-list { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px 16px; }
.cap-prio-list li { display: grid; gap: 2px; }
.cap-prio-name { font-size: 11px; color: var(--tr-text-muted); }
.cap-prio-order { font-size: 12px; color: var(--tr-text-secondary); }
.cap-prio-source i { font-style: normal; margin: 0 4px; color: var(--tr-text-muted); }
.cap-prio-empty { color: var(--tr-warn); }

@media (max-width: 1180px) {
  .cap-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .cap-prio-list { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 640px) {
  .cap-grid, .cap-prio-list { grid-template-columns: 1fr; }
}
</style>
