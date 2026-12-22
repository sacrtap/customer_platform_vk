# Design

## 1. 数据契约：系统菜单分组常量

新增 `frontend/src/constants/systemMenu.ts`（唯一事实源）：

```ts
export interface SystemMenuItem {
  key: string        // 稳定标识，用于全局搜索与路由激活
  label: string      // 侧边栏文案
  to: string         // 路由路径
  permission: string // 可见性权限码（沿用现有码，不改）
  icon: string[]     // svg path d 列表（保留既有图标风格）
}

export interface SystemMenuGroup {
  key: string        // business_config | user_access | open_api | ops
  label: string      // 业务配置 | 账号与权限 | 开放接口 | 数据与运维
  icon: string[]
  items: SystemMenuItem[]
}

export const SYSTEM_MENU_GROUPS: SystemMenuGroup[]
```

成员与顺序严格按 PRD R1。常量只描述「菜单域」，不含权限码到卡片的映射（后者属展示层策略，放 `permissionGroups.ts`）。

## 2. 侧边栏：数据驱动 + 折叠浮层

`AppSidebar.vue` 的「系统管理」+「系统工具」两段替换为一段 `v-for="group in SYSTEM_MENU_GROUPS"`：

```
.nav-group（标题「系统管理」）
└─ .nav-item-wrap (v-for group, position: relative)
   ├─ .nav-parent (icon + label + chev)
   ├─ .subnav (v-show 展开且未折叠)
   └─ .flyout (v-if 折叠态且 hoveredSubmenu === group.key)
```

- 展开态复用现有 `.nav-parent` / `.subnav` / `.nav-btn.sub` 类，不改视觉。
- 折叠浮层：包裹层 `mouseenter/mouseleave` 调用已有 `handleSubmenuHover(group.key)`；浮层用 `position:absolute; left:100%; top:0`。
- **CSS 约束**：`.nav` 现有 `overflow-y:auto` 会使 `overflow-x` 计算为 auto 并裁剪浮层，因此折叠态追加 `.side.collapsed .nav { overflow: visible; }`（折叠态图标总量在一屏内，纵向滚动非必需）。
- 父级可见性：`group.items.some(i => can(i.permission))`；子项可见性：`can(item.permission)`，组内可见项 ≤1 时仍渲染父级（不做自动提升，避免运行期结构与常量不一致）。
- 激活判定：`isParentMenuActive(group.key)` + 子项 `route.path === item.to`。

## 3. `useAppLayout.ts`

- `navSections`：`system` 段由 `SYSTEM_MENU_GROUPS` 派生（父项 label=组名，children=子项），删除 `tools` 段；`billing` 段补 `invoice-logs` 之外的纠正仅限名称（`套餐方案` → `包年套餐`）与 `dashboard` 文案保持不动（不在本任务范围内强行统一）。
- `isSubmenuActive(key)`：billing/analytics 保留前缀判断；其余 key 查 `SYSTEM_MENU_GROUPS`，任一子项 `to` 命中（`path === to || path.startsWith(to + '/')`）即激活。
- 路由监听：命中系统菜单子项时 `expandedSubmenu = group.key`。
- `SYSTEM_MENU_GROUPS` 由 `AppSidebar.vue` 直接 import，不经 composable（无响应式需求）。

## 4. 权限弹窗分组（`views/roles/permissionGroups.ts`）

两个阶段：先「归属改写」，再「排序 + 子区」。

### 4.1 归属改写

```
resolveHome(perm):
  1) 系统域 code 规则（精确码，优先）
     industry_types:manage / cooperation_statuses:manage / erp_systems:manage → business_config
     api_keys:manage / balance_whitelist:manage                                → open_api
     system:* 与 sync_tasks:manage                                                → ops
  2) 系统域 module 前缀规则（业务 module 自带的 import/export 码）
     tags → business_config/tags 子区
     industry_types → business_config/industry-types
     cooperation_statuses → business_config/cooperation-statuses
     erp_systems → business_config/erp-systems
     users → user_access/users
     roles → user_access/roles
     api_keys → open_api/api-keys
     balance_whitelist → open_api/balance-whitelist
  3) module 合并：vr_settlement → billing
  4) 兜底：module 为空 → other；module=system 未命中规则 → ops
```

判定顺序固定，保证 `system` module 的 10 个码全部有归宿，且后续数据库新增码不会丢失（落 ops）。

### 4.2 卡片与子区

- 卡片 key/label/顺序取 `SYSTEM_MENU_GROUPS`（4 张）+ 既有 `MODULE_ORDER` 的非系统段。
- 子区标题取 `SystemMenuItem.label`，成员按 4.1 的 (cardKey, subKey) 归桶。
- `ops` 卡片不生成 `subGroups`，权限平铺。
- `billing` 卡片：`buildBillingSubGroups` 增加 `vr` 子区（`vr_settlement:*`）与 `billing:recharge_revoke`（归「余额管理」）；子区顺序沿用现有规则数组。

### 4.3 常量清理

- `MODULE_NAME_MAP` / `MODULE_ORDER` 删除无数据 module 的条目（`webhooks`、独立 `erp_systems`），保留 `files`（有 3 个权限码）与 `other` 兜底。

## 5. 测试

- `views/roles/__tests__/permissionGroups.test.ts`：更新既有断言（MODULE_ORDER 变化、vr 合并），新增：业务配置聚合、开放接口聚合、ops 仅运维码、未知 system 码兜底、`recharge_revoke` 子区归属。
- 新增 `constants/__tests__/systemMenu.test.ts`：4 组非空、key 唯一、`to` 唯一、`permission` 非空、组内项数符合预期（4/2/2/4）。

## 6. 风险与回滚

| 风险 | 影响 | 缓解 |
|---|---|---|
| 折叠态 `.nav` 改 overflow | 小屏折叠时菜单超出视口不可滚动 | 4 组折叠后折叠态图标项约 15 个，1080p 内一屏；记 `shortcut:` 注释 |
| `navSections` 结构变化 | 全局搜索测试依赖 mock，不受实现影响；真实行为需人工验证 | 实测搜索「余额白名单」「标签管理」 |
| 权限码新增后落错卡片 | 新码平铺进 ops | 单测锁定兜底；ops 平铺保证不丢失 |
| 数据库 module 仍不一致 | 其他消费方若按 module 分组会复现问题 | PRD 记录，本次不改数据 |

回滚：单分支单次提交，`git revert` 即可；无数据迁移、无后端改动。
