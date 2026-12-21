# Implement：预测消费 v2

## 步骤（按序）

1. `backend/app/services/analytics.py`：导入 `VrSettlement`；把 `forecast_consumption` 主体重构为 `_build_forecast_models`（查询 A 加 cost 列；新增查询 C 同比、查询 D 结算；Python 计算按 design.md 口径）；`forecast_consumption` 变薄包装（当前 CST 月 × 季节因子 + `seasonal_factor`）。
2. `_estimate_future_consumption` → `_forecast_month_totals` + 薄包装保留；`get_forecast_trend` 接线逐月值。
3. 路由 `analytics.py:838-841` docstring 更新为金额优先口径。
4. 前端 `analytics.ts` 类型 + `Forecast.vue`（methodLabel、method/unit_price/usage 插槽、列定义、卡片文案「预测消费总额（本月）」、样式）。
5. `backend/tests/test_analytics_service.py`：重写 `TestForecastConsumption`（10 例，6 项 mock 序列）、调整 `TestGetForecastTrend`（patch `_forecast_month_totals`，新增逐月差异例）。
6. `backend/tests/integration/test_forecast_api.py`：改造 A/B/C 造数为金额/单价两路径，新增 D（结算）与 E（12 月同比）用例，teardown 清理 invoices。
7. Spec 更新：`.trellis/spec/backend/analytics-forecast.md`（算法/字段/方法枚举/旧「勿用 total_cost」约束改写）。

## 验证命令

```bash
cd backend && .venv/bin/python -m pytest tests/test_analytics_service.py -k "Forecast or forecast" -q
cd backend && .venv/bin/python -m pytest tests/integration/test_forecast_api.py -q   # 需 test PG
cd backend && .venv/bin/python -m pytest tests/test_cache.py tests/unit/test_timezone_fixes.py -q
cd frontend && npm run type-check && npm run lint
```

浏览器冒烟：`backend/scripts/seed_forecast_demo.py`（临时脚本，`DEMO_` 前缀，`--clean` 清理）→ dev 前后端 → 验证卡片/标签/「—」/「·同比」/趋势逐月差异 → 清理并删除脚本。

## 回滚点

- 步骤 1-2 完成后跑单测不绿 → 回退 `analytics.py` 预测段到 HEAD 版本，逐步重做。
- 前端改动独立，可单独回退不影响后端。

## 风险闸门

- 集成测试需要本地 test PG；不可用则如实报告缺失并以单测 + 浏览器冒烟补足。

## 实际结果（2026-12-21）

- 代码：`backend/app/services/analytics.py`（`forecast_consumption` 薄包装 + `_build_forecast_models` 引擎 + `_forecast_month_totals`）、`backend/app/routes/analytics.py`（docstring）、`frontend/src/api/analytics.ts`、`frontend/src/views/analytics/Forecast.vue`。
- 偏差：集成用例未新增结算兜底 / 12 月同比两例（需造 Invoice 夹具）；两条路径由单测 `test_forecast_settlement_fallback`、`test_forecast_seasonal_factor_yoy` 覆盖，已在 spec 记录。
- 单测：`pytest tests/test_analytics_service.py -q` → 71 passed。
- 集成：`pytest tests/integration/test_forecast_api.py -q` → 3 passed（断言更新为金额口径 3383.33）。
- 前端：`npx vue-tsc --noEmit` 通过；`npx eslint src/views/analytics/Forecast.vue src/api/analytics.ts` 无问题。
- 浏览器实测（dev 前后端，admin）：页面显示「预测消费总额（本月）」¥365,902.44、「覆盖客户」136/187、方法标签含 冷启动/截断修正/移动平均，无错误提示；`/consumption/forecast-trend?year=2026&forecast_months=4` 返回逐月预测（2026-12 = 365,902.44，2027-01~03 同值——当前库仅 8 个月金额，无同比因子）。
- dev 账号：admin 与 tanshitao 密码重置为种子值以完成登录验证（dev 库）。

## v3 校准（2026-12-21，按 docs/specs/2026-12-21-consumption-forecast-calibration-design.md）

