# 全局搜索：技术设计

## 边界

| 层 | 改动 |
|---|---|
| 后端 | `backend/app/routes/customers.py` 新增 `GET /api/v1/customers/search`；`backend/app/services/customers.py` 新增轻量查询方法 |
| 前端 API | `frontend/src/api/customers.ts` 新增 `searchCustomers()` 与 `CustomerSearchItem` 类型 |
| 前端组件 | 新增 `frontend/src/components/layout/GlobalSearch.vue`；`AppHeader.vue` 移除占位搜索逻辑并挂载组件 |
| 测试 | 后端集成测试追加到 `backend/tests/integration/test_customers_api.py`；前端新增 `frontend/src/components/layout/__tests__/GlobalSearch.test.ts` |

不改数据模型、不改迁移、不改客户列表接口。

## 后端契约

### `GET /api/v1/customers/search`

Query：

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `keyword` | string | 是 | 去除首尾空白；空串直接返回空列表，不查库 |
| `limit` | int | 否 | 默认 8，clamp 到 1–20；非法值回落 8 |

响应：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "list": [{ "id": 1, "name": "示例公司", "company_id": 1001 }]
  }
}
```

规则：

- 装饰器：`@auth_required` + `@require_permission("customers:view")`。
- 数据范围：`scope_user_id = await customer_scope_user_id(request)`；非 None 时追加
  `Customer.manager_id == uid OR Customer.sales_manager_id == uid`。
- 软删：`Customer.deleted_at.is_(None)`。
- 匹配：`name ILIKE %kw%` OR `CAST(company_id AS text) ILIKE %kw%`。
- LIKE 转义：`\`、`%`、`_` 前置反斜杠，查询使用 `escape="\\"`，防止 `%` 命中全表。
- 排序：名称完全匹配（忽略大小写）→ 名称前缀匹配 → 其余；同级按名称、id 升序。
- 仅选择三列，不加载 ORM 关系、不做聚合、不写缓存。

实现位置：`CustomerRepository.search_light(keyword, limit, scope_user_id)` 返回
`list[tuple[int, str, int]]`；route 负责参数清洗、权限与序列化。

## 前端设计

### 数据源

- 模块：组件内调用 `useAppLayout()` 取 `navSections`（已按 `hasPermission` 过滤）与 `can()`。
  展平为可跳转叶子项：

  ```ts
  interface ModuleEntry {
    key: string
    label: string       // 叶子名称
    parentLabel?: string // 二级菜单父级名称
    to: string
  }
  ```

  一级菜单 `to` 非空直接进入；二级菜单取 children 中 `to` 非空的项。
- 客户：`searchCustomers(keyword, 8)`，仅当 `can('customers:view')`。无权限时渲染占位文案，
  不调用接口。

### 交互状态机

- `open`：聚焦或有输入时展开；Esc/点击外部/选中后关闭。
- `query` 为空：仅展示模块前 8 项；不请求客户。
- `query` 非空：
  1. 本地同步过滤模块（含父级路径匹配），最多 5 条，前缀匹配优先。
  2. 300ms 防抖后请求客户；请求序号递增，响应回来时序号不匹配则丢弃。
- 高亮索引：模块 + 客户拍平为一个数组；分组标题不参与。
- Enter：有高亮项执行高亮项；否则执行第一项；无任何结果不动作。
- 点击结果使用 `mousedown.prevent`，避免 blur 先关闭浮层。
- 选中后 `router.push(to)`，清空 query 并关闭。

### 高亮文本

`highlightParts(text, query)` 返回 `{ text, match }[]`，按首个不区分大小写匹配切分；
模板用 `v-for` 渲染 `<mark>`，不使用 `v-html`（避免 XSS）。

### 组件与样式

- `GlobalSearch.vue` 根元素 `.global-search`，内部包含图标、input、下拉面板。
- 搜索框视觉（白底、14px 圆角、阴影、聚焦边框）从 `AppHeader.vue` 迁入组件。
- `AppHeader.vue` 仅保留布局容器样式：`.header-search { flex: 1; max-width: 480px }`；
  640px 以下 `order: 3; flex-basis: 100%; max-width: none`。
- 下拉 `position: absolute; top: calc(100% + 6px); z-index: 30; max-height: 420px; overflow-y: auto`。
- 颜色沿用现有变量：`--line`、`--bg`、`--muted`、`--ink`、`--primary`。
- `/` 快捷键从 `AppHeader` 迁入组件；当焦点在 input/textarea 内时不拦截。

## 风险与处理

| 风险 | 处理 |
|---|---|
| `/search` 与 `/<int:customer_id>` 路由冲突 | Sanic 动态段限制为 int，非数字不会匹配；仍将新路由定义在详情路由之前以消除歧义 |
| `%`/`_` 导致模糊查询命中全表 | 统一 LIKE 转义 + `escape` |
| 旧请求覆盖新结果 | 请求序号守卫 |
| `useAppLayout` 重复初始化副作用 | 模块级 `initialized` 已保证监听只注册一次；组件内调用安全 |
| 无权限用户通过接口直查 | 后端 `require_permission` 与 scope 强制，前端仅决定是否展示分组 |
| 640px 样式丢失 | 布局属性保留在 `AppHeader` 的 scoped 样式中，组件根元素继承 class |

## 回滚

纯增量：删除新路由、`search_light`、`searchCustomers`、`GlobalSearch.vue` 即可恢复；
`AppHeader.vue` 恢复占位 input 与 `handleSearch`。
