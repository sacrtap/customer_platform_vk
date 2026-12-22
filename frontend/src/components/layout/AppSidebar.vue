<template>
  <aside :class="['side', { collapsed: sidebarCollapsed, 'mobile-open': mobileMenuOpen }]">
    <!-- 折叠/展开浮动按钮 -->
    <button
      class="toggle-btn desktop-only"
      :aria-label="sidebarCollapsed ? '展开侧边栏' : '收起侧边栏'"
      :aria-expanded="!sidebarCollapsed"
      @click="toggleSidebar"
    >
      <svg
        width="14"
        height="14"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="3"
        stroke-linecap="round"
        stroke-linejoin="round"
      >
        <path :d="sidebarCollapsed ? 'M9 5l7 7-7 7' : 'M15 19l-7-7 7-7'" />
      </svg>
    </button>

    <!-- 品牌区 -->
    <div class="brand">
      <div class="mark">VK</div>
      <div class="brand-text">
        <div class="brand-name">客户运营中台</div>
        <div class="brand-sub">Customer Platform</div>
      </div>
    </div>

    <!-- 导航区 -->
    <nav class="nav" aria-label="主导航">
      <!-- 总览组 -->
      <div class="nav-group">
        <div class="nav-title">总览</div>
        <button
          class="nav-btn"
          :class="{ active: $route.path === '/' }"
          :aria-current="$route.path === '/' ? 'page' : undefined"
          @click="goTo('/')"
        >
          <span class="nav-icon"
            ><svg
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
            >
              <path
                d="M3 12l2-2m0 0l7-7 7 7M5 10v10a1 1 0 001 1h3m10-11l2 2m-2-2v10a1 1 0 01-1 1h-3m-6 0a1 1 0 001-1v-4a1 1 0 011-1h2a1 1 0 011 1v4a1 1 0 001 1m-6 0h6"
              /></svg
          ></span>
          <span class="nav-text">运营工作台</span>
        </button>
      </div>

      <!-- 核心功能组 -->
      <div class="nav-group">
        <div class="nav-title">核心功能</div>
        <button
          v-if="can('customers:view')"
          class="nav-btn"
          :class="{ active: $route.path.startsWith('/customers') }"
          :aria-current="$route.path.startsWith('/customers') ? 'page' : undefined"
          @click="goTo('/customers')"
        >
          <span class="nav-icon"
            ><svg
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
            >
              <path
                d="M17 20h5v-2a3 3 0 00-5.356-1.857M17 20H7m10 0v-2c0-.656-.126-1.283-.356-1.857M7 20H2v-2a3 3 0 015.356-1.857M7 20v-2c0-.656.126-1.283.356-1.857m0 0a5.002 5.002 0 019.288 0M15 7a3 3 0 11-6 0 3 3 0 016 0zm6 3a2 2 0 11-4 0 2 2 0 014 0zM7 10a2 2 0 11-4 0 2 2 0 014 0z"
              /></svg
          ></span>
          <span class="nav-text">客户管理</span>
        </button>

        <div
          v-if="can('billing:view') || can('vr_settlement:view')"
          class="nav-item-wrap"
          @mouseenter="handleSubmenuHover('billing')"
          @mouseleave="handleSubmenuHover(null)"
        >
          <div
            class="nav-parent"
            :class="{ active: isParentMenuActive('billing') }"
            :aria-expanded="expandedSubmenu === 'billing'"
            @click="toggleSubmenu('billing')"
          >
            <div class="nav-main">
              <span class="nav-icon"
                ><svg
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path
                    d="M12 8c-1.657 0-3 .895-3 2s1.343 2 3 2 3 .895 3 2-1.343 2-3 2m0-8c1.11 0 2.08.402 2.599 1M12 8V7m0 1v8m0 0v1m0-1c-1.11 0-2.08-.402-2.599-1M21 12a9 9 0 11-18 0 9 9 0 0118 0z"
                  /></svg
              ></span>
              <span class="nav-text">结算管理</span>
            </div>
            <span class="chev">▼</span>
          </div>
          <div v-show="expandedSubmenu === 'billing' && !sidebarCollapsed" class="subnav">
            <button
              v-for="item in billingItems"
              :key="item.to"
              class="nav-btn sub"
              :class="{ active: $route.name === item.routeName }"
              @click="goTo(item.to)"
            >
              {{ item.label }}
            </button>
          </div>
          <!-- 折叠态悬浮子菜单：依赖 .side.collapsed .nav 放开 overflow，见样式注释 -->
          <div v-if="sidebarCollapsed && hoveredSubmenu === 'billing'" class="flyout">
            <div class="flyout-title">结算管理</div>
            <button
              v-for="item in billingItems"
              :key="item.to"
              class="nav-btn sub"
              :class="{ active: $route.name === item.routeName }"
              @click="goTo(item.to)"
            >
              {{ item.label }}
            </button>
          </div>
        </div>

        <button
          v-if="can('crm_recharge:view')"
          class="nav-btn"
          :class="{ active: $route.path.startsWith('/crm-recharge') }"
          :aria-current="$route.path.startsWith('/crm-recharge') ? 'page' : undefined"
          @click="goTo('/crm-recharge')"
        >
          <span class="nav-icon"
            ><svg
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
            >
              <path
                d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15"
              /></svg
          ></span>
          <span class="nav-text">CRM充值管理</span>
        </button>
      </div>

      <!-- 运营分析组 -->
      <div class="nav-group">
        <div class="nav-title">运营分析</div>
        <div
          v-if="can('analytics:view')"
          class="nav-item-wrap"
          @mouseenter="handleSubmenuHover('analytics')"
          @mouseleave="handleSubmenuHover(null)"
        >
          <div
            class="nav-parent"
            :class="{ active: isParentMenuActive('analytics') }"
            :aria-expanded="expandedSubmenu === 'analytics'"
            @click="toggleSubmenu('analytics')"
          >
            <div class="nav-main">
              <span class="nav-icon"
                ><svg
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path
                    d="M9 19v-6a2 2 0 00-2-2H5a2 2 0 00-2 2v6a2 2 0 002 2h2a2 2 0 002-2zm0 0V9a2 2 0 012-2h2a2 2 0 012 2v10m-6 0a2 2 0 002 2h2a2 2 0 002-2m0 0V5a2 2 0 012-2h2a2 2 0 012 2v14a2 2 0 01-2 2h-2a2 2 0 01-2-2z"
                  /></svg
              ></span>
              <span class="nav-text">客户分析</span>
            </div>
            <span class="chev">▼</span>
          </div>
          <div v-show="expandedSubmenu === 'analytics' && !sidebarCollapsed" class="subnav">
            <button
              v-for="item in analyticsItems"
              :key="item.to"
              class="nav-btn sub"
              :class="{ active: $route.path === item.to }"
              @click="goTo(item.to)"
            >
              {{ item.label }}
            </button>
          </div>
          <!-- 折叠态悬浮子菜单：依赖 .side.collapsed .nav 放开 overflow，见样式注释 -->
          <div v-if="sidebarCollapsed && hoveredSubmenu === 'analytics'" class="flyout">
            <div class="flyout-title">客户分析</div>
            <button
              v-for="item in analyticsItems"
              :key="item.to"
              class="nav-btn sub"
              :class="{ active: $route.path === item.to }"
              @click="goTo(item.to)"
            >
              {{ item.label }}
            </button>
          </div>
        </div>
      </div>

      <!-- 系统管理组 -->
      <div class="nav-group">
        <div class="nav-title">系统管理</div>
        <div
          v-for="group in SYSTEM_MENU_GROUPS"
          :key="group.key"
          class="nav-item-wrap"
          @mouseenter="handleSubmenuHover(group.key)"
          @mouseleave="handleSubmenuHover(null)"
        >
          <template v-if="visibleItems(group).length > 0">
            <div
              class="nav-parent"
              :class="{ active: isParentMenuActive(group.key) }"
              :aria-expanded="expandedSubmenu === group.key"
              @click="toggleSubmenu(group.key)"
            >
              <div class="nav-main">
                <span class="nav-icon"
                  ><svg
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    stroke-width="2"
                    stroke-linecap="round"
                    stroke-linejoin="round"
                  >
                    <path v-for="(d, i) in group.icon" :key="i" :d="d" /></svg
                ></span>
                <span class="nav-text">{{ group.label }}</span>
              </div>
              <span class="chev">▼</span>
            </div>
            <div v-show="expandedSubmenu === group.key && !sidebarCollapsed" class="subnav">
              <button
                v-for="item in visibleItems(group)"
                :key="item.key"
                class="nav-btn sub"
                :class="{ active: $route.path === item.to }"
                @click="goTo(item.to)"
              >
                {{ item.label }}
              </button>
            </div>
            <!-- 折叠态悬浮子菜单：依赖 .side.collapsed .nav 放开 overflow，见样式注释 -->
            <div v-if="sidebarCollapsed && hoveredSubmenu === group.key" class="flyout">
              <div class="flyout-title">{{ group.label }}</div>
              <button
                v-for="item in visibleItems(group)"
                :key="item.key"
                class="nav-btn sub"
                :class="{ active: $route.path === item.to }"
                @click="goTo(item.to)"
              >
                {{ item.label }}
              </button>
            </div>
          </template>
        </div>
      </div>
    </nav>
  </aside>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { useAppLayout } from '@/composables/useAppLayout'
