# 全局搜索：实施计划

## 前置

- 确认 `GET /customers` 的权限与数据范围口径（已核实：`customer_scope_user_id`）。
- 确认 `navSections` 为权限过滤后的唯一菜单来源（已核实）。

## 步骤

1. **后端仓储**
   - `backend/app/repository/customer_repo.py` 新增 `search_light(keyword, limit, scope_user_id)`。
   - 使用三列 select、`deleted_at IS NULL`、scope 条件、LIKE 转义、排序、limit。
2. **后端路由**
   - `backend/app/routes/customers.py` 新增 `GET /search`（置于 `/<int:customer_id>` 之前）。
   - 参数清洗（空串短路、limit clamp）、`@auth_required`、`@require_permission("customers:view")`。
3. **后端测试**
   - `backend/tests/integration/test_customers_api.py` 追加：名称命中、公司ID命中、limit、空关键词、
     通配符转义、scope 过滤、无权限 403。
4. **前端 API**
   - `frontend/src/api/customers.ts` 增加 `CustomerSearchItem` 与 `searchCustomers()`，
     返回类型使用 `ApiResponse<{ list: CustomerSearchItem[] }>`（沿用 `as unknown as` 惯例）。
5. **前端组件**
   - 新建 `frontend/src/components/layout/GlobalSearch.vue`：
     模块过滤与排序、客户防抖搜索与请求序号、键盘导航、高亮、点击外部关闭、`/` 聚焦。
6. **挂载与清理**
   - `AppHeader.vue` 移除 `searchQuery`/`handleSearch`/`handleKeydown` 及搜索视觉样式，
     挂载 `<GlobalSearch class="header-search" />`，保留布局与 640px 媒体查询。
7. **前端测试**
   - 新建 `GlobalSearch.test.ts`：模块匹配跳转、客户搜索跳详情、无权限不请求、竞态丢弃、键盘 Enter。
8. **验证**
   - `cd backend && .venv/bin/ruff check app/ tests/`
   - `cd backend && .venv/bin/python -m pytest tests/integration/test_customers_api.py -k search -q`
   - `cd frontend && pnpm type-check`
   - `cd frontend && pnpm vitest run src/components/layout/__tests__/GlobalSearch.test.ts`
   - `cd frontend && pnpm lint`
9. **收尾**
   - 更新 `.trellis/spec/frontend/component-guidelines.md` 或新增搜索契约说明（如产生可复用约定）。
   - 提交并归档任务。

## 验证门槛

- 后端测试需实际执行；若本机无 PostgreSQL 测试库，记录为环境阻塞并至少完成静态检查与单测。
- 前端测试必须通过；type-check 0 error。
- `%` 通配符用例必须断言只返回字面包含 `%` 的客户（通常为 0 条），而非全表。

## 回滚点

- 步骤 3 完成后可独立回滚后端而不影响前端。
- 步骤 6 为前端切换点；回滚即恢复 `AppHeader` 原占位实现。

## 实施记录

- 客户搜索方法落在 `CustomerService.search_customers_light`（而非 Repository）：
  与 `get_all_customers` 的直查模式一致，避免为支持同步 Session 额外改 Protocol。
- 修复 `useAppLayout` 菜单路径 `余额管理` → `/billing/balances`：原 `/billing/balance`
  与路由不匹配，点击会落入 404 空白页；该路径被搜索直接消费，属于本功能阻塞项。
- 修复选中结果后 `watch(query)` 重新打开面板：新增 `suppressNextOpen` 抑制一次重开。
- 验证结果：后端 7 个接口测试通过；前端 6 个组件测试通过；`pyright` 0 error；
  `ruff check/format` 通过；`vue-tsc` 通过；ESLint 通过；浏览器实测模块跳转
  `/billing/balances`、`/billing/pricing-rules` 与客户跳转 `/customers/27626` 正常。
