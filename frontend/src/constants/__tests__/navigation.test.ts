import { describe, it, expect } from 'vitest'
import {
  NAV_SECTIONS,
  matchesMenuItem,
  isNavChildActive,
  visibleNavSections,
  type NavEntry,
  type NavGroup,
} from '@/constants/navigation'

const allEntries = (): NavEntry[] => NAV_SECTIONS.flatMap((section) => section.items)
const allGroups = (): NavGroup[] =>
  allEntries().filter((entry): entry is NavGroup => entry.kind === 'group')

describe('NAV_SECTIONS', () => {
  it('包含 6 个可折叠父级：结算管理、客户分析、系统管理 4 组', () => {
    expect(allGroups().map((group) => group.key)).toEqual([
      'billing',
      'analytics',
      'business_config',
      'user_access',
      'open_api',
      'ops',
    ])
  })

  it('每个父级都有非空子项，所有路径以 / 开头，key 全局唯一', () => {
    const keys: string[] = []
    for (const section of NAV_SECTIONS) {
      expect(section.title.length).toBeGreaterThan(0)
      for (const entry of section.items) {
        keys.push(entry.key)
        if (entry.kind === 'link') {
          expect(entry.to.startsWith('/')).toBe(true)
          expect(entry.icon.length).toBeGreaterThan(0)
          continue
        }
        expect(entry.children.length).toBeGreaterThan(0)
        for (const child of entry.children) {
          keys.push(child.key)
          expect(child.to.startsWith('/')).toBe(true)
        }
      }
    }
    // key 重复会让 v-for 的 :key 冲突，也是「新增菜单没换 key」的早期信号
    expect(new Set(keys).size).toBe(keys.length)
  })

  it('结算单日志挂在 /system 路由下但归属结算管理（子项声明在 billing）', () => {
    const billing = allGroups().find((group) => group.key === 'billing')!
    expect(billing.children.some((child) => child.to === '/system/invoice-logs')).toBe(true)
  })
})

describe('matchesMenuItem', () => {
  it('精确与子路径命中，首页只精确命中', () => {
    expect(matchesMenuItem('/', '/')).toBe(true)
    expect(matchesMenuItem('/customers', '/')).toBe(false)
    expect(matchesMenuItem('/billing/invoices', '/billing/invoices')).toBe(true)
    expect(matchesMenuItem('/billing/invoices/42', '/billing/invoices')).toBe(true)
    expect(matchesMenuItem('/billing/invoices-x', '/billing/invoices')).toBe(false)
  })
})

describe('isNavChildActive', () => {
  it('登记 routeName 的按路由名判定，详情页保持高亮', () => {
    const child = {
      key: 'invoices',
      label: '结算单管理',
      to: '/billing/invoices',
      routeName: 'Invoices',
    }
    expect(isNavChildActive('/billing/invoices/42', 'Invoices', child)).toBe(true)
    expect(isNavChildActive('/billing/invoices/42', 'Other', child)).toBe(false)
  })

  it('未登记 routeName 的按路径判定', () => {
    const child = { key: 'payment', label: '回款分析', to: '/analytics/payment' }
    expect(isNavChildActive('/analytics/payment', 'Payment', child)).toBe(true)
    expect(isNavChildActive('/analytics/consumption', 'Consumption', child)).toBe(false)
  })
})

describe('visibleNavSections', () => {
  it('只有 vr_settlement:view 时结算管理仍可见但只含 VR 项，其余父级隐藏', () => {
    const sections = visibleNavSections((code) => code === 'vr_settlement:view')
    const entries = sections.flatMap((section) => section.items)
    const billing = entries.find((entry) => entry.key === 'billing') as NavGroup

    expect(billing.children.map((child) => child.key)).toEqual(['vr-settlements'])
    expect(entries.map((entry) => entry.key)).not.toContain('analytics')
    expect(entries.map((entry) => entry.key)).not.toContain('user_access')
  })

  it('无任何权限时只剩无权限门控的运营工作台', () => {
    const sections = visibleNavSections(() => false)
    expect(sections.flatMap((section) => section.items).map((entry) => entry.key)).toEqual(['home'])
    expect(sections.map((section) => section.key)).toEqual(['overview'])
  })

  it('全部放行时每个父级的子项完整保留', () => {
    const sections = visibleNavSections(() => true)
    const billing = sections
      .flatMap((section) => section.items)
      .find((entry) => entry.key === 'billing') as NavGroup
    expect(billing.children).toHaveLength(6)
    expect(sections).toHaveLength(4)
  })
})