import { SYSTEM_MENU_GROUPS, type SystemMenuGroup } from '@/constants/systemMenu'

const emit = defineEmits<{
  'close-mobile': []
}>()

const router = useRouter()
const {
  sidebarCollapsed,
  mobileMenuOpen,
  expandedSubmenu,
  hoveredSubmenu,
  can,
  toggleSidebar,
  toggleSubmenu,
  handleSubmenuHover,
  isParentMenuActive,
} = useAppLayout()

const visibleItems = (group: SystemMenuGroup) => group.items.filter((item) => can(item.permission))

/**
 * 结算管理 / 客户分析子菜单：展开态与折叠态浮层共用同一份数据，
 * 避免两处渲染逻辑漂移（历史上折叠态只给系统管理做了浮层）。
 */
const billingItems = computed(() =>
  [
    {
      label: '余额管理',
      to: '/billing/balances',
      permission: 'billing:view',
      routeName: 'Balance',
    },
    {
      label: '计费规则',
      to: '/billing/pricing-rules',
      permission: 'billing:view',
      routeName: 'PricingRules',
    },
    {
      label: '包年套餐',
      to: '/billing/package-plans',
      permission: 'billing:view',
      routeName: 'PackagePlans',
    },
    {
      label: '结算单管理',
      to: '/billing/invoices',
      permission: 'billing:view',
      routeName: 'Invoices',
    },
    {
      label: 'VR编辑费用结算',
      to: '/billing/vr-settlements',
      permission: 'vr_settlement:view',
      routeName: 'VrSettlements',
    },
    {
      label: '结算单日志',
      to: '/system/invoice-logs',
      permission: 'billing:detail_status_view',
      routeName: 'InvoiceLogs',
    },
  ].filter((item) => can(item.permission))
)

