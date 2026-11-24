<script setup lang="ts">
import { ref, watch } from 'vue'
import { SecuritySearch, type SecurityDTO } from '../../securities'
import type { AlertAccount, AlertRule, AlertRuleCreate } from '../types'
import { isPositionRule, newRuleDraft, ruleDraft, ruleLabels, rulePayload } from '../composables/ruleDraft'
const props = defineProps<{ rule: AlertRule | null; accounts: AlertAccount[]; busy: boolean; submit: (body: AlertRuleCreate) => Promise<boolean> }>()
const draft = ref(newRuleDraft()), securityLabel = ref(''), error = ref('')
watch(() => props.rule, rule => { draft.value = rule ? ruleDraft(rule) : newRuleDraft(); securityLabel.value = rule ? `${rule.symbol} · ${rule.security_name}` : ''; error.value = '' }, { immediate: true })
watch(() => draft.value.mode, mode => { if (mode === 'REALTIME') draft.value.enabled = false })
function choose(security: SecurityDTO) { draft.value.security_id = security.id; securityLabel.value = `${security.symbol} · ${security.name}` }
async function save() { error.value = ''; try { await props.submit(rulePayload(draft.value)) } catch (cause) { error.value = cause instanceof Error ? cause.message : '请检查输入' } }
</script>
<template>
  <section class="panel alert-business-panel" data-testid="rule-editor">
    <h2>{{ rule ? '编辑规则' : '新建规则' }}</h2>
    <p v-if="rule">{{ rule.symbol }} · 版本 {{ rule.version }} · {{ rule.state.phase }} · 已触发 {{ rule.state.trigger_count }} 次<br>{{ rule.state.evaluation_status }} · {{ rule.state.evaluation_reason }}</p>
    <p>证券：{{ securityLabel || '尚未选择' }}</p>
    <SecuritySearch :disabled="busy" @select="choose" />
    <form class="alert-form" @submit.prevent="save">
      <fieldset :disabled="busy">
        <label>规则名称<input v-model="draft.name" aria-label="规则名称" maxlength="80" required></label>
        <label>规则类型<select v-model="draft.rule_type" aria-label="规则类型"><option v-for="(label, type) in ruleLabels" :key="type" :value="type">{{ label }}</option></select></label>
        <label v-if="isPositionRule(draft.rule_type)">持仓账户<select v-model="draft.account_id" aria-label="持仓账户"><option :value="null">请选择账户</option><option v-for="account in accounts" :key="account.id" :value="account.id">{{ account.name }} · {{ account.currency }}{{ account.is_active ? '' : ' · 已停用' }}</option></select></label>
        <p v-if="isPositionRule(draft.rule_type)">持仓盈亏率 =（观察价 × 持仓数量 − 持仓总成本）÷ 持仓总成本 × 100，按该账户当前账本计算；账户币种须与证券一致。账户内没有该证券持仓时规则跳过，不触发。</p>
        <label>模式<select v-model="draft.mode" aria-label="预警模式"><option value="OBSERVATION">观察模式</option><option value="REALTIME">实时模式（尚未验收）</option></select></label>
        <p v-if="draft.mode === 'REALTIME'" role="status">源延迟未知，实时风控尚未验收。可以保存停用规则。</p>
        <div class="alert-fields"><label>触发阈值{{ draft.rule_type.startsWith('PRICE_') ? '' : '（%）' }}<input v-model="draft.threshold" aria-label="触发阈值" inputmode="decimal" required></label><label>重置阈值<input v-model="draft.reset_threshold" aria-label="重置阈值" inputmode="decimal" required></label></div>
        <label>冷却秒数<input v-model.number="draft.cooldown_seconds" aria-label="冷却秒数" type="number" min="0" max="86400" step="1" required></label>
        <label class="alert-check"><input v-model="draft.enabled" type="checkbox" aria-label="启用规则" :disabled="draft.mode === 'REALTIME'">启用规则（须明确勾选）</label>
        <p>上穿/下穿首次采样只建立基线；涨跌幅与持仓盈亏率条件首次满足即可触发。冷却与重置独立，重置不会清除冷却。</p>
        <p v-if="error" role="alert">{{ error }}</p><button type="submit">{{ busy ? '正在提交…' : '保存规则' }}</button>
      </fieldset>
    </form>
  </section>
</template>
