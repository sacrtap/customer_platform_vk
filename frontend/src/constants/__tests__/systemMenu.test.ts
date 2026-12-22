import { describe, it, expect } from 'vitest'
import { SYSTEM_MENU_GROUPS } from '../systemMenu'

describe('SYSTEM_MENU_GROUPS', () => {
  it('keeps the four menu groups in sidebar order with expected sizes', () => {
    expect(SYSTEM_MENU_GROUPS.map((g) => g.key)).toEqual([
      'business_config',
      'user_access',
      'open_api',
      'ops',
    ])
    expect(SYSTEM_MENU_GROUPS.map((g) => g.label)).toEqual([
      '业务配置',
      '账号与权限',
      '开放接口',
      '数据与运维',
    ])
    expect(SYSTEM_MENU_GROUPS.map((g) => g.items.length)).toEqual([4, 2, 2, 4])
  })

  it('has unique item keys and routes across all groups', () => {
    const items = SYSTEM_MENU_GROUPS.flatMap((g) => g.items)
    expect(new Set(items.map((i) => i.key)).size).toBe(items.length)
    expect(new Set(items.map((i) => i.to)).size).toBe(items.length)
  })

  it('gives every item a route, a permission code and an icon', () => {
    for (const item of SYSTEM_MENU_GROUPS.flatMap((g) => g.items)) {
      expect(item.to.startsWith('/')).toBe(true)
      expect(item.permission).toMatch(/^[a-z_]+:[a-z_]+$/)
      expect(item.icon.length).toBeGreaterThan(0)
    }
  })
})
