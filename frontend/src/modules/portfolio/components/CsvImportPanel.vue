<script setup lang="ts">
import { computed, ref } from 'vue'
import { errorMessage } from '../../../shared/api/client'
import { commitCsvImport, previewCsvImport, type PortfolioCsvImportPreview } from '../api'
import type { PortfolioAccount } from '../types'

const props = defineProps<{ account: PortfolioAccount; busy: boolean }>()
const emit = defineEmits<{ (event: 'changed'): void; (event: 'busy', value: boolean): void }>()
const csvText = ref('')
const filename = ref('')
const preview = ref<PortfolioCsvImportPreview | null>(null)
const loading = ref(false)
const error = ref('')
const result = ref('')
const canCommit = computed(() => !!preview.value && preview.value.invalid_rows === 0 && preview.value.valid_rows > 0)
const headers = ['发生时间（含时区）', '类型', '标的', '数量', '价格', '金额', '手续费', '税费', '新股数', '旧股数', '备注']
const template = [
  'occurred_at,kind,symbol,quantity,price,amount,fee,tax,split_new_shares,split_old_shares,note',
  '2026-12-01T10:00:00+08:00,DEPOSIT,,,,10000,,,,,初始入金',
  '2026-12-02T10:00:00+08:00,BUY,CN:600519,100,1500,,0,0,,,买入备注',
].join('\r\n')
function downloadTemplate() {
  const url = URL.createObjectURL(new Blob(['\uFEFF', template], { type: 'text/csv;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  link.download = 'tick-radar-ledger-template.csv'
  link.click()
  URL.revokeObjectURL(url)
}
async function chooseFile(event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0]
  preview.value = null
  result.value = ''
  error.value = ''
  if (!file) return
  filename.value = file.name
  try {
    csvText.value = (await file.text()).replace(/^\uFEFF/, '')
    if (csvText.value.length > 1_000_000) throw new Error('文件超过1MB，请拆分后重试。')
  } catch (cause) {
    csvText.value = ''
    error.value = cause instanceof Error ? cause.message : '读取CSV失败。'
  }
}
async function previewFile() {
  if (!csvText.value || loading.value) return
  loading.value = true; emit('busy', true); error.value = ''; result.value = ''
  try {
    const response = await previewCsvImport(props.account.id, { batch_id: crypto.randomUUID(), csv_text: csvText.value })
    preview.value = response
  } catch (cause) { error.value = errorMessage(cause) }
  finally { loading.value = false; emit('busy', false) }
}
async function confirmImport() {
  const snapshot = preview.value
  if (!snapshot || !canCommit.value || loading.value) return
  if (!window.confirm(`将导入 ${snapshot.valid_rows} 条流水到账户“${props.account.name}”。导入后会写入不可变账本，确认前请核对预览。继续吗？`)) return
  loading.value = true; emit('busy', true); error.value = ''; result.value = ''
  try {
    const response = await commitCsvImport(props.account.id, { batch_id: snapshot.batch_id, csv_text: csvText.value })
    if (!response.committed) {
      preview.value = response.preview
      result.value = '批次未写入：请修正无效行后重新预览。'
      return
    }
    result.value = `已导入 ${response.imported} 条流水。`
    preview.value = null
    csvText.value = ''
    filename.value = ''
    emit('changed')
  } catch (cause) { error.value = errorMessage(cause) }
  finally { loading.value = false; emit('busy', false) }
}
</script>
<template>
  <section class="panel portfolio-panel csv-import" data-testid="csv-import-panel">
    <h2>导入账本 CSV</h2>
    <p>先下载标准模板，按当前账户币种填写；本功能不自动匹配券商私有账单格式。预览阶段只校验、不写库；确认后整批写入，任一流水失败则整批回滚。</p>
    <p><strong>标准列：</strong>{{ headers.join(' · ') }}</p>
    <p class="muted">日期须带时区；流水类型使用 DEPOSIT / WITHDRAWAL / BUY / SELL / DIVIDEND / FEE / SPLIT。证券须先登记；沪深京、港股仅整数股/份，美股支持碎股。</p>
    <div class="csv-actions">
      <button type="button" @click="downloadTemplate">下载标准模板</button>
      <label class="file-picker">选择 CSV<input type="file" accept=".csv,text/csv" :disabled="busy || loading || !account.is_active" @change="chooseFile" /></label>
      <span v-if="filename" class="muted">{{ filename }}</span>
      <button type="button" :disabled="!csvText || busy || loading || !account.is_active" @click="previewFile">{{ loading ? '处理中…' : '解析并预览' }}</button>
      <button type="button" :disabled="!canCommit || busy || loading || !account.is_active" @click="confirmImport">确认整批导入</button>
    </div>
    <p v-if="error" role="alert" class="portfolio-error">{{ error }}</p>
    <p v-if="result" role="status">{{ result }}</p>
    <div v-if="preview" class="csv-preview">
      <p>账户：{{ account.name }}（{{ preview.account_currency }}） · 共 {{ preview.total_rows }} 行 · 有效 {{ preview.valid_rows }} · 无效 {{ preview.invalid_rows }}</p>
      <div class="portfolio-scroll">
        <table>
          <thead><tr><th>CSV行</th><th>类型</th><th>标的</th><th>数量</th><th>价格/金额</th><th>校验</th></tr></thead>
          <tbody>
            <tr v-for="item in preview.items" :key="item.line_number" :class="{ 'csv-invalid': !item.valid }">
              <td>{{ item.line_number }}</td><td>{{ item.entry?.kind || '—' }}</td><td>{{ item.symbol || '—' }}</td><td>{{ item.entry?.quantity || '—' }}</td><td>{{ item.entry?.price || item.entry?.amount || '—' }}</td><td>{{ item.valid ? '通过' : item.errors.join('；') }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p class="muted">导入使用固定的批次ID与行号生成幂等请求ID；相同批次重试不会重复记账。完全相同的行会被标出，避免意外重复。</p>
    </div>
  </section>
</template>
<style scoped>
.csv-import{display:grid;gap:10px}.csv-import h2,.csv-import p{margin:0}.csv-actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center}.file-picker{position:relative;display:inline-flex;align-items:center;border:1px solid #cbd5e1;background:#f8fafc;color:#23354d;border-radius:6px;padding:8px 12px;cursor:pointer;font-size:13px}.file-picker input{position:absolute;inset:0;width:100%;height:100%;opacity:0;cursor:pointer}.csv-preview{display:grid;gap:8px}.csv-invalid{background:#fff1f2;color:#9f1239}.csv-preview table{min-width:760px}
</style>
