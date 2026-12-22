# Implementation Plan

## 顺序清单

### 1. 常量层
- [ ] 新建 `frontend/src/constants/systemMenu.ts`：`SystemMenuItem` / `SystemMenuGroup` 类型 + `SYSTEM_MENU_GROUPS` 4 组数据（含 12 项图标 path、路由、权限码）。
- [ ] 新增 `frontend/src/constants/__tests__/systemMenu.test.ts`：组数、组内项数、key/to 唯一性、权限码非空。

### 2. 侧边栏
- [ ] `AppSidebar.vue`：
  - script 引入 `SYSTEM_MENU_GROUPS`，解构补充 `hoveredSubmenu`、`handleSubmenuHover`。
  - 删除原「系统管理」10 项与「系统工具」2 项的硬编码块，替换为 `v-for` 渲染 4 组（父级 + subnav + flyout）。
  - 新增 `visibleItems(group)` 与 `groupVisible(group)` 辅助。
  - 样式：新增 `.nav-item-wrap { position: relative }`、`.flyout` 与 `.side.collapsed .nav { overflow: visible }`，带 `shortcut:` 注释说明折叠态滚动取舍。
- [ ] `useAppLayout.ts`：
  - `navSections` 的 `system` 段改为由 `SYSTEM_MENU_GROUPS` 派生，删除 `tools` 段；修正 `套餐方案` → `包年套餐`。
  - `isSubmenuActive` 系统分支改为常量查找；删除 10 个硬编码路径。
  - 路由监听改为「命中子项 → 展开所属组」。

### 3. 权限分组
- [ ] `permissionGroups.ts`：
  - 引入 `SYSTEM_MENU_GROUPS`，生成卡片 key/label/顺序与子区标题。
  - 实现 `resolveHome(perm)` 四段规则（精确码 → module 前缀 → vr→billing 合并 → ops 兜底）。
  - `buildPermissionGroups` 先改写归属，再排序分区；`ops` 不生成子区；业务/账号/接口三卡生成按项子区。
  - `BILLING_SUBGROUP_RULES` 增 `vr` 子区与 `billing:recharge_revoke`。
  - 清理 `MODULE_NAME_MAP` / `MODULE_ORDER` 死条目。
- [ ] 更新 `permissionGroups.test.ts`：既有断言随顺序/合并调整；新增归属、子区、兜底用例。

### 4. 验证
- [ ] `cd frontend && pnpm type-check`
- [ ] `cd frontend && pnpm lint`
- [ ] `cd frontend && pnpm vitest run src/constants/__tests__/systemMenu.test.ts src/views/roles/__tests__/permissionGroups.test.ts src/components/layout/__tests__/GlobalSearch.test.ts`
- [ ] 起 dev server，人工核对：
  - 展开态 4 组与子项、当前路由高亮
  - 折叠态 hover 浮层 + 点击跳转
  - 角色权限弹窗 4 张系统卡片与子区、`recharge_revoke` 位置、VR 子区
  - 全局搜索「余额白名单」

## 审查门

- 任何权限码不得因改写丢失：以数据库实测 89 个码为基线，弹窗渲染总数应等于接口返回数（人工或断言校验）。
- 不改后端、不改数据库、不改权限码。
- 组件视觉沿用既有类名，不引入新设计语言。

## 回滚点

- 提交前 `git stash` 可整体回退；本任务单次提交，`git revert <sha>` 即恢复。
