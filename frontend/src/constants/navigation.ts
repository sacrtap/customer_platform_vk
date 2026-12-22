/**
 * 侧边栏导航结构的唯一事实源。
 *
 * AppSidebar（展开态 subnav + 折叠态 flyout）、GlobalSearch、以及
 * useAppLayout 的父级高亮/自动展开全部从这份结构派生，避免「同一菜单三份实现」
 * 导致交互不对称（历史缺陷：折叠态只有系统管理有浮层，结算与客户分析没有）。
 *
 * 可折叠父级 = kind: 'group'，共 6 个：结算管理、客户分析、系统管理 4 组。
 */

import { SYSTEM_MENU_GROUPS } from './systemMenu'

export interface NavChild {
  key: string
  label: string
  to: string
  permission?: string
  /** 有值时优先按路由名高亮，用于详情页（如 /billing/invoices/42）保持父级高亮 */
  routeName?: string
}

/** 单层入口（无子菜单） */
export interface NavLink {
  kind: 'link'
  key: string
  label: string
  to: string
  icon: string[]
  permission?: string
}

/** 可折叠父级：children 过滤后为空则整组隐藏 */
export interface NavGroup {
  kind: 'group'
  key: string
  label: string
  icon: string[]
  children: NavChild[]
}

export type NavEntry = NavLink | NavGroup

export interface NavSection {
  key: string
  title: string
  items: NavEntry[]
}

const ICON_HOME = [
  'M3 12l2-2m0 0l7-7 7 7M5 10v10a1 1 0 001 1h3m10-11l2 2m-2-2v10a1 1 0 01-1 1h-3m-6 0a1 1 0 001-1v-4a1 1 0 011-1h2a1 1 0 011 1v4a1 1 0 001 1m-6 0h6',
]
const ICON_CUSTOMERS = [
  'M17 20h5v-2a3 3 0 00-5.356-1.857M17 20H7m10 0v-2c0-.656-.126-1.283-.356-1.857M7 20H2v-2a3 3 0 015.356-1.857M7 20v-2c0-.656.126-1.283.356-1.857m0 0a5.002 5.002 0 019.288 0M15 7a3 3 0 11-6 0 3 3 0 016 0zm6 3a2 2 0 11-4 0 2 2 0 014 0zM7 10a2 2 0 11-4 0 2 2 0 014 0z',
]
const ICON_BILLING = [
  'M12 8c-1.657 0-3 .895-3 2s1.343 2 3 2 3 .895 3 2-1.343 2-3 2m0-8c1.11 0 2.08.402 2.599 1M12 8V7m0 1v8m0 0v1m0-1c-1.11 0-2.08-.402-2.599-1M21 12a9 9 0 11-18 0 9 9 0 0118 0z',
]
const ICON_CRM = [
  'M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15',
]
const ICON_ANALYTICS = [
  'M9 19v-6a2 2 0 00-2-2H5a2 2 0 00-2 2v6a2 2 0 002 2h2a2 2 0 002-2zm0 0V9a2 2 0 012-2h2a2 2 0 012 2v10m-6 0a2 2 0 002 2h2a2 2 0 002-2m0 0V5a2 2 0 012-2h2a2 2 0 012 2v14a2 2 0 01-2 2h-2a2 2 0 01-2-2z',
]

