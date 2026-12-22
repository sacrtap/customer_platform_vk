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
      <div v-for="section in navSections" :key="section.key" class="nav-group">
        <div class="nav-title">{{ section.title }}</div>
        <template v-for="entry in section.items" :key="entry.key">
          <button
            v-if="entry.kind === 'link'"
            class="nav-btn"
            :class="{ active: matchesMenuItem($route.path, entry.to) }"
            :aria-current="matchesMenuItem($route.path, entry.to) ? 'page' : undefined"
            @click="goTo(entry.to)"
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
                <path v-for="(d, i) in entry.icon" :key="i" :d="d" /></svg
            ></span>
            <span class="nav-text">{{ entry.label }}</span>
          </button>

          <div
            v-else
            class="nav-item-wrap"
            @mouseenter="handleSubmenuHover(entry.key)"
            @mouseleave="handleSubmenuHover(null)"
          >
            <div
              class="nav-parent"
              :class="{ active: isParentMenuActive(entry.key) }"
              :aria-expanded="expandedSubmenu === entry.key"
              @click="toggleSubmenu(entry.key)"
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
                    <path v-for="(d, i) in entry.icon" :key="i" :d="d" /></svg
                ></span>
                <span class="nav-text">{{ entry.label }}</span>
              </div>
              <span class="chev">▼</span>
            </div>
            <div v-show="expandedSubmenu === entry.key && !sidebarCollapsed" class="subnav">
              <button
                v-for="child in entry.children"
                :key="child.key"
                class="nav-btn sub"
                :class="{ active: isChildActive(child) }"
                @click="goTo(child.to)"
              >
                {{ child.label }}
              </button>
            </div>
            <!-- 折叠态悬浮子菜单：与 .subnav 共用 entry.children，依赖 .side.collapsed .nav 放开 overflow -->
            <div v-if="sidebarCollapsed && hoveredSubmenu === entry.key" class="flyout">
              <div class="flyout-title">{{ entry.label }}</div>
              <button
                v-for="child in entry.children"
                :key="child.key"
                class="nav-btn sub"
                :class="{ active: isChildActive(child) }"
                @click="goTo(child.to)"
              >
                {{ child.label }}
              </button>
            </div>
          </div>
        </template>
      </div>
    </nav>
  </aside>
</template>

<script setup lang="ts">
import { useRoute, useRouter } from 'vue-router'
import { useAppLayout } from '@/composables/useAppLayout'
import { isNavChildActive, matchesMenuItem, type NavChild } from '@/constants/navigation'

const emit = defineEmits<{
  'close-mobile': []
}>()

const route = useRoute()
const router = useRouter()
const {
  sidebarCollapsed,
  mobileMenuOpen,
  expandedSubmenu,
  hoveredSubmenu,
  navSections,
  toggleSidebar,
  toggleSubmenu,
  handleSubmenuHover,
  isParentMenuActive,
} = useAppLayout()

const isChildActive = (child: NavChild) => isNavChildActive(route.path, route.name, child)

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
