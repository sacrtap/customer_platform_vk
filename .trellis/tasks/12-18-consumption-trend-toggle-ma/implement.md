# 执行计划

## 1. 新增纯函数与单测

- [x] `frontend/src/utils/trend.ts`
  - `aggregateMonthly(rows)`：过滤 `date` 为空；按 `date.slice(0, 7)` 分组；`cost`/`order_count` 求和；按月份升序。
  - `movingAverage(values, window)`：`values.map((_, i) => avg(values.slice(Math.max(0, i - window + 1), i + 1)))`；空数组返回 `[]`。
- [x] `frontend/src/utils/__tests__/trend.test.ts`
  - 跨月边界（`2026-09-30` / `2026-10-01` 分属不同月）
  - 同月多天求和、输出升序、跳过空日期
  - 空数组、单点（均线 = 该点）、窗口不足（partial window）、窗口 = 1、长序列窗口滚动值

## 2. 组件改动 `Consumption.vue`

- [x] 模板：`消耗趋势` 标题右侧增加「按天 / 按月」切换按钮（`.btn-mini`，active 态）。
- [x] 脚本：
  - 引入 `aggregateMonthly` / `movingAverage`
  - `granularity` 状态 + `trendRows` / `maSpecs` computed
  - `handleGranularityChange()` 设置状态后 `initTrendChart()`
  - `initTrendChart()` 改用 `trendRows`，追加两条 dashed 均线，legend 更新，tooltip 金额判断与 2 位小数
- [x] 样式：`.btn-mini.active`。

## 3. 验证

```bash
cd frontend
npx vitest run src/utils/__tests__/trend.test.ts
npm run type-check
npx eslint src/views/analytics/Consumption.vue src/utils/trend.ts src/utils/__tests__/trend.test.ts
```

- [x] 三条命令全绿。
- [x] 手动/视觉核对（如可用浏览器）：默认按天；切按月 x 轴变月份；tooltip 含 4 条线数值；KPI 不变。

## 4. 回滚点

- 提交前删除 `trend.ts` + 还原组件改动即可，无后端与数据影响。
