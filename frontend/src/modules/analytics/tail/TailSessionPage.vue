<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { NAlert, NButton, NInput } from 'naive-ui'
import * as marketApi from '../../market/api'
import { ApiError, errorMessage } from '../../../shared/api/client'
import * as api from './api'
import type { TailPayload, TailStage } from './api'
import { TAIL_STAGES, emptyPayload, mergeCandidates, stageIssues, todayInBeijing } from './draft'

const tradeDate = ref(todayInBeijing())
const stage = ref<TailStage>('CANDIDATES')
const payload = ref<TailPayload>(emptyPayload())
const version = ref<number | null>(null)
const updatedAt = ref('')
const symbols = ref<string[]>([])
const history = ref<api.TailSession[]>([])
const warnings = ref<string[]>([])
const error = ref('')
const message = ref('')
const loading = ref(false)
const saving = ref(false)
let mounted = true
let revision = 0
let controller: AbortController | undefined

const issues = computed(() => stageIssues(stage.value, payload.value))
const selectedCount = computed(() => payload.value.candidates.filter(item => item.selected).length)
const stageLabel = computed(() => TAIL_STAGES.find(item => item.key === stage.value)?.label || stage.value)

async function loadSymbols() {
  try {
    const groups = await marketApi.getGroups()
    const collected: string[] = []
    for (const group of groups.groups.slice(0, 3)) {
      const items = await marketApi.getItems(group.id)
      for (const item of items.items) {
        if (!collected.includes(item.security.symbol)) collected.push(item.security.symbol)
      }
    }
    if (mounted) symbols.value = collected.slice(0, 50)
  } catch {
    // 自选读取失败不阻塞手工操作，候选区会提示为空。
  }
}

async function refreshCandidates(signal?: AbortSignal, expectedRevision = revision) {
  if (!symbols.value.length) return
  const targetDate = tradeDate.value
  try {
    const result = await api.getTailCandidates(symbols.value, signal ? { signal } : undefined)
    if (!mounted || signal?.aborted || expectedRevision !== revision || targetDate !== tradeDate.value) return
    warnings.value = result.warnings
    payload.value = mergeCandidates(payload.value, result.items)
  } catch (cause) {
    if (signal?.aborted || expectedRevision !== revision || targetDate !== tradeDate.value) return
    if (mounted) error.value = `候选读取失败：${errorMessage(cause)}`
  }
}

async function loadSession(date: string) {
  const current = ++revision
  controller?.abort()
  const request = new AbortController()
  controller = request
  loading.value = true
  error.value = ''
  try {
    const session = await api.getTailSession(date, { signal: request.signal })
    if (!mounted || current !== revision || request.signal.aborted) return
    version.value = session?.version ?? null
    stage.value = session?.stage ?? 'CANDIDATES'
    updatedAt.value = session?.updated_at ?? ''
    payload.value = session ? structuredClone(session.payload) : emptyPayload()
    await refreshCandidates(request.signal, current)
  } catch (cause) {
    if (mounted && current === revision && !request.signal.aborted) error.value = `读取失败：${errorMessage(cause)}`
  } finally {
    if (mounted && current === revision) loading.value = false
  }
}

async function loadHistory() {
  try {
    const result = await api.listTailSessions(10)
    if (mounted) history.value = result.items
  } catch {
    // 历史读取失败不影响当天记录。
  }
}

function pickStage(next: TailStage) {
  const blocked = stageIssues(next, payload.value)
  if (blocked.length) {
    error.value = `无法进入「${TAIL_STAGES.find(item => item.key === next)?.label}」：${blocked.join('；')}`
    return
  }
  error.value = ''
  stage.value = next
}

async function save() {
  if (saving.value) return
  const blocked = stageIssues(stage.value, payload.value)
  if (blocked.length) {
    error.value = blocked.join('；')
    return
  }
  const targetDate = tradeDate.value
  const current = revision
  saving.value = true
  error.value = ''
  message.value = ''
  try {
    const saved = await api.saveTailSession(targetDate, {
      stage: stage.value,
      payload: payload.value,
      ...(version.value ? { version: version.value } : {}),
    })
    if (!mounted || current !== revision || targetDate !== tradeDate.value) return
    version.value = saved.version
    updatedAt.value = saved.updated_at
    message.value = `已保存 ${saved.trade_date} · ${saved.stage} · v${saved.version}`
    await loadHistory()
  } catch (cause) {
    if (!mounted || current !== revision || targetDate !== tradeDate.value) return
    if (cause instanceof ApiError && cause.code === 'TAIL_VERSION_CONFLICT') {
      error.value = '该交易日记录已被修改，请刷新后重试'
    } else {
      error.value = `保存失败：${errorMessage(cause)}`
    }
  } finally {
    saving.value = false
  }
}