const analyticsItems = computed(() =>
  [
    { label: '消耗分析', to: '/analytics/consumption', permission: 'analytics:view' },
    { label: '回款分析', to: '/analytics/payment', permission: 'analytics:view' },
    { label: '健康度分析', to: '/analytics/health', permission: 'analytics:view' },
    { label: '画像分析', to: '/analytics/profile', permission: 'analytics:view' },
    { label: '预测消费', to: '/analytics/forecast', permission: 'analytics:view' },
  ].filter((item) => can(item.permission))
)

const goTo = (path: string) => {
  router.push(path)
  emit('close-mobile')
}
</script>

<style scoped>
.side {
  position: sticky;
  top: 0;
  height: 100vh;
  background:
    radial-gradient(circle at 20% 0%, rgba(37, 99, 235, 0.28), transparent 32%),
    linear-gradient(180deg, #111c33 0%, #0b1220 100%);
  color: #cbd5e1;
  padding: 16px 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  overflow: visible;
  border-right: 1px solid rgba(148, 163, 184, 0.16);
  z-index: 30;
}

/* ─── 折叠/展开按钮 ─── */
.toggle-btn {
  position: absolute;
  top: 22px;
  right: -17px;
  width: 34px;
  height: 34px;
  z-index: 80;
  border: 1px solid rgba(147, 197, 253, 0.24);
  background: linear-gradient(135deg, #1d4ed8, #0891b2);
  color: white;
  border-radius: 999px;
  padding: 0;
  cursor: pointer;
  display: grid;
  place-items: center;
  font-weight: 900;
  box-shadow: 0 10px 26px rgba(15, 23, 42, 0.3);
  transition:
    background 0.18s ease,
    box-shadow 0.18s ease,
    transform 0.18s ease;
}

.toggle-btn:hover {
  transform: translateX(2px);
  box-shadow: 0 12px 30px rgba(37, 99, 235, 0.38);
}

/* ─── 品牌区 ─── */
.brand {
  height: 42px;
  display: flex;
  gap: 10px;
  align-items: center;
  color: white;
  font-weight: 850;
  font-size: 16px;
  line-height: 1.2;
  transition: gap 0.25s ease;
}

.mark {
  width: 36px;
  height: 36px;
  border-radius: 13px;
  background: linear-gradient(135deg, #3b82f6, #06b6d4);
  display: grid;
  place-items: center;
  color: white;
  font-weight: 900;
  font-size: 14px;
  box-shadow: 0 10px 28px rgba(37, 99, 235, 0.34);
  flex-shrink: 0;
}

.brand-text {
  min-width: 0;
  overflow: hidden;
}

.brand-name {
  font-size: 14px;
  font-weight: 850;
  color: white;
  white-space: nowrap;
}

.brand-sub {
  font-size: 10px;
  font-weight: 600;
  color: #93a4b8;
  letter-spacing: 0.04em;
}

/* ─── 导航区 ─── */
.nav {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 7px;
  overflow-y: auto;
  overflow-x: visible;
}

.nav::-webkit-scrollbar {
  width: 4px;
}

.nav::-webkit-scrollbar-thumb {
  background: rgba(255, 255, 255, 0.1);
  border-radius: 2px;
}

.nav-group {
  display: grid;
  gap: 4px;
  overflow: visible;
  border: 1px solid rgba(148, 163, 184, 0.1);
  border-radius: 16px;
  padding: 6px;
  background: rgba(15, 23, 42, 0.2);
}

.nav-title {
  padding: 2px 9px 1px;
  color: #93a4b8;
  font-size: 10px;
  font-weight: 850;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  white-space: nowrap;
}

.nav-btn {
  border: 0;
  background: transparent;
  color: #cbd5e1;
  text-align: left;
  padding: 8px 10px;
  border-radius: 12px;
  cursor: pointer;
  font: inherit;
  display: flex;
  gap: 10px;
  align-items: center;
  min-height: 34px;
  transition:
    background 0.18s ease,
    color 0.18s ease,
    box-shadow 0.18s ease;
  white-space: nowrap;
}

.nav-btn:hover {
  background: rgba(255, 255, 255, 0.09);
  color: white;
}

.nav-btn.active {
  background: linear-gradient(90deg, rgba(59, 130, 246, 0.24), rgba(6, 182, 212, 0.12));
  color: white;
  box-shadow: inset 0 0 0 1px rgba(125, 211, 252, 0.12);
}

.nav-btn.active .nav-icon {
  color: #67e8f9;
}

.nav-icon {
  width: 18px;
  height: 18px;
  display: inline-grid;
  place-items: center;
  flex-shrink: 0;
  color: #93c5fd;
}

.nav-icon svg {
  width: 18px;
  height: 18px;
  stroke: currentColor;
  stroke-width: 2;
  fill: none;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.nav-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  font-weight: 600;
}

/* ─── 父菜单 ─── */
.nav-parent {
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 10px;
  border-radius: 12px;
  color: #cbd5e1;
  font-size: 13px;
  font-weight: 600;
  transition:
    background 0.18s ease,
    color 0.18s ease;
  user-select: none;
}

.nav-parent:hover {
  background: rgba(255, 255, 255, 0.09);
  color: white;
}

.nav-parent.active {
  background: linear-gradient(90deg, rgba(59, 130, 246, 0.24), rgba(6, 182, 212, 0.12));
  color: white;
  box-shadow: inset 0 0 0 1px rgba(125, 211, 252, 0.12);
}

.nav-parent.active .nav-icon {
  color: #67e8f9;
}

.nav-main {
  display: flex;
  align-items: center;
  gap: 10px;
}

/* ─── 折叠态悬浮子菜单容器 ─── */
.nav-item-wrap {
  position: relative;
}

.flyout {
  position: absolute;
  left: calc(100% + 8px);
  top: 0;
  z-index: 90;
  min-width: 148px;
  padding: 8px;
  display: grid;
  gap: 2px;
  border-radius: 14px;
  background: linear-gradient(180deg, #16233c 0%, #101a2c 100%);
  border: 1px solid rgba(148, 163, 184, 0.22);
  box-shadow: 0 18px 40px rgba(2, 6, 23, 0.45);
}

.flyout-title {
  padding: 2px 8px 6px;
  color: #93a4b8;
  font-size: 10px;
  font-weight: 850;
  letter-spacing: 0.08em;
  white-space: nowrap;
}

.flyout .nav-btn.sub {
  white-space: nowrap;
}

.chev {
  color: #8aa0b8;
  font-size: 10px;
  transition: transform 0.18s ease;
}

.nav-parent[aria-expanded='true'] .chev {
  transform: rotate(180deg);
}

/* ─── 子菜单 ─── */
.subnav {
  display: grid;
  gap: 1px;
  margin: 0 0 2px 17px;
  padding-left: 8px;
  border-left: 1px solid rgba(148, 163, 184, 0.22);
}

.nav-btn.sub {
  padding: 5px 8px;
  min-height: 28px;
  font-size: 12px;
  color: #b6c3d1;
  border-radius: 8px;
}

.nav-btn.sub:hover {
  background: rgba(255, 255, 255, 0.09);
  color: white;
}

.nav-btn.sub.active {
  background: linear-gradient(90deg, rgba(59, 130, 246, 0.24), rgba(6, 182, 212, 0.12));
  color: white;
  box-shadow: inset 0 0 0 1px rgba(125, 211, 252, 0.12);
}

/* ─── 折叠态 ───
   使用 .side.collapsed 而非 .shell.collapsed
   原因：.shell 是 Dashboard.vue 的元素，在 scoped CSS 中使用 .shell.collapsed
   会导致 Vue 编译异常，display:none 直接作用于 .shell 元素本身，引发白屏
   .side 是本组件的根元素 <aside>，自身已绑定 { collapsed: sidebarCollapsed } 类
*/

.side.collapsed .brand {
  justify-content: center;
  gap: 0;
}

.side.collapsed .nav {
  align-items: center;
  gap: 6px;
  /* shortcut: 折叠态放开溢出以渲染悬浮子菜单；图标总数超过一屏时需改用 portal 浮层 */
  overflow: visible;
}

/* 悬浮子菜单在折叠态恢复为文字行高，覆盖图标按钮尺寸 */
.side.collapsed .flyout .nav-btn {
  width: auto;
  height: auto;
  min-height: 28px;
  padding: 5px 8px;
  justify-content: flex-start;
}

.side.collapsed .nav-group {
  width: 44px;
  padding: 0;
  border-color: transparent;
  background: transparent;
  border-radius: 14px;
  gap: 6px;
}

.side.collapsed .nav-btn {
  width: 40px;
  height: 40px;
  min-height: 40px;
  padding: 0;
  justify-content: center;
  border-radius: 14px;
}

.side.collapsed .nav-parent {
  width: 40px;
  height: 40px;
  padding: 0;
  justify-content: center;
  border-radius: 14px;
}

.side.collapsed .nav-main {
  gap: 0;
}

.side.collapsed .nav-icon {
  width: 20px;
  height: 20px;
}

.side.collapsed .nav-icon svg {
  width: 20px;
  height: 20px;
}

.side.collapsed .brand-text,
.side.collapsed .nav-title,
.side.collapsed .nav-text,
.side.collapsed .chev,
.side.collapsed .subnav {
  opacity: 0;
  visibility: hidden;
  display: none !important;
}

/* ─── 响应式 ─── */
@media (max-width: 1100px) {
  .side {
    position: fixed;
    left: 0;
    top: 0;
    width: 189px !important;
    transform: translateX(-100%);
    transition: transform 0.25s ease;
  }

  .side.mobile-open {
    transform: translateX(0);
    box-shadow: 0 0 20px rgba(0, 0, 0, 0.3);
    z-index: 100;
  }

  .toggle-btn {
    display: none;
  }
}
</style>