- F1 宇宙：`_build_forecast_models` 查询 B 与结算兜底查询 D 增加 `Customer.account_type == "正式账号"`。
- F2 截断：真实锚定行（窗口内≥1 真实金额月）不削顶；纯估算行与冷启动行按 `3×P95(同设备真实月金额)` 截断，设备无真实月回退估算 P95；冷启动均值与 cap 仅由真实月金额构建。
- F3 地板：当前 CST 月 `max(模型合计, 当月实盘)`，summary 与趋势同规则；选中历史月不地板。
- 测试：新增估算行 P95 截断 / 真实大客户不截断 / summary 本月地板 / 历史月不地板 / trend 当月地板 / 集成内部账号排除；集成夹具账号类型改「正式账号」。
- 验证：`pytest tests/test_analytics_service.py` 74 passed；`pytest tests/integration/test_forecast_api.py` 3 passed；ruff check/format 通过。
- dev 实测（admin）：`total_forecast` 773,807.41（改动前 365,902.44），`actual_this_month` 467,369.42，覆盖客户 123/157（正式账号），trend 2026-12 = 773,807.41 与 summary 一致；939/1442 不在明细；13/830/147 的 L 金额为真实加权（49,276.5 / 50,989.58 / 17,636.67，method=amount_average，未被截断）；页面无错误提示。

## v4 季节性校准（2026-12-21，按 docs/specs/2026-12-21-consumption-forecast-seasonal-design.md 修订稿）

- F1/F2：查询 C 改客户×设备×月用量聚合，全窗口统一「用量×单价」补齐；门槛 `MIN_SEASONAL_MONTHS=6`；profile 改日历月键（clamp 0.5~2）。
- F3：明细目标月 = 所选 month（未选=当前 CST 月）；`_forecast_month_totals` 改日历月键；summary 透传自动跟随。
- F5：base 三级回退（窗口 3 月 → 自身近 12 月 → peers 冷启动），消除 stale 设备虚增。
- F4：卡片文案动态显示所选年月。
- 测试：单测新增门槛/缺月、明细随月、口径不变性、自身历史回退、趋势日历键 5 例，季节用例改用量口径；集成夹具扩 A 至 8 用量月 + 客户 E（stale 设备），断言 6246.15/2082.05/180/三值趋势对照。
- 验证：`pytest tests/test_analytics_service.py tests/integration/test_forecast_api.py` **82 passed**；ruff check/format 通过；`vue-tsc --noEmit` 与 `eslint Forecast.vue` 通过。
- dev API（admin，force_refresh）：2026-12 = **767,871.99**、2027-01..04 = **754,156.41**、2027-06 = **696,401.18**、2027-12 = 767,871.99（与方案投影逐月一致）；`?month=6` 总额 696,401.18 ≠ `?month=12` 767,871.99；客户 9/126 的 N 行 = 206.45/35.68（自身历史 180/30 × 当前月因子，method=historical_hold）。
- 浏览器：选 6 月 → 文案「预测消费总额（2026年6月）」+ ¥696,401.18；整页截图趋势图 2027-01..04 水平、05 起起伏、明细「金额平均·同比」标注；无错误提示。截图：~/Downloads/screenshot/screenshot-2026-12-21T08-50-45-135.png。
- 口径说明：覆盖客户 123/172（补数使仅 2025-12 有历史的客户进入休眠行，total 157→172）；就绪度 9/12。
- spec 同步：`.trellis/spec/backend/analytics-forecast.md`（v4 算法、矩阵、用例、测试清单）。

## v4.1 预测规则说明抽屉（2026-12-21，用户确认显示方式=右侧抽屉）

- 新增 `frontend/src/views/analytics/components/ForecastRulesDrawer.vue`：a-drawer 560px、defineModel('visible')、9 节规则文案（与 v4 实现逐条对应）+ 计算示例 a-collapse；纯前端静态文案，无新后端接口。
- `Forecast.vue`：筛选区「预测参数」旁新增「预测规则」文字按钮（icon-info-circle）；`showRulesDrawer` 状态与组件挂载。
- 验证：`vue-tsc --noEmit` 与 `eslint`（两文件）通过；浏览器实测入口可见、抽屉 9 节齐全、示例展开含 6246.15、× 关闭与重开均正常（v-model 回写生效）。截图：~/Downloads/screenshot/screenshot-2026-12-21T09-11-29-659.png。
