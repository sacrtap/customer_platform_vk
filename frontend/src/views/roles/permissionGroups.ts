/**
 * 权限分组辅助函数
 *
 * 将扁平的权限列表归入「菜单域」卡片：先按 code 前缀把系统域权限收敛到侧边栏的
 * 4 个分组（业务配置 / 账号与权限 / 开放接口 / 数据与运维），再按 module 分组其余业务域。
 * 纯逻辑，无 UI 依赖，可独立单元测试。
 */

import { SYSTEM_MENU_GROUPS } from '@/constants/systemMenu'

export interface PermissionLike {
  id: number
  code: string
  name: string
  description?: string
  module?: string
}

export interface PermissionGroup<T extends PermissionLike = PermissionLike> {
  key: string
  title: string
  permissions: T[]
  /** 组内子分区（结算管理与系统域卡片有；无则平铺渲染） */
  subGroups?: PermissionSubGroup<T>[]
}

export interface PermissionSubGroup<T extends PermissionLike = PermissionLike> {
  key: string
  title: string
  permissions: T[]
}

/** 模块标识 → 中文标题（与侧边栏菜单名对齐）；系统域卡片标题取自 systemMenu 常量 */
export const MODULE_NAME_MAP: Record<string, string> = {
  customers: '客户管理',
  billing: '结算管理',
  crm_recharge: 'CRM充值管理',
  analytics: '客户分析',
  business_config: '业务配置',
  user_access: '账号与权限',
  open_api: '开放接口',
  ops: '数据与运维',
  files: '文件管理',
  other: '其他权限',
}

/** 卡片显示顺序（按侧边栏一级/二级菜单顺序排列） */
export const MODULE_ORDER: string[] = [
  'customers',
  'billing',
  'crm_recharge',
  'analytics',
  'business_config',
  'user_access',
  'open_api',
  'ops',
  'files',
]

/**
 * 系统域子区的前缀规则：key 为 systemMenu 的 item.key，value 为该页面的权限码前缀。
 * 一张菜单卡聚合多个业务 module（如业务配置 = tags + industry_types + cooperation_statuses
 * + erp_systems），按 code 前缀归属一次命中，且新码 module 未及时归位时仍能落对子区。
 * （历史 module 错位已由 alembic c8d9e0f1a2b3 归位，此处不再是为绕脏数据。）
 */
const SYSTEM_SUB_PREFIXES: Record<string, string[]> = {
  tags: ['tags:'],
  'industry-types': ['industry_types:'],
  'cooperation-statuses': ['cooperation_statuses:'],
  'erp-systems': ['erp_systems:'],
  users: ['users:'],
  roles: ['roles:'],
  'api-keys': ['api_keys:'],
  'balance-whitelist': ['balance_whitelist:'],
}

/** 命中系统域前缀的权限码 → 所属卡片与子区（ops 组无子区，由调用方兜底） */
function systemSubOfCode(code: string): { card: string; sub: string } | null {
  for (const group of SYSTEM_MENU_GROUPS) {
    for (const item of group.items) {
      if (SYSTEM_SUB_PREFIXES[item.key]?.some((prefix) => code.startsWith(prefix))) {
        return { card: group.key, sub: item.key }
      }
    }
  }
  return null
}

/** 权限归属的卡片 key：系统域按前缀 → 运维兜底 → VR 并入结算 → 原 module */
function cardKeyOf<T extends PermissionLike>(perm: T): string {
  const home = systemSubOfCode(perm.code)
  if (home) return home.card
  if (perm.code.startsWith('system:') || perm.code.startsWith('sync_tasks:')) return 'ops'
  if (perm.module === 'vr_settlement') return 'billing'
  return perm.module || 'other'
}

function cardTitle(key: string): string {
  return SYSTEM_MENU_GROUPS.find((group) => group.key === key)?.label ?? MODULE_NAME_MAP[key] ?? key
}

/** 系统域卡片的子区：按 systemMenu 的页面顺序输出，未登记的新码归「其他」 */
function buildSystemSubGroups<T extends PermissionLike>(
  card: string,
  permissions: T[]
): PermissionSubGroup<T>[] {
  const group = SYSTEM_MENU_GROUPS.find((item) => item.key === card)
  if (!group) return []

  const buckets = new Map<string, T[]>()
  for (const perm of permissions) {
    const key = systemSubOfCode(perm.code)?.sub ?? 'other'
    if (!buckets.has(key)) buckets.set(key, [])
    buckets.get(key)!.push(perm)
  }

  return [...group.items.map((item) => item.key), 'other']
    .filter((key) => (buckets.get(key) ?? []).length > 0)
    .map((key) => ({
      key,
      title: group.items.find((item) => item.key === key)?.label ?? '其他',
      permissions: [...buckets.get(key)!].sort((a, b) => a.id - b.id),
    }))
}

/**
 * 按关键词过滤权限（角色权限弹窗搜索用）。
 *
 * 对 name 与 code 做大小写不敏感的子串匹配；keyword 为空/空白时返回原数组。
 * 纯函数，无 UI 依赖，可独立单元测试。
 */
