import { createRouter, createWebHistory } from 'vue-router'

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/dashboard' },
    { path: '/dashboard', component: () => import('../../modules/dashboard').then(module => module.DashboardPage), meta: { title: '工作台总览' } },
    { path: '/market', component: () => import('../../modules/market').then(module => module.MarketDashboard), meta: { title: '行情看板' } },
    { path: '/market/history', component: () => import('../../modules/market/views/HistoryPage.vue'), meta: { title: '历史K线' } },
    { path: '/exchange-quotes', component: () => import('../../modules/exchange_quotes').then(module => module.ExchangeQuotesPage), meta: { title: '币股观察' } },
    { path: '/exchange-positions', component: () => import('../../modules/exchange_account').then(module => module.ExchangePositionsPage), meta: { title: '合约持仓', private: true } },
    { path: '/exchange-trends', component: () => import('../../modules/exchange_trends').then(module => module.ExchangeTrendsPage), meta: { title: '合约趋势', private: true } },
    { path: '/symbol-pools', component: () => import('../../modules/symbol_pools').then(module => module.SymbolPoolsPage), meta: { title: '标的池监控', private: true } },
    { path: '/securities', component: () => import('../../modules/securities').then(module => module.SecuritiesPage), meta: { title: '证券主数据', private: true } },
    { path: '/watchlist', component: () => import('../../modules/watchlist').then(module => module.WatchlistPage), meta: { title: '自选股', private: true } },
    { path: '/portfolio', component: () => import('../../modules/portfolio').then(module => module.PortfolioPage), meta: { title: '资产组合', private: true } },
    { path: '/indicators', component: () => import('../../modules/indicators').then(module => module.IndicatorsPage), meta: { title: '指标中心', private: true } },
    { path: '/analytics', component: () => import('../../modules/analytics').then(module => module.AnalyticsPage), meta: { title: '分析研究', private: true } },
    { path: '/analytics/tail-session', component: () => import('../../modules/analytics/tail/TailSessionPage.vue'), meta: { title: '尾盘工作流', private: true } },
    { path: '/alerts', component: () => import('../../modules/alerts').then(module => module.AlertsPage), meta: { title: '预警与通知', private: true } },
    { path: '/notification-channels', component: () => import('../../modules/notifications').then(module => module.NotificationChannelsPage), meta: { title: '通知渠道', private: true } },
    { path: '/settings', component: () => import('../../modules/settings').then(module => module.SettingsPage), meta: { title: '系统设置', private: true } },
    { path: '/system', component: () => import('../../modules/system/views/SystemOverview.vue'), meta: { title: '系统概览' } },
    { path: '/:pathMatch(.*)*', redirect: '/dashboard' },
  ],
})
router.afterEach(to => { document.title = `TickRadar · ${String(to.meta.title || '工作台')}` })
