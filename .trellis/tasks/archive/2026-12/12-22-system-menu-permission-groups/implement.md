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

---

## 验收结果（2026-12-22）

**目标**：系统管理 12 项平铺 → 4 个折叠分组；折叠态子菜单可达；权限弹窗分组与侧边栏对齐。

**改动文件**

| 文件 | 变更 |
|---|---|
| `frontend/src/constants/systemMenu.ts` | 新增，菜单单一事实源 |
| `frontend/src/constants/__tests__/systemMenu.test.ts` | 新增，3 例 |
| `frontend/src/components/layout/AppSidebar.vue` | 系统管理区改数据驱动 + flyout（+111/−263） |
| `frontend/src/composables/useAppLayout.ts` | navSections 派生、submenuForPath、展开恢复（+41/−105） |
| `frontend/src/views/roles/permissionGroups.ts` | 菜单域归属 + 子区（+107/−32） |
| `frontend/src/views/roles/__tests__/permissionGroups.test.ts` | 更新 1 例、新增 5 例 |

**静态检查**：`pnpm type-check` 通过；`eslint` 改动文件 0 issue；`prettier --check` 通过。

**单测**：`pnpm vitest run`（systemMenu + permissionGroups + GlobalSearch）= 3 files / 32 tests 全通过。

**实测（headless 浏览器，localhost:5173 + 后端 8000）**

| 场景 | 结果 |
|---|---|
| 展开态侧边栏 | 系统管理下只有 4 个父级；业务配置展开后 4 个子项齐全 |
| 折叠态 hover | `.flyout` 尺寸 148×101，left=65 未被裁剪，显示「API-Key / 余额白名单」 |
| flyout 点击 | 跳转 `/system/balance-whitelist` 并渲染列表页 |
| 父级高亮 + 自动展开 | `/roles` → 账号与权限 active/expanded；`/system/invoice-logs` → 结算管理 active/expanded |
| 权限弹窗 | 9 张卡片：客户管理 8 / 结算管理 32（含 VR 子区、`billing:recharge_revoke`）/ CRM 5 / 客户分析 4 / 业务配置 13（4 子区）/ 账号与权限 14（2 子区）/ 开放接口 5（2 子区）/ 数据与运维 5（平铺）/ 文件管理 3。合计 89 = 数据库权限总数，无丢失 |
| 全局搜索 | 输入「余额白名单」→ 结果「开放接口 / 余额白名单」 |

**遗留**：后端 `permissions.module` 仍有历史错位（5 个业务 manage 码挂在 `system`），本次由前端 code 前缀收敛；若要根治需数据迁移，另行评估。