export function filterPermissionsByKeyword<T extends PermissionLike>(
  permissions: T[],
  keyword: string
): T[] {
  const kw = keyword.trim().toLowerCase()
  if (!kw) return permissions
  return permissions.filter(
    (perm) => perm.name.toLowerCase().includes(kw) || perm.code.toLowerCase().includes(kw)
  )
}

/**
 * billing 组内子分区规则：与侧边栏「结算管理」子菜单对应。
 * 按 code 精确映射；未登记的 billing 新码归「其他」子区（兜底防漂移——
 * 新增码忘记登记规则时仍可见、可授权，不会静默消失在平铺列表外）。
 */
const BILLING_SUBGROUP_RULES: { key: string; title: string; codes: string[] }[] = [
  { key: 'general', title: '通用', codes: ['billing:view'] },
  {
    key: 'pricing',
    title: '计费规则',
    codes: ['billing:edit', 'billing:delete', 'billing:pricing_import', 'billing:pricing_export'],
  },
  {
    key: 'package',
    title: '包年套餐',
    codes: [
      'billing:package_edit',
      'billing:package_delete',
      'billing:package_import',
      'billing:package_export',
    ],
  },
  {
    key: 'balance',
    title: '余额管理',
    codes: [
      'billing:recharge',
      'billing:recharge_revoke',
      'billing:balance_import',
      'billing:balance_export',
    ],
  },
  {
    key: 'invoice',
    title: '结算单管理',
    codes: [
      'billing:invoice_import',
      'billing:invoice_export',
      'billing:confirm',
      'billing:detail_status_view',
      'billing:detail_regenerate',
      'billing:invoice_generate',
      'billing:invoice_submit',
    ],
  },
  {
    key: 'vr',
    title: 'VR编辑费用结算',
    codes: [
      'vr_settlement:view',
      'vr_settlement:create',
      'vr_settlement:edit',
      'vr_settlement:delete',
      'vr_settlement:cs_approve',
      'vr_settlement:sales_approve',
      'vr_settlement:confirm',
      'vr_settlement:discount_apply',
    ],
  },
  {
    key: 'approval',
    title: '审批与减免',
    codes: [
      'billing:ops_approve',
      'billing:sales_approve',
      'billing:discount_approve',
      'billing:discount_apply',
    ],
  },
]

/** 将 billing 组权限按业务面拆为子分区；子分区按规则顺序输出，空区过滤，组内按 id 升序。 */
export function buildBillingSubGroups<T extends PermissionLike>(
  permissions: T[]
): PermissionSubGroup<T>[] {
  const codeToRule = new Map<string, string>()
  for (const rule of BILLING_SUBGROUP_RULES) {
    for (const code of rule.codes) {
      codeToRule.set(code, rule.key)
    }
  }
  const ruleByKey = new Map(BILLING_SUBGROUP_RULES.map((rule) => [rule.key, rule]))

  const buckets = new Map<string, T[]>()
  for (const perm of permissions) {
    const key = codeToRule.get(perm.code) ?? 'other'
    if (!buckets.has(key)) buckets.set(key, [])
    buckets.get(key)!.push(perm)
  }

  const orderedKeys = [...BILLING_SUBGROUP_RULES.map((rule) => rule.key), 'other']
  return orderedKeys
    .filter((key) => (buckets.get(key) ?? []).length > 0)
    .map((key) => ({
      key,
      title: ruleByKey.get(key)?.title ?? '其他',
      permissions: [...buckets.get(key)!].sort((a, b) => a.id - b.id),
    }))
}

/**
 * 将权限列表归入菜单域卡片。
 * 未指定 module 的权限归入 "其他权限" 分组。
 * 分组顺序按 MODULE_ORDER 排列；未知模块按标题字母序排在已知模块之后。
 * 每组内的权限按 id 升序排列以确保稳定顺序。
 * billing 与系统域卡片额外填充 subGroups（组内按业务面/页面二级分区）。
 */
export function buildPermissionGroups<T extends PermissionLike>(
  permissions: T[]
): PermissionGroup<T>[] {
  const groups: Record<string, T[]> = {}

  for (const perm of permissions) {
    const key = cardKeyOf(perm)
    if (!groups[key]) {
      groups[key] = []
    }
    groups[key].push(perm)
  }

  const sortedKeys = Object.keys(groups).sort((a, b) => {
    const ia = MODULE_ORDER.indexOf(a)
    const ib = MODULE_ORDER.indexOf(b)
    if (ia !== -1 && ib !== -1) return ia - ib
    if (ia !== -1) return -1
    if (ib !== -1) return 1
    return cardTitle(a).localeCompare(cardTitle(b), 'zh-CN')
  })

  return sortedKeys.map((key) => {
    const sorted = [...(groups[key] ?? [])].sort((a, b) => a.id - b.id)
    const group: PermissionGroup<T> = {
      key,
      title: cardTitle(key),
      permissions: sorted,
    }
    if (key === 'billing') {
      group.subGroups = buildBillingSubGroups(sorted)
    } else if (key === 'business_config' || key === 'user_access' || key === 'open_api') {
      group.subGroups = buildSystemSubGroups(key, sorted)
    }
    return group
  })
}
