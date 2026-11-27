<script setup lang="ts">
import { NIcon } from 'naive-ui'
import { Activity, BellRing, BriefcaseBusiness, CandlestickChart, Radar } from 'lucide-vue-next'
import TokenGate from './TokenGate.vue'

const highlights = [
  {
    icon: CandlestickChart,
    title: '多市场行情与历史 K 线',
    desc: '沪深京、中国香港与美股统一观察，支持日线、15 分钟线与技术指标档案。',
  },
  {
    icon: Activity,
    title: '独立币股观察域',
    desc: '隔离采集股票永续报价与五周期 K 线，明确标注字段可用性与观察口径。',
  },
  {
    icon: BriefcaseBusiness,
    title: '原币组合与流水账本',
    desc: 'CNY / HKD / USD 原币记账、移动平均成本、冲正重放与观察快照留痕。',
  },
  {
    icon: BellRing,
    title: '观察级条件预警',
    desc: '价格穿越、涨跌幅与持仓盈亏条件追踪，事件快照可追溯、站内即时投递。',
  },
]
</script>

<template>
  <div class="login-page" data-testid="site-auth-shell">
    <section class="login-hero" aria-hidden="false">
      <div class="hero-backdrop" aria-hidden="true">
        <svg class="hero-graphic" viewBox="0 0 720 680" preserveAspectRatio="xMidYMid slice" fill="none" xmlns="http://www.w3.org/2000/svg">
          <defs>
            <radialGradient id="trGlow" cx="76%" cy="22%" r="60%">
              <stop offset="0%" stop-color="#3b82f6" stop-opacity="0.28" />
              <stop offset="55%" stop-color="#1d4ed8" stop-opacity="0.08" />
              <stop offset="100%" stop-color="#0b1324" stop-opacity="0" />
            </radialGradient>
            <linearGradient id="trCurve" x1="0%" y1="0%" x2="100%" y2="0%">
              <stop offset="0%" stop-color="#38bdf8" stop-opacity="0.05" />
              <stop offset="45%" stop-color="#60a5fa" stop-opacity="0.55" />
              <stop offset="100%" stop-color="#38bdf8" stop-opacity="0.12" />
            </linearGradient>
            <linearGradient id="trFill" x1="0%" y1="0%" x2="0%" y2="100%">
              <stop offset="0%" stop-color="#3b82f6" stop-opacity="0.16" />
              <stop offset="100%" stop-color="#0b1324" stop-opacity="0" />
            </linearGradient>
          </defs>

          <rect width="720" height="680" fill="url(#trGlow)" />

          <!-- 极细量化网格 -->
          <g stroke="#94a3b8" stroke-opacity="0.07" stroke-width="1">
            <line x1="0" y1="140" x2="720" y2="140" />
            <line x1="0" y1="260" x2="720" y2="260" />
            <line x1="0" y1="380" x2="720" y2="380" />
            <line x1="0" y1="500" x2="720" y2="500" />
            <line x1="160" y1="0" x2="160" y2="680" />
            <line x1="340" y1="0" x2="340" y2="680" />
            <line x1="520" y1="0" x2="520" y2="680" />
          </g>

          <!-- 雷达同心弧线 -->
          <g stroke="#60a5fa" stroke-opacity="0.14" stroke-width="1">
            <circle cx="560" cy="140" r="90" />
            <circle cx="560" cy="140" r="165" stroke-dasharray="4 6" />
            <circle cx="560" cy="140" r="245" stroke-opacity="0.08" />
          </g>

          <!-- 抽象走势曲线与微缩蜡烛轮廓（纯装饰，无数字） -->
          <path
            d="M0 540 C 90 520, 140 470, 210 486 C 280 502, 330 410, 415 398 C 490 388, 545 436, 610 364 C 655 314, 688 308, 720 284 L720 680 L0 680 Z"
            fill="url(#trFill)"
          />
          <path
            d="M0 540 C 90 520, 140 470, 210 486 C 280 502, 330 410, 415 398 C 490 388, 545 436, 610 364 C 655 314, 688 308, 720 284"
            stroke="url(#trCurve)"
            stroke-width="2"
          />
          <g opacity="0.28">
            <line x1="360" y1="418" x2="360" y2="454" stroke="#e11d48" stroke-width="1.5" />
            <rect x="355" y="426" width="10" height="18" rx="1.5" fill="#e11d48" />
            <line x1="390" y1="398" x2="390" y2="442" stroke="#e11d48" stroke-width="1.5" />
            <rect x="385" y="408" width="10" height="22" rx="1.5" fill="#e11d48" />
            <line x1="420" y1="392" x2="420" y2="424" stroke="#10b981" stroke-width="1.5" />
            <rect x="415" y="398" width="10" height="14" rx="1.5" fill="#10b981" />
            <line x1="450" y1="396" x2="450" y2="436" stroke="#10b981" stroke-width="1.5" />
            <rect x="445" y="406" width="10" height="18" rx="1.5" fill="#10b981" />
            <line x1="480" y1="382" x2="480" y2="426" stroke="#e11d48" stroke-width="1.5" />
            <rect x="475" y="390" width="10" height="22" rx="1.5" fill="#e11d48" />
            <line x1="510" y1="372" x2="510" y2="414" stroke="#e11d48" stroke-width="1.5" />
            <rect x="505" y="380" width="10" height="20" rx="1.5" fill="#e11d48" />
            <line x1="540" y1="384" x2="540" y2="422" stroke="#10b981" stroke-width="1.5" />
            <rect x="535" y="392" width="10" height="16" rx="1.5" fill="#10b981" />
            <line x1="570" y1="358" x2="570" y2="404" stroke="#e11d48" stroke-width="1.5" />
            <rect x="565" y="368" width="10" height="24" rx="1.5" fill="#e11d48" />
            <line x1="600" y1="342" x2="600" y2="386" stroke="#e11d48" stroke-width="1.5" />
            <rect x="595" y="350" width="10" height="22" rx="1.5" fill="#e11d48" />
            <line x1="630" y1="322" x2="630" y2="368" stroke="#e11d48" stroke-width="1.5" />
            <rect x="625" y="330" width="10" height="24" rx="1.5" fill="#e11d48" />
          </g>
        </svg>
      </div>

      <div class="hero-content">
        <div class="hero-brand">
          <span class="hero-brand-mark"><NIcon :component="Radar" size="22" /></span>
          <div class="hero-brand-text">
            <strong>TickRadar</strong>
            <span>OBSERVATION WORKSPACE</span>
          </div>
        </div>

        <div class="hero-headline-block">
          <p class="hero-kicker">CROSS-MARKET MONITOR &amp; PORTFOLIO LEDGER</p>
          <h1 class="hero-headline">让每一次市场变化，<br>都有迹可循。</h1>
          <p class="hero-lead">
            面向个人投资者的跨市场行情观察、历史技术指标、原币组合账本与独立币股监控工作台。
          </p>
        </div>

        <ul class="hero-features">
          <li v-for="item in highlights" :key="item.title" class="hero-feature-item">
            <span class="hero-feature-icon"><NIcon :component="item.icon" size="17" /></span>
            <div>
              <strong>{{ item.title }}</strong>
              <p>{{ item.desc }}</p>
            </div>
          </li>
        </ul>

        <div class="hero-footer">
          <span>CN · HK · US · CX</span>
          <span class="hero-dot" aria-hidden="true" />
          <span>单用户私有部署 · 观察级数据口径</span>
        </div>
      </div>
    </section>

    <section class="login-stage">
      <div class="login-stage-inner">
        <div class="mobile-brand">
          <span class="mobile-brand-mark"><NIcon :component="Radar" size="20" /></span>
          <div>
            <strong>TickRadar</strong>
            <small>跨市场观察与资产工作台</small>
          </div>
        </div>

        <div class="login-panel">
          <TokenGate standalone />
        </div>

        <p class="stage-meta">TickRadar · 私有工作台受全站登录保护，容器健康探针保持独立</p>
      </div>
    </section>
  </div>
