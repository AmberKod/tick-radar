<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { SecuritySearch, type SecurityDTO } from '../../securities'
import type { ExchangeSecurity } from '../../exchange_quotes/registry'
import ExchangeSecuritySearch from './ExchangeSecuritySearch.vue'
import ChannelSelector from '../../notifications/components/ChannelSelector.vue'
import type { AlertAccount, AlertRule, AlertRuleCreate } from '../types'
import {
  buildRuleConfig,
  compositeConditionLabels,
  defaultSmartConfig,
  indicatorSignalLabels,
  isPositionRule,
  isSmartRule,
  newRuleDraft,
  optionalLevelSignals,
  ruleDraft,
  ruleLabels,
  rulePayload,
  smartConfigFromRule,
  valueRequiredConditions,
} from '../composables/ruleDraft'

const props = defineProps<{ rule: AlertRule | null; accounts: AlertAccount[]; busy: boolean; submit: (body: AlertRuleCreate) => Promise<boolean> }>()
const draft = ref(newRuleDraft())
const smart = ref(defaultSmartConfig())
const securityLabel = ref('')
const selectedSymbol = ref('')
const pickerDomain = ref<'EQUITY' | 'CX'>('EQUITY')
const error = ref('')

const isCxSelected = computed(() => selectedSymbol.value.startsWith('CX:'))
const smartMode = computed(() => isSmartRule(draft.value.rule_type))
const availableRuleTypes = computed(() =>
  isCxSelected.value
    ? { PRICE_CROSS_UP: ruleLabels.PRICE_CROSS_UP, PRICE_CROSS_DOWN: ruleLabels.PRICE_CROSS_DOWN }
    : ruleLabels,
)

watch(() => props.rule, rule => {
  draft.value = rule ? ruleDraft(rule) : newRuleDraft()
  smart.value = smartConfigFromRule(rule)
  selectedSymbol.value = rule ? rule.symbol : ''
  securityLabel.value = rule ? `${rule.symbol} · ${rule.security_name}` : ''
  pickerDomain.value = rule?.symbol.startsWith('CX:') ? 'CX' : 'EQUITY'
  error.value = ''
}, { immediate: true })

watch(() => draft.value.mode, mode => { if (mode === 'REALTIME') draft.value.enabled = false })

function chooseEquity(security: SecurityDTO) {
  draft.value.security_id = security.id
  selectedSymbol.value = security.symbol
  securityLabel.value = `${security.symbol} · ${security.name}`
}

function chooseCx(security: ExchangeSecurity) {
  draft.value.security_id = security.id
  selectedSymbol.value = security.symbol
  securityLabel.value = `${security.symbol} · ${security.name}`
  if (!draft.value.rule_type.startsWith('PRICE_CROSS_')) {
    draft.value.rule_type = 'PRICE_CROSS_UP'
    draft.value.account_id = null
  }
}

function addCompositeCondition() {
  if (smart.value.conditions.length >= 5) return
  smart.value.conditions.push({ kind: 'PRICE_ABOVE', value: '' })
}

function removeCompositeCondition(index: number) {
  if (smart.value.conditions.length <= 2) return
  smart.value.conditions.splice(index, 1)
}

function applyQuietPreset(start: string | null, end: string | null) {
  draft.value.quiet_start = start
  draft.value.quiet_end = end
}

async function save() {
  error.value = ''
  try {
    const assembled: AlertRuleCreate = {
      ...draft.value,
      rule_config: buildRuleConfig(draft.value.rule_type, smart.value),
    }
    await props.submit(rulePayload(assembled))
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '请检查输入'
  }
}
</script>

