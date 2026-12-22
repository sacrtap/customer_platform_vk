/**
 * 系统管理菜单分组：侧边栏、全局搜索（navSections）、角色权限弹窗共用的事实源。
 * 分组依据是「维护者与变更频率」：业务字典 / 账号授权 / 对外开放接口 / 数据库与日志运维。
 */

export interface SystemMenuItem {
  key: string
  label: string
  to: string
  /** 可见性权限码（与后端 permissions.code 一致） */
  permission: string
  /** svg path d 列表，沿用侧边栏既有图标 */
  icon: string[]
}

export interface SystemMenuGroup {
  key: string
  label: string
  icon: string[]
  items: SystemMenuItem[]
}

const ICON_TAG = [
  'M7 7h.01M7 3h5c.512 0 1.024.195 1.414.586l7 7a2 2 0 010 2.828l-7 7a2 2 0 01-2.828 0l-7-7A1.994 1.994 0 013 12V7a4 4 0 014-4z',
]
const ICON_USERS = ['M16 7a4 4 0 11-8 0 4 4 0 018 0zM12 14a7 7 0 00-7 7h14a7 7 0 00-7-7z']
const ICON_SHIELD = [
  'M9 12l2 2 4-4m5.618-4.016A11.955 11.955 0 0112 2.944a11.955 11.955 0 01-8.618 3.04A12.02 12.02 0 003 9c0 5.591 3.824 10.29 9 11.622 5.176-1.332 9-6.03 9-11.622 0-1.042-.133-2.052-.382-3.016z',
]
const ICON_BUILDING = [
  'M19 21V5a2 2 0 00-2-2H7a2 2 0 00-2 2v16m14 0h2m-2 0h-5m-9 0H3m2 0h5M9 7h1m-1 4h1m4-4h1m-1 4h1m-5 10v-5a1 1 0 011-1h2a1 1 0 011 1v5m-4 0h4',
]
const ICON_CHECK_CIRCLE = ['M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z']
const ICON_ERP = [
  'M4 7v10m0 0a2 2 0 002 2h12a2 2 0 002-2V7m-16 0a2 2 0 012-2h12a2 2 0 012 2M4 7h16M8 11h8M8 15h8',
]
const ICON_KEY = [
  'M15 7a2 2 0 012 2m4 0a6 6 0 01-6 6 5.9 5.9 0 01-3-.8l-3.5 3.5a1.5 1.5 0 01-2.12-2.12L11 12a6 6 0 116-6z',
]
const ICON_WHITELIST = ['M12 2v20m8-17a9 9 0 00-16 0m16 0a9 9 0 01-16 0m10 0h-4m4 6h-4m4 6h-4']
const ICON_TRASH = [
  'M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6M1 7h22M9 7V4a1 1 0 011-1h4a1 1 0 011 1v3',
]
const ICON_DATABASE = [
  'M4 5a8 3 0 1 0 16 0a8 3 0 1 0-16 0',
  'M4 5v6c0 1.66 3.58 3 8 3s8-1.34 8-3V5',
  'M4 11v6c0 1.66 3.58 3 8 3s8-1.34 8-3v-6',
]
const ICON_SYNC = [
  'M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15',
]
const ICON_AUDIT = [
  'M9 5H7a2 2 0 00-2 2v10a2 2 0 002 2h8a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2m-6 9l2 2 4-4',
]

export const SYSTEM_MENU_GROUPS: SystemMenuGroup[] = [
  {
    key: 'business_config',
    label: '业务配置',
    icon: ICON_TAG,
    items: [
      { key: 'tags', label: '标签管理', to: '/tags', permission: 'tags:view', icon: ICON_TAG },
      {
        key: 'industry-types',
        label: '行业类型',
        to: '/system/industry-types',
        permission: 'industry_types:manage',
        icon: ICON_BUILDING,
      },
      {
        key: 'cooperation-statuses',
        label: '合作状态',
        to: '/system/cooperation-statuses',
        permission: 'cooperation_statuses:manage',
        icon: ICON_CHECK_CIRCLE,
      },
      {
        key: 'erp-systems',
        label: 'ERP 系统',
        to: '/system/erp-systems',
        permission: 'erp_systems:manage',
        icon: ICON_ERP,
      },
    ],
  },
  {
    key: 'user_access',
    label: '账号与权限',
    icon: ICON_USERS,
    items: [
      { key: 'users', label: '用户管理', to: '/users', permission: 'users:view', icon: ICON_USERS },
      {
        key: 'roles',
        label: '角色权限',
        to: '/roles',
        permission: 'roles:view',
        icon: ICON_SHIELD,
      },
    ],
  },
  {
    key: 'open_api',
    label: '开放接口',
    icon: ICON_KEY,
    items: [
      {
        key: 'api-keys',
        label: 'API-Key',
        to: '/system/api-keys',
        permission: 'api_keys:manage',
        icon: ICON_KEY,
      },
      {
        key: 'balance-whitelist',
        label: '余额白名单',
        to: '/system/balance-whitelist',
        permission: 'balance_whitelist:manage',
        icon: ICON_WHITELIST,
      },
    ],
  },
  {
    key: 'ops',
    label: '数据与运维',
    icon: ICON_DATABASE,
    items: [
      {
        key: 'backup',
        label: '数据备份',
        to: '/system/backup',
        permission: 'system:database_backup',
        icon: ICON_DATABASE,
      },
      {
        key: 'database-management',
        label: '数据清空',
        to: '/system/database-management',
        permission: 'system:database_clear',
        icon: ICON_TRASH,
      },
      {
        key: 'sync-logs',
        label: '同步日志',
        to: '/system/sync-logs',
        permission: 'system:view',
        icon: ICON_SYNC,
      },
      {
        key: 'audit-logs',
        label: '审计日志',
        to: '/system/audit-logs',
        permission: 'system:view',
        icon: ICON_AUDIT,
      },
    ],
  },
]
