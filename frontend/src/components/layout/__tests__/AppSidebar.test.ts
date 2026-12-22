import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick, type Ref } from 'vue'
import AppSidebar from '@/components/layout/AppSidebar.vue'

const pushMock = vi.fn()

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: pushMock }),
  useRoute: () => ({ path: '/', name: 'Home' }),
}))

interface LayoutState {
  sidebarCollapsed: Ref<boolean>
  expandedSubmenu: Ref<string | null>
  hoveredSubmenu: Ref<string | null>
}

// mock 工厂里创建 ref 并把状态暴露给测试，用于驱动折叠/展开与 hover
const layout = vi.hoisted(() => ({ state: null as unknown as LayoutState }))

vi.mock('@/composables/useAppLayout', async () => {
  // 动态 import 是必需的：vi.mock 工厂被提升到文件顶部执行，此时静态 import 尚未初始化
  const { ref, computed } = await import('vue')
  const { visibleNavSections } = await import('@/constants/navigation')

  const state = {
    sidebarCollapsed: ref(false),
    expandedSubmenu: ref<string | null>(null),
    hoveredSubmenu: ref<string | null>(null),
  }
  layout.state = state

  return {
    useAppLayout: () => ({
      sidebarCollapsed: state.sidebarCollapsed,
      mobileMenuOpen: ref(false),
      expandedSubmenu: state.expandedSubmenu,
      hoveredSubmenu: state.hoveredSubmenu,
      navSections: computed(() => visibleNavSections(() => true)),
      toggleSidebar: vi.fn(),
      toggleSubmenu: vi.fn((key: string) => {
        state.expandedSubmenu.value = state.expandedSubmenu.value === key ? null : key
      }),
      handleSubmenuHover: vi.fn((key: string | null) => {
        state.hoveredSubmenu.value = key
      }),
      isParentMenuActive: () => false,
    }),
  }
})

function mountSidebar() {
  return mount(AppSidebar, {
    global: { mocks: { $route: { path: '/', name: 'Home' } } },
  })
}

describe('AppSidebar', () => {
  beforeEach(() => {
    pushMock.mockReset()
    layout.state.sidebarCollapsed.value = false
    layout.state.expandedSubmenu.value = null
    layout.state.hoveredSubmenu.value = null
  })

  it('渲染 6 个可折叠父级，展开态每个都带非空 subnav 且无浮层', () => {
    const wrapper = mountSidebar()
    const groups = wrapper.findAll('.nav-item-wrap')

    expect(groups).toHaveLength(6)
    for (const group of groups) {
      expect(group.findAll('.subnav .nav-btn.sub').length).toBeGreaterThan(0)
      expect(group.find('.flyout').exists()).toBe(false)
    }
  })

  it('折叠态逐组 hover 都出现浮层，条目与 subnav 完全一致；移开即消失', async () => {
    layout.state.sidebarCollapsed.value = true
    const wrapper = mountSidebar()
    await nextTick()

    const groups = wrapper.findAll('.nav-item-wrap')
    expect(groups).toHaveLength(6)
    // 折叠态未 hover：没有任何浮层，子菜单不可见
    expect(wrapper.findAll('.flyout')).toHaveLength(0)
    expect(wrapper.find('.subnav').isVisible()).toBe(false)

    for (const group of groups) {
      await group.trigger('mouseenter')
      await nextTick()

      const flyout = group.find('.flyout')
      expect(flyout.exists()).toBe(true)
      // 浮层与展开态子菜单必须同源，否则会出现「两处条目不一致」
      expect(flyout.findAll('.nav-btn.sub').map((node) => node.text())).toEqual(
        group.findAll('.subnav .nav-btn.sub').map((node) => node.text())
      )

      await group.trigger('mouseleave')
      await nextTick()
      expect(group.find('.flyout').exists()).toBe(false)
    }
  })

  it('点击浮层子项跳转对应路由', async () => {
    layout.state.sidebarCollapsed.value = true
    const wrapper = mountSidebar()
    await nextTick()

    const billingGroup = wrapper
      .findAll('.nav-item-wrap')
      .find((group) => group.text().includes('结算管理'))!
    await billingGroup.trigger('mouseenter')
    await nextTick()

    const target = billingGroup
      .findAll('.flyout .nav-btn.sub')
      .find((node) => node.text() === '计费规则')!
    await target.trigger('click')

    expect(pushMock).toHaveBeenCalledWith('/billing/pricing-rules')
  })
})
