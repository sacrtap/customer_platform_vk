# 预测消费逻辑优化 — Implement

## 执行清单

- [x] 1. `_get_latest_usage_month` → 最新完整 CST 月；最新数据月为当前月且有更早数据时回退上一月（analytics.py）。
- [x] 2. 重写 `forecast_consumption`：3 条 SQL + Python 计算；删除行截断；方法优先级 `cold_start > trimmed > moving_average/historical_hold`；休眠行保留（0 元）。
- [x] 3. 删除 `_cap_outlier` / `_get_median_usage_by_type_and_level` / 死代码 `_month_key`；`rg` 复核 0 处调用。
- [x] 4. `get_forecast_summary`：active/total 计数分离、实盘月、环比改自然月（`month_actual` 闭包两次查询）。
- [x] 5. `get_forecast_trend`：元组月份序列（跨年/24 月）、过去/当月/未来判定（过去月恒实盘）。
- [x] 6. 前端：`api/analytics.ts` 枚举 + `row_id`；`Forecast.vue` row-key、methodLabel（移动平均/休眠）、卡片文案、列标题、跨年轴标签、方法 tag 样式。
- [x] 7. 测试：重写 `TestForecastConsumption`、`TestGetForecastTrend`；新增 `TestGetForecastSummary`；新增 `tests/integration/test_forecast_api.py`。
- [x] 8. 更新 spec `.trellis/spec/backend/analytics-forecast.md`（算法口径、休眠、is_actual 语义、forecast_months 语义）。
- [x] 9. 冒烟发现并修复：`a-progress` 的 percent 按 0-1 渲染（Arco 2.57 line progress 内部 ×100），本页传 0-100 导致显示 8550%；改为 `progressPercent / 100`，`status` 由非法的 `active` 改 `normal`。

## 验证命令

```bash
cd backend && .venv/bin/python -m pytest tests/test_analytics_service.py -k "Forecast or forecast" -x -q
cd backend && .venv/bin/python -m pytest tests/integration/test_forecast_api.py -x -q   # 需 test PG
cd backend && .venv/bin/python -m pytest tests/unit/services/test_analytics_service.py tests/unit/test_timezone_fixes.py -q
cd frontend && npm run type-check && npm run lint
```

## 审查门

- 冻结后：`rg "_cap_outlier|_get_median_usage_by_type_and_level|forecasts\[:forecast_months\]" backend/app` 为 0。
- `_estimate_future_consumption` 与 summary 口径一致性由测试断言（trend 未来月 == summary.total_forecast）。
- 数据可见性：查询 A/B/实盘/环比/趋势全部保留 `mine_user_id` 过滤。

## 回滚点

- 后端单文件回滚（无迁移）；前端两文件回滚；测试文件可独立回滚。

## 验收记录（2026-12-21）

**验收边界**

- 目标：把「固定保持最新月用量」改为基于近 3 月加权的未来消费估算；修正覆盖客户 `11/11` 与活跃数恒等问题；休眠/冷启动/离群分层降级。
- 改动文件：`backend/app/services/analytics.py`、`backend/tests/test_analytics_service.py`、`backend/tests/integration/test_forecast_api.py`（新增）、`frontend/src/api/analytics.ts`、`frontend/src/views/analytics/Forecast.vue`、`.trellis/spec/backend/analytics-forecast.md`。
- 未改动：路由层、DB schema/迁移、其他 analytics 页面。

**最终验证结果**

- 后端单测 + 集成测试：`71 passed`（`tests/test_analytics_service.py` + `tests/integration/test_forecast_api.py`）。
- 回归：`tests/unit/services/test_analytics_service.py` + `tests/unit/test_timezone_fixes.py` 全过（78 passed 中唯一失败为既有 `tests/test_cache.py::test_init_default_ttl_config`——`crm_token` TTL 由 22e76de 引入而测试未同步，与本次无关，未修改）。
- `ruff check` / `ruff format --check`：通过。
- 前端 `npm run type-check` 通过；`eslint` 改动文件 0 issue。
- 浏览器冒烟（真实 dev 库 179 客户 + 临时 DEMO 数据）：覆盖客户卡片 `2/3`；DEMO 活跃 A `233 移动平均`、活跃 B `18 截断修正`、休眠 C `休眠/已休眠`；24 月范围趋势出现 2027/2028 跨年标签；进度条 0→100% 正常。
- 冒烟后已清理 DEMO 客户与临时用户（审计日志保留，用户改为禁用 `forecast_smoke_retired` 并收回角色），临时脚本已删除。
## 遗留项修复（2026-12-21，同一分支）

**1. `test_cache.py::test_init_default_ttl_config` 红**

- 根因：`crm_token: 1800` 由 22e76de（CRM 充值）引入 `CacheService._ttl_config`，全量快照式测试未同步。
- 修复：`backend/tests/test_cache.py` 期望字典补 `crm_token: 1800`。
- 验证：`pytest tests/test_cache.py` → 46 passed。

**2. `a-progress` 值域（0-1 vs 0-100）**

- 根因：后端 `sync_task_service.py` 已将 `percentage` 归一化为 0-1（注释写明 Arco 期望），但 `ProgressView.vue`、`SyncLogs.vue` 再乘 100；`BatchDownloadDetailModal.vue` 的 computed 恰为 0-1（无需改）。
- 修复：`ProgressView` 传 `Math.round(percentage*100)/100`；`SyncLogs` 传 `total_days > 0 ? Math.min(1, completed/total) : 0`（补除零守卫）。
- 验证：真实 Arco 组件挂载断言 `percentage=0.3` → 文本 `30%`、`1` → `100%`（临时冒烟测试跑通后已删除）；`vue-tsc --noEmit` 通过；`eslint` 0 issue。

**落盘**：`.trellis/spec/guides/cross-layer-thinking-guide.md`（0-1 vs 0-100 契约）、`.trellis/spec/frontend/component-guidelines.md`（a-progress 陷阱行更新）、`.trellis/spec/backend/quality-guidelines.md`（TTL 快照同步 checklist）。