</template>

<style scoped>
.login-page {
  min-height: 100dvh;
  display: grid;
  grid-template-columns: minmax(420px, 1.18fr) minmax(380px, 1fr);
  background: #f8fafc;
}

.login-hero {
  position: relative;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  padding: clamp(36px, 5vw, 60px);
  background: linear-gradient(155deg, #0b1324 0%, #111c33 52%, #0d172a 100%);
  color: #e2e8f0;
}

.hero-backdrop {
  position: absolute;
  inset: 0;
  pointer-events: none;
}

.hero-graphic {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.hero-content {
  position: relative;
  z-index: 1;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 36px;
  height: 100%;
  max-width: 560px;
}

.hero-brand {
  display: inline-flex;
  align-items: center;
  gap: 12px;
}

.hero-brand-mark {
  width: 40px;
  height: 40px;
  border-radius: 11px;
  display: grid;
  place-items: center;
  background: linear-gradient(135deg, #2563eb 0%, #3b82f6 100%);
  color: #ffffff;
  box-shadow: 0 8px 20px rgba(37, 99, 235, 0.35), inset 0 1px 0 rgba(255, 255, 255, 0.28);
}

.hero-brand-text {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.hero-brand-text strong {
  font-size: 18px;
  font-weight: 700;
  letter-spacing: -0.01em;
  color: #f8fafc;
}

.hero-brand-text span {
  font-size: 10px;
  letter-spacing: 0.16em;
  color: #94a3b8;
}

.hero-headline-block {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.hero-kicker {
  margin: 0;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.14em;
  color: #60a5fa;
}

.hero-headline {
  margin: 0;
  font-size: clamp(30px, 3.1vw, 42px);
  font-weight: 700;
  line-height: 1.2;
  letter-spacing: -0.025em;
  color: #ffffff;
}

.hero-lead {
  margin: 0;
  font-size: 14px;
  line-height: 1.75;
  color: #94a3b8;
  max-width: 48ch;
}

.hero-features {
  margin: 0;
  padding: 0;
  list-style: none;
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 16px 20px;
}

.hero-feature-item {
  display: flex;
  align-items: flex-start;
  gap: 11px;
  padding: 14px;
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.035);
  border: 1px solid rgba(148, 163, 184, 0.14);
  backdrop-filter: blur(8px);
}

.hero-feature-icon {
  flex-shrink: 0;
  width: 32px;
  height: 32px;
  border-radius: 8px;
  display: grid;
  place-items: center;
  background: rgba(59, 130, 246, 0.16);
  color: #60a5fa;
}

.hero-feature-item strong {
  display: block;
  font-size: 13px;
  font-weight: 600;
  color: #f1f5f9;
  margin-bottom: 4px;
}

.hero-feature-item p {
  margin: 0;
  font-size: 12px;
  line-height: 1.55;
  color: #94a3b8;
}

.hero-footer {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 12px;
  color: #64748b;
  letter-spacing: 0.04em;
}

.hero-dot {
  width: 4px;
  height: 4px;
  border-radius: 999px;
  background: #475569;
}

.login-stage {
  display: grid;
  place-items: center;
  padding: clamp(24px, 4vw, 48px);
  background: radial-gradient(circle at 80% 10%, rgba(37, 99, 235, 0.06), transparent 45%), #f8fafc;
}

.login-stage-inner {
  width: 100%;
  max-width: 430px;
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.mobile-brand {
  display: none;
  align-items: center;
  gap: 12px;
}

.mobile-brand-mark {
  width: 38px;
  height: 38px;
  border-radius: 10px;
  display: grid;
  place-items: center;
  background: linear-gradient(135deg, #2563eb 0%, #3b82f6 100%);
  color: #ffffff;
}

.mobile-brand strong {
  display: block;
  font-size: 18px;
  color: #0f172a;
}

.mobile-brand small {
  font-size: 12px;
  color: #64748b;
}

.login-panel {
  padding: 36px 34px 30px;
  border-radius: 18px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  box-shadow: 0 20px 50px -20px rgba(15, 23, 42, 0.12), 0 4px 12px -4px rgba(15, 23, 42, 0.04);
}

.stage-meta {
  margin: 0;
  text-align: center;
  font-size: 12px;
  color: #94a3b8;
}

@media (max-width: 980px) {
  .login-page {
    grid-template-columns: 1fr;
  }

  .login-hero {
    display: none;
  }

  .mobile-brand {
    display: flex;
  }

  .login-panel {
    padding: 28px 22px 24px;
    border-radius: 16px;
  }
}
</style>