function openHistory(item: api.TailSession) {
  tradeDate.value = item.trade_date
}

function toggleSelected(index: number) {
  const row = payload.value.candidates[index]
  if (row) row.selected = !row.selected
}

watch(tradeDate, date => { if (mounted) void loadSession(date) })

onMounted(async () => {
  await Promise.all([loadSymbols(), loadHistory()])
  if (!mounted) return
  await loadSession(tradeDate.value)
})

onBeforeUnmount(() => { mounted = false; revision++; controller?.abort() })
</script>

<template>
  <div class="business-page tail-page">
    <section class="page-heading">
      <div>
        <h1>A股尾盘工作流</h1>
      </div>
      <div class="toolbar">
        <label class="date-field">交易日
          <input v-model="tradeDate" type="date" aria-label="交易日" />
        </label>
        <NButton :loading="loading" @click="loadSession(tradeDate)">重新读取</NButton>
        <NButton type="primary" :loading="saving" data-testid="tail-save" @click="save">保存当前阶段</NButton>
      </div>
    </section>

    <NAlert v-if="error" type="error">{{ error }}</NAlert>
    <NAlert v-if="message" type="success">{{ message }}</NAlert>

    <div class="tail-layout">
      <div class="tail-main">
        <section class="panel business-panel">
          <div class="stage-bar" role="tablist" aria-label="尾盘阶段">
            <button
              v-for="item in TAIL_STAGES"
              :key="item.key"
              type="button"
              class="stage-chip"
              :class="{ active: stage === item.key }"
              :aria-pressed="stage === item.key"
              @click="pickStage(item.key)"
            >
              <strong>{{ item.label }}</strong>
              <small>{{ item.hint }}</small>
            </button>
          </div>
          <p class="muted" data-testid="tail-stage-state">
            当前阶段：{{ stageLabel }} · 已选 {{ selectedCount }} 只 · {{ version ? `v${version}` : '尚未保存' }}
            <span v-if="updatedAt"> · 更新 {{ new Date(updatedAt).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false }) }}</span>
          </p>
          <p v-if="issues.length" class="muted" data-testid="tail-issues">待补齐：{{ issues.join('；') }}</p>
        </section>

        <section class="panel business-panel">
          <h2>候选与理由</h2>
          <p class="muted">候选来自自选分组前 {{ symbols.length }} 只，只按缓存报价标记强势/过热/弱势，不含 量比、换手与资金流。</p>
          <div v-if="warnings.length" class="warn-list">
            <p v-for="warning in warnings" :key="warning">{{ warning }}</p>
          </div>
          <p v-if="!payload.candidates.length" class="small-empty">暂无候选：请先在「自选股」里加入标的，再回到本页。</p>
          <div v-else class="table-scroll">
            <table class="data-table">
              <thead><tr><th>选</th><th>证券</th><th>最新价</th><th>涨跌幅</th><th>标记</th><th>入选理由（必填）</th></tr></thead>
              <tbody>
                <tr v-for="(row, index) in payload.candidates" :key="row.symbol">
                  <td><input type="checkbox" :checked="row.selected" :aria-label="`选择 ${row.symbol}`" @change="toggleSelected(index)" /></td>
                  <td><strong>{{ row.symbol }}</strong><small>{{ row.name || '—' }}</small></td>
                  <td>{{ row.price ?? '—' }}</td>
                  <td :class="Number(row.change_percent) > 0 ? 'price-up' : Number(row.change_percent) < 0 ? 'price-down' : ''">{{ row.change_percent == null ? '—' : `${row.change_percent}%` }}</td>
                  <td><span v-for="flag in row.flags" :key="flag" class="flag-chip">{{ flag }}</span></td>
                  <td><NInput v-model:value="row.reason" placeholder="为什么选它（形态/题材/量能）" :maxlength="200" /></td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <section class="panel business-panel">
          <h2>执行复核</h2>
          <div class="review-grid">
            <label>仓位计划<input v-model="payload.review.position_plan" placeholder="如：半仓 / 3 成" /></label>
            <label>止损计划<input v-model="payload.review.stop_loss_plan" placeholder="如：跌破 5% 或 60 日线止损" /></label>
            <label>站上 60 日线
              <select v-model="payload.review.above_ma60" aria-label="是否站上60日线">
                <option :value="null">未确认</option>
                <option :value="true">是</option>
                <option :value="false">否</option>
              </select>
            </label>
            <label class="check"><input v-model="payload.review.no_chase" type="checkbox" />不追高（距买点不超 2%）</label>
            <label class="check"><input v-model="payload.review.market_ok" type="checkbox" />大盘环境可做</label>
            <label>复核备注<input v-model="payload.review.note" placeholder="可选" /></label>
          </div>
        </section>

        <section class="panel business-panel">
          <h2>执行记录</h2>
          <div class="review-grid">
            <label>计划买入价<input v-model="payload.execution.planned_price" inputmode="decimal" placeholder="如 12.34" /></label>
            <label>数量（股）<input v-model.number="payload.execution.quantity" type="number" min="0" step="100" /></label>
            <label>仓位占比<input v-model="payload.execution.position_percent" placeholder="如 30%" /></label>
            <label class="check"><input v-model="payload.execution.executed" type="checkbox" />已成交</label>
            <label>执行备注<input v-model="payload.execution.note" placeholder="可选" /></label>
          </div>
        </section>

        <section class="panel business-panel">
          <h2>盘后复盘</h2>
          <div class="review-grid">
            <label>评分（0–5）
              <select v-model="payload.postmortem.score" aria-label="复盘评分">
                <option :value="null">未评</option>
                <option v-for="score in [0, 1, 2, 3, 4, 5]" :key="score" :value="score">{{ score }}</option>
              </select>
            </label>
            <label class="check"><input v-model="payload.postmortem.followed_plan" type="checkbox" />按计划执行</label>
            <label>情绪<input v-model="payload.postmortem.emotion" placeholder="如：急躁 / 平静" /></label>
            <label>复盘原因<input v-model="payload.postmortem.reason" placeholder="赚/亏的主因" /></label>
            <label>改进项<input v-model="payload.postmortem.improvements" placeholder="下一交易日只改一件事" /></label>
            <label>备注<input v-model="payload.postmortem.note" placeholder="可选" /></label>
          </div>
        </section>
      </div>

      <aside class="tail-side panel business-panel">
        <h2>最近记录</h2>
        <p v-if="!history.length" class="small-empty">暂无历史记录。</p>
        <button v-for="item in history" :key="item.trade_date" type="button" class="history-row" :aria-pressed="item.trade_date === tradeDate" @click="openHistory(item)">
          <strong>{{ item.trade_date }}</strong>
          <small>{{ item.stage }} · v{{ item.version }} · {{ item.payload.candidates.filter(c => c.selected).length }} 只候选</small>
        </button>
      </aside>
    </div>
  </div>
