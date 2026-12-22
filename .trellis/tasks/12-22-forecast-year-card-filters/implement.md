# 实施计划

## 顺序清单

1. **后端 service：透传筛选**
   - `_forecast_month_details` / `_forecast_month_totals` 增加 `customer_id`/`keyword`/`device_type` 并传给 `_build_forecast_models`。
2. **后端 service：summary**
   - `month_actual` 追加三筛选条件。
   - 计算 12 个月 `year_forecast`（当前月地板同上），加入返回体。
3. **后端 service：trend**
   - 增参三筛选；`month_details` 与 `actual_stmt` 均带筛选。
4. **后端 route**
   - trend：解析参数、透传、cache_key `fctrend:v4`。
   - forecast：cache_key `fc:v2` 拆分 `customer_id`/`keyword`。
5. **后端测试**（`backend/tests/integration/test_forecast_api.py`）
   - summary/trend 在不同 `device_type`、`keyword` 下数值收窄。
   - `year_forecast` 存在且等于 12 个月明细预测之和（含当前月地板）。
   - 相同路径不同筛选不串缓存。
6. **前端 api 类型**
   - `ForecastSummary.year_forecast`；trend 参数补三字段。
7. **前端页面**
   - 新增全年卡片（首位）、trend 请求带筛选、stats-grid 5 列。
8. **e2e**
   - 卡片数量与索引断言更新；新增全年卡片存在性 + 数值非空。
9. **文档**
   - `.trellis/spec/backend/analytics-forecast.md` 补 `year_forecast` 字段与 trend 筛选契约。

## 验证命令

```bash
# 后端
cd backend && .venv/bin/python -m pytest tests/integration/test_forecast_api.py -q
cd backend && .venv/bin/python -m pytest tests/unit -k "forecast or prediction" -q
cd backend && .venv/bin/ruff check app/services/analytics.py app/routes/analytics.py
cd backend && .venv/bin/python -m pyright app/services/analytics.py app/routes/analytics.py

# 前端
cd frontend && npx vue-tsc --noEmit
cd frontend && npx eslint src/views/analytics/Forecast.vue src/api/analytics.ts
cd frontend && npx vitest run src/views/analytics

# e2e（需 dev server + 数据库）
cd frontend && npx playwright test tests/e2e/test_analytics_forecast.spec.ts
```

浏览器实测组合：2027 + 全年、2026 + 单月、设备 `L`、客户关键词，逐一确认卡片与图表同步收窄。

## 风险文件与回滚点

| 文件 | 风险 | 回滚点 |
|------|------|--------|
| `backend/app/services/analytics.py`（近 4000 行） | 改错过滤会波及明细/汇总/趋势三处 | 每步类型检查通过后再进入下一步；提交粒度按 service/route/前端拆分 |
| `frontend/src/views/analytics/Forecast.vue`（1280 行） | 卡片索引变化导致 e2e 断言漂移 | 改动后立即跑 e2e G03 |
| cache_key 结构变更 | 上线瞬间缓存全失效 | 一次性，无需处理；如需回滚直接 revert |

## 开工前检查

- [ ] 已读 `analytics-forecast.md` 与前端 `component-guidelines.md`
- [ ] 确认 `DailyConsumption.device_type` 与 `Customer.name` 过滤与明细接口同源
- [ ] 确认前端无其他页面依赖 `stats-grid` 的列数
