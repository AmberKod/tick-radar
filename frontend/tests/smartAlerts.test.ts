import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import RuleEditor from '../src/modules/alerts/components/RuleEditor.vue'
import { buildRuleConfig, defaultSmartConfig, rulePayload } from '../src/modules/alerts/composables/ruleDraft'

vi.mock('../src/modules/securities', () => ({
  SecuritySearch: { template: '<div data-testid="sec-search" />' },
}))

vi.mock('../src/modules/alerts/components/ExchangeSecuritySearch.vue', () => ({
  default: { template: '<div data-testid="cx-search" />' },
}))

describe('V2.43 预警限频字段', () => {
  it('rulePayload 校验每日上限并保留只提醒一次', async () => {
    const { rulePayload } = await import('../src/modules/alerts/composables/ruleDraft')
    const base = {
      name: '限频规则', security_id: 'sec-1', account_id: null, rule_type: 'PRICE_CROSS_UP' as const,
      mode: 'OBSERVATION' as const, threshold: '120', reset_threshold: '119', cooldown_seconds: 0,
      max_triggers_per_day: 3, once: true, quiet_start: null, quiet_end: null, rule_config: null, enabled: true,
    }
    const payload = rulePayload({ ...base })
    expect(payload.max_triggers_per_day).toBe(3)
    expect(payload.once).toBe(true)
    expect(() => rulePayload({ ...base, max_triggers_per_day: 101 })).toThrow('每日触发上限')
    expect(() => rulePayload({ ...base, max_triggers_per_day: -1 })).toThrow('每日触发上限')
    expect(rulePayload({ ...base, max_triggers_per_day: 0, once: false }).once).toBe(false)
  })
})

describe('V2.41 智能预警规则草稿与编辑器', () => {
  it('rulePayload 校验跨夜静默窗与指标/复合规则配置', () => {
    const smart = defaultSmartConfig()
    const payload = rulePayload({
      name: 'AMD 金叉观察',
      security_id: 'sec-1',
      account_id: null,
      rule_type: 'INDICATOR_SIGNAL',
      mode: 'OBSERVATION',
      threshold: '',
      reset_threshold: '',
      cooldown_seconds: 300,
      max_triggers_per_day: 3,
      once: false,
      quiet_start: '23:00',
      quiet_end: '08:30',
      rule_config: buildRuleConfig('INDICATOR_SIGNAL', smart),
      enabled: true,
    })
    expect(payload.threshold).toBe('1')
    expect(payload.reset_threshold).toBe('0')
    expect(payload.max_triggers_per_day).toBe(3)
    expect(payload.once).toBe(false)
    expect(payload.quiet_start).toBe('23:00')
    expect(payload.quiet_end).toBe('08:30')
    expect((payload.rule_config as Record<string, unknown>).signal).toBe('MACD_GOLDEN_CROSS')

    // 只填一侧静默时间必须报错
    expect(() =>
      rulePayload({
        ...payload,
        quiet_start: '23:00',
        quiet_end: null,
      }),
    ).toThrow('静默开始与结束时间必须同时填写或同时留空')
  })

  it('RuleEditor 切换至 COMPOSITE 展示子条件与静默窗并可添加子条件', async () => {
    const submit = vi.fn().mockResolvedValue(true)
    const wrapper = mount(RuleEditor, {
      props: { rule: null, accounts: [], busy: false, submit },
    })

    await wrapper.find('select[aria-label="规则类型"]').setValue('COMPOSITE')
    expect(wrapper.find('[data-testid="smart-rule-config"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="composite-conditions"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="quiet-window-config"]').exists()).toBe(true)

    const initialRows = wrapper.findAll('.composite-row').length
    await wrapper.find('[data-testid="add-composite-condition"]').trigger('click')
    expect(wrapper.findAll('.composite-row').length).toBe(initialRows + 1)
  })
})
