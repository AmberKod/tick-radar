<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, ref } from 'vue'
import TransferPanel from '../components/TransferPanel.vue'
import { useAuthStore } from '../../auth'
import { usePortfolio } from '../composables/usePortfolio'
import AccountPanel from '../components/AccountPanel.vue'
import EntryForm from '../components/EntryForm.vue'
import PositionsPanel from '../components/PositionsPanel.vue'
import LedgerPanel from '../components/LedgerPanel.vue'
import ConsolidatedPanel from '../components/ConsolidatedPanel.vue'
import SnapshotsPanel from '../components/SnapshotsPanel.vue'
import HistoricalLedgerPanel from '../components/HistoricalLedgerPanel.vue'
import CsvImportPanel from '../components/CsvImportPanel.vue'
import OpeningPanel from '../components/OpeningPanel.vue'
import BatchEntryPanel from '../components/BatchEntryPanel.vue'
const ClosePreviewPanel = defineAsyncComponent(() => import('../components/ClosePreviewPanel.vue'))
const PortfolioClosePanel = defineAsyncComponent(() => import('../components/PortfolioClosePanel.vue'))
const tab = ref('ledger'), transferBusy = ref(false), snapshotBusy = ref(false), importBusy = ref(false)
const auth = useAuthStore()
const portfolio = usePortfolio()
const { accounts, selected, summary, ledger, valuation, loading, saving, error, valuationError } = portfolio
const account = computed(() => accounts.value.find(item => item.id === selected.value))
onMounted(() => { void portfolio.load() })
</script>
<template>
  <div class="business-page portfolio-page">
    <section class="page-heading"><div><h1>资产组合</h1></div><button :disabled="loading || saving || transferBusy || snapshotBusy || importBusy" @click="selected ? portfolio.refresh() : portfolio.load()">{{ loading ? '正在读取…' : '刷新账本' }}</button></section>
    <p v-if="error" role="alert" class="portfolio-error">{{ error }}</p>
    <div class="toolbar" role="tablist" aria-label="资产组合功能"><button role="tab" :aria-selected="tab === 'ledger'" :disabled="saving || transferBusy || snapshotBusy || importBusy" @click="tab = 'ledger'">账户账本</button><button role="tab" :aria-selected="tab === 'transfers'" :disabled="saving || transferBusy || snapshotBusy || importBusy" @click="tab = 'transfers'">内部划转与换汇</button><button role="tab" :aria-selected="tab === 'consolidated'" :disabled="saving || transferBusy || snapshotBusy || importBusy" @click="tab = 'consolidated'">统一估值</button><button role="tab" :aria-selected="tab === 'snapshots'" :disabled="saving || transferBusy || snapshotBusy || importBusy" @click="tab = 'snapshots'">观察快照</button><button role="tab" :aria-selected="tab === 'historical'" :disabled="saving || transferBusy || snapshotBusy || importBusy" @click="tab = 'historical'">历史账本</button><button role="tab" :aria-selected="tab === 'csv-import'" :disabled="!account || saving || transferBusy || snapshotBusy || importBusy" :title="!account ? '请先在账户账本创建或选择一个账户' : ''" @click="tab = 'csv-import'">导入 CSV</button><button role="tab" :aria-selected="tab === 'opening'" :disabled="!account || saving || transferBusy || snapshotBusy || importBusy" :title="!account ? '请先在账户账本创建或选择一个账户' : ''" @click="tab = 'opening'">期初建仓</button><button role="tab" :aria-selected="tab === 'batch'" :disabled="!account || saving || transferBusy || snapshotBusy || importBusy" :title="!account ? '请先在账户账本创建或选择一个账户' : ''" @click="tab = 'batch'">批量记账</button><button role="tab" :aria-selected="tab === 'close-preview'" :disabled="saving || transferBusy || snapshotBusy || importBusy" @click="tab = 'close-preview'">日终预检</button><button role="tab" :aria-selected="tab === 'portfolio-close'" :disabled="saving || transferBusy || snapshotBusy || importBusy" @click="tab = 'portfolio-close'">组合预检</button></div>
    <TransferPanel v-if="tab === 'transfers'" :key="auth.epoch" :accounts="accounts" :selected="selected" @changed="portfolio.refresh" @busy="transferBusy = $event" />
    <ConsolidatedPanel v-else-if="tab === 'consolidated'" :key="`consolidated:${auth.epoch}`" />
    <SnapshotsPanel v-else-if="tab === 'snapshots'" :key="`snapshots:${auth.epoch}`" @busy="snapshotBusy = $event" />
    <HistoricalLedgerPanel v-else-if="tab === 'historical'" :key="`historical:${auth.epoch}`" :accounts="accounts" :selected="selected" />
    <CsvImportPanel v-else-if="tab === 'csv-import' && account" :key="`csv-import:${auth.epoch}:${selected}`" :account="account" :busy="saving || importBusy" @changed="portfolio.refresh" @busy="importBusy = $event" />
    <OpeningPanel v-else-if="tab === 'opening' && account" :key="`opening:${auth.epoch}:${selected}`" :account="account" :busy="saving || importBusy" @changed="portfolio.refresh" @busy="importBusy = $event" />
    <BatchEntryPanel v-else-if="tab === 'batch' && account" :key="`batch:${auth.epoch}:${selected}`" :account="account" :busy="saving || importBusy" @changed="portfolio.refresh" @busy="importBusy = $event" />
    <ClosePreviewPanel v-else-if="tab === 'close-preview'" :key="`close-preview:${auth.epoch}`" />
    <PortfolioClosePanel v-else-if="tab === 'portfolio-close'" :key="`portfolio-close:${auth.epoch}`" />
    <div v-else class="portfolio-layout"><AccountPanel :key="`${auth.epoch}:${selected}`" :accounts="accounts" :selected="selected" :busy="loading || saving" @select="portfolio.select" @create="portfolio.create" @update="portfolio.update" /><div class="portfolio-main"><p v-if="!accounts.length && !loading" class="panel portfolio-panel">尚未创建账户。请在左侧填写账户名称和币种，创建后从入金开始记账。</p><template v-if="account"><EntryForm :key="selected" :account="account" :busy="saving" :submit="portfolio.enter" /><PositionsPanel :summary="summary" :valuation="valuation" :valuation-error="valuationError" /><LedgerPanel :key="selected" :ledger="ledger" :busy="saving || loading" :reverse="portfolio.reverse" @page="portfolio.changePage" /></template></div></div>
  </div>
