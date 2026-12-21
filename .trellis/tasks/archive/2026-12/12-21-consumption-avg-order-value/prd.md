# 消耗分析页 KPI 卡片改为周期内平均客单价

## Goal

将消耗分析页第 5 张 KPI 卡片「消耗最高客户」替换为「周期内平均客单价」（总消耗金额 / 订单总量），并同步 e2e 断言与清理不再使用的 topCustomer 状态。

## Requirements

- 卡片位置不变（5 张 KPI 卡片的第 5 张），label 改为「周期内平均客单价」。
- 取值 = 同一周期内的总消耗金额 / 订单总量，与页面前两张卡片（总消耗金额、订单总量）同口径、同数据源（`/consumption/trend` 按天聚合），因此同样受页面筛选条件影响。
- 分母为 0（无订单）时显示 `-`，不显示 `NaN`/`Infinity`。
- 卡片辅助文案改为订单总量（解释分母），并用 `hint` 注明口径公式。
- 不新增后端接口或字段：两个量前端已有。
- 客户排行表格「客单价」列口径保持 `cost / order_count`，与新卡片一致。

## Acceptance Criteria

- [x] 消耗分析页第 5 张 KPI 卡片显示「周期内平均客单价」，值为 总消耗金额 ÷ 订单总量。
- [x] 无订单时显示 `-`。
- [x] 页面不再显示「消耗最高客户」卡片，且 `topCustomer` 死状态被移除。
- [x] `frontend/tests/e2e/test_analytics.spec.ts` 的 KPI 卡片断言更新为新 label。
- [x] `pnpm type-check`、`pnpm lint` 通过；相关单测/e2e 断言一致。

## 验收记录

- 改动文件：
  - `frontend/src/views/analytics/Consumption.vue`：第 5 张卡片改为「周期内平均客单价」；新增 `avgOrderValue` computed；移除 `topCustomer` 状态与赋值；`calculateStats()` 开头归零总量/环比，修复空筛选结果残留旧值。
  - `frontend/tests/e2e/test_analytics.spec.ts`：第 5 张卡片 label 断言改为「周期内平均客单价」，并新增值格式断言 `/^(¥[\d,]+\.\d{2}|-)$/`。
  - `.trellis/spec/frontend/quality-guidelines.md`：新增「聚合统计的空数据归零」规范。
- 验证结果（均在最后一次编辑后执行）：
  - `pnpm type-check` 通过；`eslint` 对改动文件无问题。
  - `npx playwright test tests/e2e/test_analytics.spec.ts -g "统计卡片显示"`：2 passed（chromium + Mobile Chrome）。
  - 浏览器实测 `http://localhost:5173/analytics/consumption`：总消耗 ¥2,173,732.28 ÷ 订单 172,622 = ¥12.59，卡片显示一致；hint 悬停显示口径公式；自定义无数据区间（2030-01）显示 `-` 且其余卡片归零；点击重置恢复默认数据。

## Notes

- 轻量任务，PRD-only；改动集中在 `frontend/src/views/analytics/Consumption.vue` 与 e2e 断言。
