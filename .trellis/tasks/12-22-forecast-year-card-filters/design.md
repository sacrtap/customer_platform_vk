# 技术设计：预测消费页全年卡片 + 设备/客户筛选口径

## 边界

| 层 | 文件 | 改动 |
|----|------|------|
| Service | `backend/app/services/analytics.py` | `_forecast_month_details`/`_forecast_month_totals` 透传筛选；summary 新增 `year_forecast`；`month_actual` 与 trend 实盘查询加筛选 |
| Route | `backend/app/routes/analytics.py` | trend 端点解析三参数 + cache_key；forecast 端点 cache_key 拆分 customer_id/keyword |
| API 类型 | `frontend/src/api/analytics.ts` | `ForecastSummary.year_forecast`；trend 参数 |
| 页面 | `frontend/src/views/analytics/Forecast.vue` | 新增全年卡片；trend 请求带筛选；stats-grid 5 列 |
| 测试 | `backend/tests/integration/test_forecast_api.py`、`frontend/tests/e2e/test_analytics_forecast.spec.ts` | 筛选生效 + 缓存隔离 + 5 卡断言 |

无模型/Alembic 变更。

## 数据流

```mermaid
flowchart LR
  F[筛选 device_type / keyword] --> A[/consumption/forecast/]
  F --> B[/consumption/forecast-trend/]
  A --> M[_build_forecast_models filters]
  M --> D1[forecasts]
  M --> S1[summary.total_forecast]
  A --> S2[month_actual filters] --> S3[actual_this_month + mom]
  A --> D2[_forecast_month_details 1..12 filters] --> S4[summary.year_forecast]
  B --> D3[_forecast_month_details filters]
  B --> S5[actual_stmt filters]
```

## 后端

1. `_forecast_month_details(months, mine_user_id=None, customer_id=None, keyword=None, device_type=None)`：四个筛选参数透传给 `_build_forecast_models`（后者已支持）。
2. `_forecast_month_totals` 同签名透传，保持两个入口一致。
3. `get_forecast_summary`：
   - `month_actual` 查询追加 `DailyConsumption.customer_id ==` / `Customer.name.ilike` / `DailyConsumption.device_type ==`（空值不筛）。
   - 全年：`[(year, m) for m in 1..12]` 走 `_forecast_month_details`（带筛选），`year_forecast = round(Σ forecast, 2)`；若 `(year, m)` 为当前 CST 月，该月取 `max(预测, actual_this_month)`，与 `total_forecast` 地板规则同源。
   - 返回新增 `year_forecast`。
4. `get_forecast_trend` 增参 `customer_id/keyword/device_type`：`month_details` 带筛选；`actual_stmt` 追加同样三条件（`Customer` 已 join）。
5. trend 路由：解析 `customer_id`/`keyword`/`device_type`；cache_key 升 `fctrend:v4`，纳入 `keyword|customer_id` 与 `device_type`；透传 service。
6. forecast 路由：cache_key 升 `fc:v2`，把 `{cid}` 拆为 `{customer_id or ''}:{keyword or ''}`，消除两参数互相覆盖导致的缓存串用。

## 前端

1. `ForecastSummary` 增加 `year_forecast: number`。
2. `getConsumptionForecastTrend` 参数增加 `customer_id?`/`keyword?`/`device_type?`。
3. `Forecast.vue`
   - 卡片区第一张：label「预测消费总额（全年）」，值 `formatCurrency(summary.year_forecast)`，副行「{{ filters.year }}年 12 个月预测合计」；原「预测消费总额（本月/所选月）」后移一位。
   - `loadTrendData` 传 `keyword: filters.keyword || undefined`、`device_type: filters.deviceType || undefined`。
   - `.stats-grid` 改 `repeat(5, 1fr)`；既有 `<1200px → 2 列`、`<768px → 1 列` 媒体查询沿用。
4. e2e：`toHaveCount(4)`→`5`；label 索引依次为 全年/本月预测/本月实盘/覆盖客户/就绪度；环比断言 `nth(1)`→`nth(2)`。

## 口径与权衡

- 全年值 = 12 个月**模型预测**合计（用户选定方案 A）。历史月也取模型预测值，与趋势图历史柱（展示实盘）定义不同；卡片副行写明「12 个月预测合计」以明示口径。
- 「本月实盘 / 环比」在补筛选后，与 predictions 明细的客户/设备口径一致。
- 「覆盖客户」沿用 forecasts 的客户集合（已受筛选），不改语义。
- 「数据就绪度」维持全局口径。

## 兼容与回滚

- 新字段/新参数均可选，旧前端与旧调用不受影响。
- cache_key 结构变更即时失效旧缓存，无需迁移。
- 回滚 = revert 提交；无 DB 变更、无数据修复。

## 风险

- summary 多一次模型构建（与 trend 同模式），单请求 DB 开销增加约一次；现有缓存覆盖大部分重复请求。
- 1440px 下 5 列每列约 240px，数值 `¥1,234,567.89` 可能接近换行；实现后用浏览器实测，必要时缩小字号而不改列数。
