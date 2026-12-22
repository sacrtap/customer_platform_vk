import { ref, computed, watch, onMounted } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { Message } from '@arco-design/web-vue'
import { useUserStore } from '@/stores/user'
import { NAV_SECTIONS, matchesMenuItem, visibleNavSections } from '@/constants/navigation'

export type { NavChild, NavEntry, NavGroup, NavLink, NavSection } from '@/constants/navigation'

// ─── Module-level singleton state ────────────────────────────────
const sidebarCollapsed = ref(false)
const expandedSubmenu = ref<string | null>(null)
const hoveredSubmenu = ref<string | null>(null)
const mobileMenuOpen = ref(false)
let initialized = false

export function useAppLayout() {
  const router = useRouter()
  const route = useRoute()
  const userStore = useUserStore()

  // ─── 导航菜单数据（按分组，已按权限过滤；与全局搜索共用同一结构） ───
  const navSections = computed(() =>
    visibleNavSections((permission) => userStore.hasPermission(permission))
  )

  // ─── 当前页面标题（保留原 route.name 映射） ─────────────────────
  const pageTitle = computed(() => {
    const routeMap: Record<string, string> = {
      Home: '仪表盘',
      Profile: '个人信息',
      Customers: '客户管理',
      CustomerDetail: '客户详情',
      Balance: '余额管理',
      PricingRules: '计费规则',
      VrSettlements: 'VR编辑费用结算',
      Tags: '标签管理',
      Users: '用户管理',
      Roles: '角色权限',
      SyncLogs: '同步日志',
      IndustryTypes: '行业类型',
      CooperationStatuses: '合作状态',
      AuditLogs: '审计日志',
    }
    return routeMap[route.name as string] || '仪表盘'
  })

  const can = (permission: string) => userStore.hasPermission(permission)
  const currentUser = computed(() => userStore.userInfo)
  const userPermissions = computed(() => userStore.permissions)

  // ─── 方法 ──────────────────────────────────────────────────────
  const toggleSidebar = () => {
    sidebarCollapsed.value = !sidebarCollapsed.value
    localStorage.setItem('prototype-sidebar-collapsed', String(sidebarCollapsed.value))
  }
  const toggleMobileMenu = () => {
    mobileMenuOpen.value = !mobileMenuOpen.value
    // 移动端打开侧边栏时，强制取消折叠态，确保菜单文字和子菜单可见可点击
    if (mobileMenuOpen.value && sidebarCollapsed.value) {
      sidebarCollapsed.value = false
    }
  }
  const closeMobileMenu = () => {
    mobileMenuOpen.value = false
  }
  const toggleSubmenu = (menu: string) => {
    if (sidebarCollapsed.value) return
    expandedSubmenu.value = expandedSubmenu.value === menu ? null : menu
  }
  const handleSubmenuHover = (menu: string | null) => {
    if (sidebarCollapsed.value) hoveredSubmenu.value = menu
  }

  /**
   * 路径对应的可折叠父级 key，供高亮与自动展开共用。
   * 按 NAV_SECTIONS 声明顺序匹配：结算单日志挂在 /system 路由下，
   * 但它在 billing 的 children 中、且 billing 声明在系统管理之前，故先命中 billing。
   */
  const submenuForPath = (path: string): string | null => {
    for (const section of NAV_SECTIONS) {
      for (const entry of section.items) {
        if (
          entry.kind === 'group' &&
          entry.children.some((child) => matchesMenuItem(path, child.to))
        ) {
          return entry.key
        }
      }
    }
    return null
  }

  const isSubmenuActive = (submenu: string): boolean => submenuForPath(route.path) === submenu
  const isParentMenuActive = (menu: string): boolean => isSubmenuActive(menu)

  const handleLogout = () => {
    userStore.logout()
    Message.success('已退出登录')
    router.push('/login')
  }

  // ─── 监听（仅注册一次） ─────────────────────────────────────────
  if (!initialized) {
    initialized = true
    watch(
      () => route.path,
      (newPath) => {
        expandedSubmenu.value = submenuForPath(newPath)
        mobileMenuOpen.value = false
      },
      { immediate: true }
    )

    watch(sidebarCollapsed, (c) => {
      expandedSubmenu.value = c ? null : submenuForPath(route.path)
    })

    onMounted(() => {
      const saved = localStorage.getItem('prototype-sidebar-collapsed')
      if (saved !== null) sidebarCollapsed.value = saved === 'true'
      if (userStore.isTokenExpired()) {
        userStore.logout()
        Message.warning('登录已过期，请重新登录')
        router.push('/login')
      }
    })
  }

  return {
    sidebarCollapsed,
    expandedSubmenu,
    hoveredSubmenu,
    mobileMenuOpen,
    navSections,
    pageTitle,
    currentUser,
    userPermissions,
    can,
    toggleSidebar,
    toggleMobileMenu,
    closeMobileMenu,
    toggleSubmenu,
    handleSubmenuHover,
    isSubmenuActive,
    isParentMenuActive,
    handleLogout,
  }
}
