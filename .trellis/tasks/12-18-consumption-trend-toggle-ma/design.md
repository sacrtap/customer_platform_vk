# 设计

## 边界与决策

| 决策 | 选择 | 理由 |
|---|---|---|
| 按月聚合位置 | 前端 | 后端 `consumption_date` 是「本地日期的 UTC 起点」，SQL 层 `date_trunc('month')` 会把每月 1 日归到上月；前端拿到的已是 CST 日期串（`utc_to_cst_date_str`），按 `YYYY-MM` 聚合天然正确。数据量 ≤ 约 180 行 |
| 接口改动 | 无 | 现有 `/analytics/consumption/trend` 返回按天 `date/cost/order_count`，满足全部需求 |
| 均线窗口 | 天：7/30；月：3/6 | 用户确认 |
| 窗口不足 | partial window（对已有前缀求均值） | 曲线连续，单点范围也能显示 |
| KPI | 仍用按天原始数据 | 切换粒度不应改变 KPI 口径 |

## 新增契约

`frontend/src/utils/trend.ts`：

```ts
export interface TrendRow {
  date: string | null   // YYYY-MM-DD（CST）
  cost: number
  order_count: number
}

/** 按自然月聚合：跳过 date 为空的行，结果为 YYYY-MM，升序；同月求和 */
export function aggregateMonthly(rows: TrendRow[]): TrendRow[]

/** 移动平均：partial window，返回与输入等长数组；空数组返回空数组 */
export function movingAverage(values: number[], window: number): number[]
```

`aggregateMonthly` 输出行的 `cost` / `order_count` 分别为该月求和，`date` 为 `YYYY-MM`。

## 组件改动（`frontend/src/views/analytics/Consumption.vue`）

- 新增 `granularity = ref<'day' | 'month'>('day')`。
- `trendRows = computed(...)`：day → `consumptionTrend`；month → `aggregateMonthly(consumptionTrend)`。
- `maSpecs = computed(...)`：`[{ window, label }]`，day 为 `7/30 日`，month 为 `3/6 月`。
- `initTrendChart()`：
  - x 轴 / 主系列数据改读 `trendRows.value`；
  - series 追加两条 `line`：`smooth`、`lineStyle: { type: 'dashed', width: 1.5 }`、无 `areaStyle`、`yAxisIndex: 0`；
  - legend data 追加均线名；
  - tooltip formatter 的金额判断改为「`结算费用` 或名称含 `均线`」，金额统一 `¥` + 最多 2 位小数。
- 标题右侧两个 `.btn-mini`，active 态加 `.active` 样式；点击后 `initTrendChart()` 重绘（不重新拉数据）。
- KPI `calculateStats()`、客户排行、设备分布不动。

## 兼容与回滚

- 纯前端新增，不改接口字段，无数据迁移。
- 回滚：删除 `trend.ts` 与组件内的粒度状态/均线 series 即恢复原状。

## 风险

- 时间范围很短（如自定义 1 天）时，均线与原线重叠，属预期。
- 月视图下前端无补齐缺失月份：某月完全无数据则不出现在 x 轴（与按天视图一致，后端也只返回有数据的日期）。