<template>
  <section class="panel alert-business-panel" data-testid="rule-editor">
    <h2>{{ rule ? '编辑规则' : '新建规则' }}</h2>
    <p v-if="rule">{{ rule.symbol }} · 版本 {{ rule.version }} · {{ rule.state.phase }} · 已触发 {{ rule.state.trigger_count }} 次<br>{{ rule.state.evaluation_status }} · {{ rule.state.evaluation_reason }}</p>
    <p>证券：{{ securityLabel || '尚未选择' }}</p>
    <div class="toolbar" role="group" aria-label="规则标的域">
      <button type="button" :aria-pressed="pickerDomain === 'EQUITY'" :disabled="busy" @click="pickerDomain = 'EQUITY'">股票域（EQUITY）</button>
      <button type="button" :aria-pressed="pickerDomain === 'CX'" :disabled="busy" @click="pickerDomain = 'CX'">币股永续（CX 独立观察）</button>
    </div>
    <SecuritySearch v-if="pickerDomain === 'EQUITY'" :disabled="busy" @select="chooseEquity" />
    <ExchangeSecuritySearch v-else :disabled="busy" @select="chooseCx" />
    <form class="alert-form" @submit.prevent="save">
      <fieldset :disabled="busy">
        <label>规则名称<input v-model="draft.name" aria-label="规则名称" maxlength="80" required></label>
        <label>规则类型<select v-model="draft.rule_type" aria-label="规则类型"><option v-for="(label, type) in availableRuleTypes" :key="type" :value="type">{{ label }}</option></select></label>
        <p v-if="isCxSelected" role="status" data-testid="cx-rule-notice">币股永续为 7×24 独立观察域（美元数值报价、USDT 结算、不进账本），仅支持价格上穿/下穿；延迟未知、不构成实时风控或投资建议。</p>
        <label v-if="isPositionRule(draft.rule_type)">持仓账户<select v-model="draft.account_id" aria-label="持仓账户"><option :value="null">请选择账户</option><option v-for="account in accounts" :key="account.id" :value="account.id">{{ account.name }} · {{ account.currency }}{{ account.is_active ? '' : ' · 已停用' }}</option></select></label>
        <p v-if="isPositionRule(draft.rule_type)">持仓盈亏率 =（观察价 × 持仓数量 − 持仓总成本）÷ 持仓总成本 × 100，按该账户当前账本计算；账户币种须与证券一致。账户内没有该证券持仓时规则跳过，不触发。</p>

        <!-- 技术指标 / 复合规则专属配置 -->
        <div v-if="smartMode" class="smart-box" data-testid="smart-rule-config">
          <div class="alert-fields">
            <label>指标周期
              <select v-model="smart.timeframe" aria-label="指标周期">
                <option value="day">日线（day）</option>
                <option value="m15">15 分钟线（m15）</option>
              </select>
            </label>
            <label v-if="draft.rule_type === 'INDICATOR_SIGNAL'">技术指标信号
              <select v-model="smart.signal" aria-label="技术指标信号">
                <option v-for="(label, sig) in indicatorSignalLabels" :key="sig" :value="sig">{{ label }}</option>
              </select>
            </label>
            <label v-else>组合逻辑
              <select v-model="smart.operator" aria-label="组合逻辑">
                <option value="AND">AND（全部条件同时满足）</option>
                <option value="OR">OR（任一条件满足即触发）</option>
              </select>
            </label>
          </div>

          <label v-if="draft.rule_type === 'INDICATOR_SIGNAL' && optionalLevelSignals.has(smart.signal)">
            可选信号阈值（留空用默认：KDJ 20/80、RSI 30/70）
            <input v-model="smart.level" aria-label="信号阈值" inputmode="decimal" placeholder="例如 20 或 30">
          </label>

          <div v-if="draft.rule_type === 'COMPOSITE'" class="composite-list" data-testid="composite-conditions">
            <div v-for="(cond, idx) in smart.conditions" :key="idx" class="composite-row">
              <select v-model="cond.kind" :aria-label="`复合子条件 ${idx + 1} 类型`">
                <option v-for="(label, kind) in compositeConditionLabels" :key="kind" :value="kind">{{ label }}</option>
              </select>
              <input
                v-if="valueRequiredConditions.has(cond.kind) || optionalLevelSignals.has(cond.kind)"
                v-model="cond.value"
                :aria-label="`复合子条件 ${idx + 1} 数值`"
                inputmode="decimal"
                :placeholder="valueRequiredConditions.has(cond.kind) ? '必填数值' : '可选阈值'"
                :required="valueRequiredConditions.has(cond.kind)"
              >
              <button v-if="smart.conditions.length > 2" type="button" @click="removeCompositeCondition(idx)">移除</button>
            </div>
            <button v-if="smart.conditions.length < 5" type="button" data-testid="add-composite-condition" @click="addCompositeCondition">+ 添加子条件（最多 5 条）</button>
          </div>

          <details class="smart-params-details">
            <summary>指标参数（默认短线：MA10 · MACD 6/13/5 · KDJ 13/5/5 · RSI 14 · BOLL 20/2）</summary>
            <div class="alert-fields">
              <label>MA 周期<input v-model.number="smart.ma_period" type="number" min="2" max="120"></label>
              <label>RSI 周期<input v-model.number="smart.rsi_period" type="number" min="2" max="120"></label>
              <label>MACD 快/慢/信号
                <div class="triple-row">
                  <input v-model.number="smart.macd_fast" type="number" min="2" max="60" aria-label="MACD 快线">
                  <input v-model.number="smart.macd_slow" type="number" min="3" max="120" aria-label="MACD 慢线">
                  <input v-model.number="smart.macd_signal" type="number" min="2" max="60" aria-label="MACD 信号">
                </div>
              </label>
              <label>KDJ 回看/K/D
                <div class="triple-row">
                  <input v-model.number="smart.kdj_lookback" type="number" min="2" max="120" aria-label="KDJ 回看">
                  <input v-model.number="smart.kdj_k" type="number" min="2" max="60" aria-label="KDJ K">
                  <input v-model.number="smart.kdj_d" type="number" min="2" max="60" aria-label="KDJ D">
                </div>
              </label>
            </div>
          </details>
        </div>

        <label>模式<select v-model="draft.mode" aria-label="预警模式"><option value="OBSERVATION">观察模式</option><option value="REALTIME">实时模式（尚未验收）</option></select></label>
        <p v-if="draft.mode === 'REALTIME'" role="status">源延迟未知，实时风控尚未验收。可以保存停用规则。</p>
        <div v-if="!smartMode" class="alert-fields"><label>触发阈值{{ draft.rule_type.startsWith('PRICE_') ? '' : '（%）' }}<input v-model="draft.threshold" aria-label="触发阈值" inputmode="decimal" required></label><label>重置阈值<input v-model="draft.reset_threshold" aria-label="重置阈值" inputmode="decimal" required></label></div>
        <label>冷却秒数<input v-model.number="draft.cooldown_seconds" aria-label="冷却秒数" type="number" min="0" max="86400" step="1" required></label>

        <!-- 触发限频：每日上限与只提醒一次 -->
        <div class="limit-box" data-testid="trigger-limit-config">
          <div class="alert-fields">
            <label>每日触发上限（0 表示不限）<input v-model.number="draft.max_triggers_per_day" aria-label="每日触发上限" type="number" min="0" max="100" step="1"></label>
            <label class="alert-check limit-check"><input v-model="draft.once" type="checkbox" aria-label="只提醒一次">只提醒一次</label>
          </div>
          <p class="limit-hint">按北京时间自然日统计；达到上限或已提醒过一次时只更新基线、不发通知，可在规则详情里重置。</p>
        </div>

        <!-- 跨夜静默窗 -->
        <div class="quiet-box" data-testid="quiet-window-config">
          <div class="alert-fields">
            <label>静默开始（北京时间 HH:MM，可选）<input v-model="draft.quiet_start" aria-label="静默开始时间" placeholder="如 23:00" maxlength="5"></label>
            <label>静默结束（支持跨夜）<input v-model="draft.quiet_end" aria-label="静默结束时间" placeholder="如 08:30" maxlength="5"></label>
          </div>
          <div class="toolbar">
            <button type="button" @click="applyQuietPreset('23:00', '08:30')">夜间免打扰 23:00–08:30</button>
            <button type="button" @click="applyQuietPreset(null, null)">清空静默窗</button>
          </div>
        </div>

        <!-- 通知渠道路由（多选实例 / 跟随默认 / 仅站内） -->
        <ChannelSelector v-model="draft.channel_ids" mode="rule" :disabled="busy" />

        <label class="alert-check"><input v-model="draft.enabled" type="checkbox" aria-label="启用规则" :disabled="draft.mode === 'REALTIME'">启用规则（须明确勾选）</label>
        <p>上穿/下穿首次采样只建立基线；涨跌幅、持仓盈亏与技术指标/复合规则满足即触发，信号转否后自动复位。静默窗内仅更新基线不发通知。</p>
        <p v-if="error" role="alert">{{ error }}</p><button type="submit">{{ busy ? '正在提交…' : '保存规则' }}</button>
      </fieldset>
    </form>
  </section>
</template>

<style scoped>
.smart-box, .quiet-box { padding: 12px; border: 1px solid #dce5f2; border-radius: 8px; background: #f8fafd; display: grid; gap: 10px; }
.limit-box { padding: 12px; border: 1px solid #e3e8ef; border-radius: 8px; background: #fbfcfe; display: grid; gap: 8px; }
.limit-check { align-self: end; }
.limit-hint { margin: 0; font-size: 12px; color: #64748b; }
.composite-list { display: grid; gap: 8px; }
.composite-row { display: grid; grid-template-columns: minmax(180px, 1fr) minmax(100px, 140px) auto; gap: 8px; align-items: center; }
.triple-row { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; }
.smart-params-details summary { cursor: pointer; font-size: 12px; color: #475569; }
</style>