</template>
<style scoped>
.portfolio-layout{display:grid;grid-template-columns:minmax(220px,280px) minmax(0,1fr);gap:20px;align-items:start}.portfolio-main{display:grid;gap:20px;min-width:0}.portfolio-page :deep(.portfolio-panel){padding:20px;min-width:0}.portfolio-page :deep(.portfolio-form){display:grid;gap:12px;margin-top:18px}.portfolio-page :deep(label){display:grid;gap:6px;min-width:0}.portfolio-page :deep(input),.portfolio-page :deep(select),.portfolio-page :deep(textarea){max-width:100%;width:100%;box-sizing:border-box;border:1px solid #dce2eb;border-radius:6px;padding:9px;background:white;color:#27364c;font:inherit}.portfolio-page :deep(button){border:1px solid #cbd5e1;background:#f8fafc;color:#23354d;border-radius:6px;padding:8px 12px;cursor:pointer;white-space:normal}.portfolio-page :deep(button:disabled){opacity:.5;cursor:default}.portfolio-page :deep(fieldset){border:0;padding:0;margin:0;min-width:0;display:grid;gap:12px}.portfolio-page :deep(.portfolio-fields){display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.portfolio-page :deep(.portfolio-checkbox){display:flex;align-items:center;gap:8px}.portfolio-page :deep(input[type=checkbox]){width:auto}.portfolio-page :deep(.portfolio-scroll){overflow-x:auto;max-width:100%}.portfolio-page :deep(table){width:100%;border-collapse:collapse;min-width:720px}.portfolio-page :deep(th),.portfolio-page :deep(td){text-align:left;padding:12px 8px;border-bottom:1px solid #e6ebf1;vertical-align:top}.portfolio-page :deep(small){display:block;margin-top:5px;overflow-wrap:anywhere}.portfolio-page :deep(.portfolio-metrics){display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}.portfolio-page :deep(.portfolio-metrics strong){display:block;margin-top:6px;font-size:20px;overflow-wrap:anywhere}.portfolio-page :deep(.portfolio-error){color:#a32432;overflow-wrap:anywhere}.portfolio-page :deep(.portfolio-profit){color:#c53742}.portfolio-page :deep(.portfolio-loss){color:#16824a}.portfolio-page :deep(.portfolio-confirm){padding:16px;margin-top:16px;border:1px solid #e5ba7b;background:#fffaf1;display:grid;gap:12px}.portfolio-page :deep(p){overflow-wrap:anywhere}@media(max-width:850px){.portfolio-layout{grid-template-columns:1fr}.portfolio-page :deep(.portfolio-metrics){grid-template-columns:repeat(2,minmax(0,1fr))}}@media(max-width:420px){.portfolio-page :deep(.portfolio-fields){grid-template-columns:1fr}.portfolio-page :deep(.portfolio-panel){padding:14px}}
</style>
