import type { Component } from 'vue'
import {
  LayoutDashboard,
  Compass,
  ChartNoAxesCombined,
  CandlestickChart,
  Coins,
  Star,
  BriefcaseBusiness,
  Activity,
  Bell,
  BellRing,
  PieChart,
  ScanSearch,
  ClipboardCheck,
  Settings2,
  Server,
  Wallet,
  TrendingUp,
  Radar,
} from 'lucide-vue-next'

export type NavGroupKey = 'workbench' | 'market' | 'asset' | 'system'

export interface WorkspaceModule {
  key: string
  path: string
  label: string
  english: string
  icon: Component
  group: NavGroupKey
  enabled: boolean
  description: string
  scope: string[]
}

export const navGroups: { key: NavGroupKey; label: string }[] = [
  { key: 'workbench', label: '工作台' },
  { key: 'market', label: '行情与看盘' },
  { key: 'asset', label: '资产与研究' },
  { key: 'system', label: '运维与配置' },
]

export const workspaceModules: WorkspaceModule[] = [
  {
    key: 'dashboard', path: '/dashboard', label: '工作台总览', english: 'Dashboard', icon: Compass,
    group: 'workbench', enabled: true,
    description: '一屏查看跨市场总资产、市场交易状态、自选焦点行情与预警提醒。',
    scope: ['资产总览', '市场状态', '焦点自选', '预警提醒'],
  },
  {
    key: 'market_data', path: '/market', label: '行情看板', english: 'Market', icon: ChartNoAxesCombined,
    group: 'market', enabled: true,
    description: '查询沪深京、港股和美股公共报价，查看自选实时观察行情。',
    scope: ['公共报价查询', '自选行情看板', '快速加自选'],
  },
  {
    key: 'market_history', path: '/market/history', label: '历史K线', english: 'History', icon: CandlestickChart,
    group: 'market', enabled: true,
    description: '查看股票历史日线 / 15分钟K线、复权与技术指标叠加。',
    scope: ['历史日线', '15分钟线', '指标叠加'],
  },
  {
    key: 'exchange_quotes', path: '/exchange-quotes', label: '币股观察', english: 'Exchange Quotes', icon: Coins,
    group: 'market', enabled: true,
    description: '币安 / Bitget 股票永续与代币化现货独立观察报价与 K 线。',
    scope: ['股票永续', '代币化现货', '五周期K线'],
  },
  {
    key: 'exchange_positions', path: '/exchange-positions', label: '合约持仓', english: 'Exchange Positions', icon: Wallet,
    group: 'market', enabled: true,
    description: 'Bitget USDT 永续合约账户只读持仓与账户摘要观察。',
    scope: ['只读持仓', '账户权益', '强平价'],
  },
  {
    key: 'exchange_trends', path: '/exchange-trends', label: '合约趋势', english: 'Exchange Trends', icon: TrendingUp,
    group: 'market', enabled: true,
    description: 'Bitget 全量 USDT 永续合约趋势观察：我的持仓、我的候选、1h/24h/7d 涨跌趋势排行榜与热力图。',
    scope: ['我的持仓', '我的候选', '趋势排行榜', '涨跌热力图'],
  },
  {
    key: 'symbol_pools', path: '/symbol-pools', label: '标的池监控', english: 'Symbol Pools', icon: Radar,
    group: 'market', enabled: true,
    description: '混合管理合约、加密现货与股票标的池，按价格/涨跌/资金费率阈值实时触发飞书卡片与 K 线图通知。',
    scope: ['混合标的池', '阈值规则', '触发历史'],
  },
  {
    key: 'watchlist', path: '/watchlist', label: '自选股', english: 'Watchlist', icon: Star,
    group: 'market', enabled: true,
    description: '分组管理关注标的，支持按代码一键加入与直达 K 线。',
    scope: ['自选分组', '一键加股', '实时观察'],
  },
  {
    key: 'portfolio', path: '/portfolio', label: '资产组合', english: 'Portfolio', icon: BriefcaseBusiness,
    group: 'asset', enabled: true,
    description: '管理多币种资金账户、交易流水、持仓成本、估值与快照。',
    scope: ['多币种账户', '流水与持仓', '统一估值与快照'],
  },
  {
    key: 'indicators', path: '/indicators', label: '指标中心', english: 'Indicators', icon: Activity,
    group: 'asset', enabled: true,
    description: '管理 MA / MACD / KDJ / ATR 参数档案、默认配置与历史版本。',
    scope: ['参数档案', '默认配置', '版本归档'],
  },
  {
    key: 'analytics', path: '/analytics', label: '分析研究', english: 'Analytics', icon: PieChart,
    group: 'asset', enabled: true,
    description: '查看跨市场资产结构、币种分布、单票集中度与观察净值趋势。',
    scope: ['资产分布', '集中度分析', '净值趋势'],
  },
  {
    key: 'tail_session', path: '/analytics/tail-session', label: '尾盘工作流', english: 'Tail Session', icon: ClipboardCheck,
    group: 'asset', enabled: true,
    description: '14:30 筛选、14:40 复盘、14:50–14:57 执行复核与盘后复盘归档。',
    scope: ['候选筛选', '执行复核', '复盘归档'],
  },
  {
    key: 'alerts', path: '/alerts', label: '预警与通知', english: 'Alerts', icon: Bell,
    group: 'asset', enabled: true,
    description: '配置价格/涨跌幅/持仓盈亏观察规则、A股尾盘提醒与站内通知。',
    scope: ['观察预警', '尾盘提醒', '站内通知'],
  },
  {
    key: 'notification_channels', path: '/notification-channels', label: '通知渠道', english: 'Notification Channels', icon: BellRing,
    group: 'asset', enabled: true,
    description: '统一管理多实例飞书群/应用机器人、邮箱、Telegram 与 Bark 及定时趋势播报。',
    scope: ['多实例渠道', '单渠道测试', '定时趋势播报'],
  },
  {
    key: 'securities', path: '/securities', label: '证券主数据', english: 'Securities', icon: ScanSearch,
    group: 'system', enabled: true,
    description: '维护统一证券代码、交易所、类型与启停状态。',
    scope: ['证券查询', '手工录入', '资料维护'],
  },
  {
    key: 'system', path: '/settings', label: '系统设置', english: 'Settings', icon: Settings2,
    group: 'system', enabled: true,
    description: '管理外部通知渠道、测试推送、数据源与后台任务运行配置。',
    scope: ['通知渠道', '数据源诊断', '会话安全'],
  },
  {
    key: 'overview', path: '/system', label: '系统概览', english: 'Overview', icon: LayoutDashboard,
    group: 'system', enabled: true,
    description: '查看底层 API / MySQL / Redis / Worker 服务健康状态。',
    scope: ['服务健康', '任务心跳'],
  },
]

export { Server }
