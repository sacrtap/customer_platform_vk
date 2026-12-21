# 消耗分析页「活跃客户数」占比口径修复

## Goal

修复消耗分析页 KPI「活跃客户数」的占比值计算逻辑，使其显示为 `活跃客户数 / 正式账号总数`。

## Requirements

- 占比 = 当前周期内有消耗的活跃客户数 ÷ 当前筛选条件下的客户总数（默认账号类型为「正式账号」，即活跃客户数/正式账号总数）。
- 分子分母必须同源、受同一筛选条件（keyword、账号类型、行业、规模等级、消费等级、ERP、运营/销售经理、数据可见性 scope）约束；总客户数不受时间范围限制。
- 分母为 0 时占比显示 `0%`，不出现 `NaN`/`Infinity`、不残留上一次筛选旧值。
- 不改变 `/consumption/top` 的 `data` 排行结构（追加顶层 `active_customers` / `total_customers`）。
- 旧实现 `Math.round(activeCustomers / 100 * 100)` 恒等于活跃客户数，且活跃数来自 `limit=500` 排行去重（>500 会截断），一并修正。

## Acceptance Criteria

- [x] 「活跃客户数」KPI 辅助文案显示正确占比（活跃/总数，整数百分比 ≤100%）。
- [x] 后端按同筛选条件统计 `active_customers` 与 `total_customers`，不依赖前端排行截断数据。
- [x] 新增后端单测、集成测试与前端 e2e 占比断言。
- [x] 更新消耗分析筛选契约与前端占比规范。

## 验收记录

- 改动文件：
  - `backend/app/services/analytics.py`：新增 `_apply_consumption_customer_filters`（top 与 counts 共用）与 `get_consumption_customer_counts`。
  - `backend/app/routes/analytics.py`：`/consumption/top` 返回顶层 `active_customers`/`total_customers`；cache_key 升 `v2:`。
  - `frontend/src/api/analytics.ts`：`TopCustomerResponse` 类型 + `getTopCustomers` 返回类型断言。
  - `frontend/src/views/analytics/Consumption.vue`：占比改用接口返回的活跃数/总数；卡片补口径 hint。
  - `backend/tests/test_analytics_service.py`、`backend/tests/integration/test_analytics_api.py`、`frontend/tests/e2e/test_analytics.spec.ts`。
  - `.trellis/spec/backend/analytics-consumption-filters.md`、`.trellis/spec/frontend/quality-guidelines.md`。
- 验证结果（最后一次编辑后执行）：
  - `pytest tests/test_analytics_service.py -k "ConsumptionCustomerCounts or TopCustomers"`：5 passed。
  - `pytest tests/integration/test_analytics_api.py -k "top_customers"`：3 passed。
  - `pnpm type-check`、`eslint`（3 个前端文件）：通过。
  - `scripts/run-e2e-tests.sh tests/e2e/test_analytics.spec.ts -g "统计卡片显示"`：1 passed。
  - 临时页面/接口对账（真实库）：API `active_customers=126, total_customers=1299` → 页面显示 `活跃客户数 126 / 占比 10%`，一致（旧实现会显示 `126%`）。
- 模板同步：仓库无 `src/templates/markdown/spec/` 目录，跳过（同既有记录）。

## Notes

- 分母口径：分母随全部筛选（含账号类型）变化；默认账号类型筛选为「正式账号」，即活跃客户数/正式账号总数。
- 活跃客户数不再从 `limit=500` 排行去重得到，避免客户数超过 500 时被截断。