</template>

<style scoped>
.tail-layout { display: grid; grid-template-columns: minmax(0, 1fr) 260px; gap: 14px; align-items: start; }
.tail-main { display: grid; gap: 12px; }
.date-field { display: inline-flex; align-items: center; gap: 6px; font-size: 13px; color: #475569; }
.date-field input { padding: 6px 8px; border: 1px solid #cbd5e1; border-radius: 4px; }
.stage-bar { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 8px; }
.stage-chip { display: grid; gap: 3px; padding: 9px 10px; border: 1px solid #e2e8f0; border-radius: 6px; background: #fbfdff; text-align: left; cursor: pointer; }
.stage-chip strong { font-size: 12px; color: #1e293b; }
.stage-chip small { font-size: 11px; color: #7b8794; line-height: 1.5; }
.stage-chip.active { border-color: #2f6fd0; background: #eef4ff; }
.stage-chip.active strong { color: #1d4ed8; }
.warn-list { margin-bottom: 8px; padding: 8px 10px; border: 1px dashed #d9c58a; border-radius: 4px; background: #fffdf5; }
.warn-list p { margin: 0 0 4px; font-size: 12px; color: #7a6220; }
.flag-chip { display: inline-block; margin: 0 4px 2px 0; padding: 1px 6px; border: 1px solid #e2e8f0; border-radius: 10px; background: #f8fafc; font-size: 11px; color: #475569; }
.review-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.review-grid label { display: grid; gap: 4px; font-size: 12px; color: #475569; }
.review-grid input:not([type='checkbox']), .review-grid select { padding: 7px 9px; border: 1px solid #cbd5e1; border-radius: 4px; font-size: 13px; }
.review-grid .check { display: flex; align-items: center; gap: 6px; }
.tail-side { position: sticky; top: 12px; display: grid; gap: 6px; }
.history-row { display: grid; gap: 2px; padding: 8px 10px; border: 1px solid #e2e8f0; border-radius: 4px; background: #fff; text-align: left; cursor: pointer; }
.history-row[aria-pressed='true'] { border-color: #2f6fd0; background: #eef4ff; }
.history-row strong { font-size: 12px; color: #1e293b; }
.history-row small { font-size: 11px; color: #7b8794; }
.price-up { color: #d03050; }
.price-down { color: #16804a; }
@media (max-width: 980px) { .tail-layout { grid-template-columns: 1fr; } .stage-bar { grid-template-columns: 1fr 1fr; } .review-grid { grid-template-columns: 1fr; } }
</style>
