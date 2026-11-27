<script setup lang="ts">
import { computed, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { NButton, NIcon, NInputNumber } from 'naive-ui'
import { ArrowUpRight, RotateCcw } from 'lucide-vue-next'
import IndicatorProfilePanel from '../components/IndicatorProfilePanel.vue'
import type { IndicatorParameters } from '../types'

const DEFAULT_PARAMS: IndicatorParameters = {
  ma_period: 20,
  macd_fast: 12,
  macd_slow: 26,
  macd_signal: 9,
  kdj_lookback: 9,
  kdj_k: 3,
  kdj_d: 3,
  atr_period: 14,
}

const SCALPING_PRESET: IndicatorParameters = {
  ma_period: 10,
  macd_fast: 6,
  macd_slow: 13,
  macd_signal: 5,
  kdj_lookback: 13,
  kdj_k: 5,
  kdj_d: 5,
  atr_period: 14,
}

const timeframe = ref<'day' | 'm15'>('day')
const market = ref<'CN' | 'HK' | 'US'>('CN')
const adjustment = ref<'raw' | 'qfq' | 'hfq' | 'vendor_unverified'>('qfq')
const params = ref<IndicatorParameters>({ ...DEFAULT_PARAMS })

const effectiveAdjustment = computed<'raw' | 'qfq' | 'hfq' | 'vendor_unverified'>(() => {
  if (timeframe.value === 'm15') return 'vendor_unverified'
  if (market.value === 'US' && adjustment.value === 'hfq') return 'qfq'
  return adjustment.value === 'vendor_unverified' ? 'qfq' : adjustment.value
})

const effectiveMarket = computed<'CN' | 'HK' | 'US'>(() => timeframe.value === 'm15' ? 'CN' : market.value)

function applyPreset(preset: IndicatorParameters) {
  params.value = { ...preset }
}

function handleLoadProfile(loaded: IndicatorParameters) {
  params.value = { ...loaded }
}
</script>

<template>
  <div class="business-page indicators-page" data-testid="indicators-page">
    <section class="page-heading">
      <div>
        <div class="eyebrow">INDICATOR CENTER</div>
        <h1>指标中心</h1>
        <p>统一管理 MA / MACD / KDJ / ATR 参数档案、上下文默认配置与历史版本归档。</p>
      </div>
      <div class="ind-head-actions">
        <NButton size="small" @click="applyPreset(SCALPING_PRESET)">套用短线观察组合 (6/13/5 · 13/5/5)</NButton>
        <NButton size="small" @click="applyPreset(DEFAULT_PARAMS)">
          <template #icon><NIcon :component="RotateCcw" /></template>
          恢复标准参数
        </NButton>
        <RouterLink class="tr-btn primary" to="/market/history?symbol=CN:600519">
          前往历史K线看图 <NIcon :component="ArrowUpRight" size="14" />
        </RouterLink>
      </div>
    </section>

    <div class="ind-grid">
      <section class="panel business-panel ind-card">
        <h2>计算上下文与参数草稿</h2>
        <div class="ind-context-row">
          <label>
            <span>周期</span>
            <select v-model="timeframe" aria-label="指标周期">
              <option value="day">日线 (day)</option>
              <option value="m15">沪深 15 分钟 (m15)</option>
            </select>
          </label>
          <label>
            <span>市场上下文</span>
            <select v-model="market" :disabled="timeframe === 'm15'" aria-label="指标市场">
              <option value="CN">A股 (CN)</option>
              <option value="HK">港股 (HK)</option>
              <option value="US">美股 (US)</option>
            </select>
          </label>
          <label>
            <span>复权口径</span>
            <select v-model="adjustment" :disabled="timeframe === 'm15'" aria-label="指标复权">
              <option value="qfq">前复权 (qfq)</option>
              <option value="raw">不复权 (raw)</option>
              <option value="hfq" :disabled="market === 'US'">后复权 (hfq)</option>
            </select>
          </label>
        </div>

        <div class="ind-params-grid">
          <label>
            <span>MA 均线周期</span>
            <NInputNumber v-model:value="params.ma_period" :min="2" :max="250" size="small" />
          </label>
          <label>
            <span>ATR 周期</span>
            <NInputNumber v-model:value="params.atr_period" :min="2" :max="100" size="small" />
          </label>
          <label>
            <span>MACD 快线 (fast)</span>
            <NInputNumber v-model:value="params.macd_fast" :min="2" :max="100" size="small" />
          </label>
          <label>
            <span>MACD 慢线 (slow)</span>
            <NInputNumber v-model:value="params.macd_slow" :min="3" :max="200" size="small" />
          </label>
          <label>
            <span>MACD 信号 (signal)</span>
            <NInputNumber v-model:value="params.macd_signal" :min="2" :max="100" size="small" />
          </label>
          <label>
            <span>KDJ 回看周期 (RSV)</span>
            <NInputNumber v-model:value="params.kdj_lookback" :min="2" :max="100" size="small" />
          </label>
          <label>
            <span>KDJ K 平滑</span>
            <NInputNumber v-model:value="params.kdj_k" :min="1" :max="50" size="small" />
          </label>
          <label>
            <span>KDJ D 平滑</span>
            <NInputNumber v-model:value="params.kdj_d" :min="1" :max="50" size="small" />
          </label>
        </div>

        <div class="ind-summary-strip">
          <span class="tr-pill brand">MA{{ params.ma_period }}</span>
          <span class="tr-pill neutral">MACD({{ params.macd_fast }}, {{ params.macd_slow }}, {{ params.macd_signal }})</span>
          <span class="tr-pill neutral">KDJ({{ params.kdj_lookback }}, {{ params.kdj_k }}, {{ params.kdj_d }})</span>
          <span class="tr-pill neutral">ATR({{ params.atr_period }})</span>
        </div>
      </section>

      <section class="panel business-panel ind-card">
        <h2>持久化档案与默认固定</h2>
        <p class="ind-hint">支持将上方参数草稿保存为命名档案、设为某市场+周期的默认固定版本，或查看历史不可变版本。</p>
        <IndicatorProfilePanel
          :parameters="params"
          :timeframe="timeframe"
          :adjustment="effectiveAdjustment"
          :market="effectiveMarket"
          @load="handleLoadProfile"
          @reset="applyPreset(DEFAULT_PARAMS)"
        />
      </section>
    </div>

    <details class="tr-disclosure-fold">
      <summary>指标算法与周期口径说明</summary>
      <p>所有核心指标均使用十进制 Decimal 精确自研实现并按 algorithm_version（daily-v1 / m15-v1）追溯；默认配置绑定具体历史版本号，防止修改档案影响既有记录。15 分钟线目前仅覆盖沪深 A 股（CN）。</p>
    </details>
  </div>
</template>

<style scoped>
.indicators-page { gap: 20px; }
.ind-head-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.ind-grid { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.15fr); gap: 18px; align-items: start; }
.ind-card { display: grid; gap: 16px; }
.ind-card h2 { margin-bottom: 0; }
.ind-hint { font-size: 12px; color: var(--tr-text-muted); line-height: 1.6; }
.ind-context-row { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
.ind-context-row label, .ind-params-grid label { display: grid; gap: 6px; font-size: 12px; color: var(--tr-text-secondary); font-weight: 500; }
.ind-context-row select { width: 100%; padding: 7px 10px; border-radius: 8px; border: 1px solid var(--tr-border-strong); background: var(--tr-surface); color: var(--tr-text); font: inherit; }
.ind-params-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.ind-summary-strip { display: flex; flex-wrap: wrap; gap: 8px; padding-top: 8px; border-top: 1px solid var(--tr-border); }

@media (max-width: 1080px) {
  .ind-grid { grid-template-columns: 1fr; }
}
@media (max-width: 640px) {
  .ind-context-row, .ind-params-grid { grid-template-columns: 1fr; }
}
</style>