export const NAV_SECTIONS: NavSection[] = [
  {
    key: 'overview',
    title: '总览',
    items: [{ kind: 'link', key: 'home', label: '运营工作台', to: '/', icon: ICON_HOME }],
  },
  {
    key: 'core',
    title: '核心功能',
    items: [
      {
        kind: 'link',
        key: 'customers',
        label: '客户管理',
        to: '/customers',
        icon: ICON_CUSTOMERS,
        permission: 'customers:view',
      },
      {
        kind: 'group',
        key: 'billing',
        label: '结算管理',
        icon: ICON_BILLING,
        children: [
          {
            key: 'balances',
            label: '余额管理',
            to: '/billing/balances',
            permission: 'billing:view',
            routeName: 'Balance',
          },
          {
            key: 'pricing-rules',
            label: '计费规则',
            to: '/billing/pricing-rules',
            permission: 'billing:view',
            routeName: 'PricingRules',
          },
          {
            key: 'package-plans',
            label: '包年套餐',
            to: '/billing/package-plans',
            permission: 'billing:view',
            routeName: 'PackagePlans',
          },
          {
            key: 'invoices',
            label: '结算单管理',
            to: '/billing/invoices',
            permission: 'billing:view',
            routeName: 'Invoices',
          },
          {
            key: 'vr-settlements',
            label: 'VR编辑费用结算',
            to: '/billing/vr-settlements',
            permission: 'vr_settlement:view',
            routeName: 'VrSettlements',
          },
          {
            key: 'invoice-logs',
            label: '结算单日志',
            to: '/system/invoice-logs',
            permission: 'billing:detail_status_view',
            routeName: 'InvoiceLogs',
          },
        ],
      },
      {
        kind: 'link',
        key: 'crm-recharge',
        label: 'CRM充值管理',
        to: '/crm-recharge',
        icon: ICON_CRM,
        permission: 'crm_recharge:view',
      },
    ],
  },
  {
    key: 'analytics',
    title: '运营分析',
    items: [
      {
        kind: 'group',
        key: 'analytics',
        label: '客户分析',
        icon: ICON_ANALYTICS,
        children: [
          {
            key: 'consumption',
            label: '消耗分析',
            to: '/analytics/consumption',
            permission: 'analytics:view',
          },
          {
            key: 'payment',
            label: '回款分析',
            to: '/analytics/payment',
            permission: 'analytics:view',
          },
          {
            key: 'health',
            label: '健康度分析',
            to: '/analytics/health',
            permission: 'analytics:view',
          },
          {
            key: 'profile',
            label: '画像分析',
            to: '/analytics/profile',
            permission: 'analytics:view',
          },
          {
            key: 'forecast',
            label: '预测消费',
            to: '/analytics/forecast',
            permission: 'analytics:view',
          },
        ],
      },
    ],
  },
  {
    key: 'system',
    title: '系统管理',
    items: SYSTEM_MENU_GROUPS.map((group) => ({
      kind: 'group' as const,
      key: group.key,
      label: group.label,
      icon: group.icon,
      children: group.items.map((item) => ({
        key: item.key,
        label: item.label,
        to: item.to,
        permission: item.permission,
      })),
    })),
  },
]

/** 菜单项是否命中当前路径：精确命中或子路径（'/' 只精确命中首页） */
export const matchesMenuItem = (path: string, to: string): boolean =>
  path === to || path.startsWith(`${to}/`)

/** 子项高亮：登记了 routeName 的优先按路由名判定（详情页保持高亮） */
export const isNavChildActive = (path: string, routeName: unknown, child: NavChild): boolean =>
  child.routeName ? routeName === child.routeName : matchesMenuItem(path, child.to)

/**
 * 按权限过滤：单层入口看自身权限；可折叠父级只要还有可见子项就保留。
 * 侧边栏与全局搜索共用，避免两处过滤规则漂移。
 */
export function visibleNavSections(hasPermission: (code: string) => boolean): NavSection[] {
  const allowed = (permission?: string) => !permission || hasPermission(permission)

  return NAV_SECTIONS.map((section) => ({
    ...section,
    items: section.items
      .map((entry): NavEntry | null => {
        if (entry.kind === 'link') return allowed(entry.permission) ? entry : null
        const children = entry.children.filter((child) => allowed(child.permission))
        return children.length > 0 ? { ...entry, children } : null
      })
      .filter((entry): entry is NavEntry => entry !== null),
  })).filter((section) => section.items.length > 0)
}
