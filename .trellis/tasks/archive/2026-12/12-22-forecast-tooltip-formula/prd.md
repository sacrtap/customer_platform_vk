# 预测消费趋势图 tooltip 增加计算口径与参数

## Goal

「预测消费」页「月度消费预测」图表 hover 某月时，tooltip 在金额之外展示该月预测的关键计算公式简要说明与具体参数，让用户无需打开「预测规则说明」抽屉即可判断预测可信度。

## Requirements

- tooltip 金额行下方增加「计算口径」块，按月份类型切换文案：
  - 未来月：`预测 = Σ(活跃客户基准月金额 × 该月季节因子)`，并展示该月具体参数：基准合计、平均季节因子、参与预测的活跃客户数。
  - 当前月：同上，另注明「当月整月预测不低于已发生额」（地板规则）。
  - 已结束月：`已结束月份按实盘消费计，不做预测`，不展示参数。
- 参数来源必须与预测金额同源：一次 `_build_forecast_models` 计算得出，不允许为 tooltip 重复构建模型。
- 平均季节因子 = 该月预测合计 ÷ 基准合计（按基准金额加权的平均因子），保留 2 位小数；基准合计为 0 时不展示参数行。
- `/consumption/forecast-trend` 响应追加 `month_status`、`base_total`、`season_factor`、`active_customer_count` 字段（已结束月三者均为 `null`），不改变既有字段语义。
- 缓存 key 升版本，避免读到缺字段的旧缓存。

## Acceptance Criteria

- [x] 前端 `ForecastTrendItem` 类型与后端响应一致，`vue-tsc` / `eslint` 通过。
- [x] 后端单测覆盖：过去月参数为 `null`、当月/未来月参数与 `base_total × season_factor` 一致。
- [x] 集成测试断言 `base_total` 与基准合计一致，`season_factor` 与预测/基准比值一致。
- [x] 现有 trend 单测（12 月混合、24 月跨年、forecast_until、future_only、当月地板）全部通过。
- [x] 浏览器实测：hover 未来月/当前月/已结束月，tooltip 分别显示对应文案与参数。

## 验收记录

- 改动文件：
  - `backend/app/services/analytics.py`：新增 `_forecast_month_details`（预测合计 + 基准合计 + 加权平均因子 + 活跃客户数，同一次 `_build_forecast_models` 产出）；`_forecast_month_totals` 改为委托；`get_forecast_trend` 追加 `month_status` / `base_total` / `season_factor` / `active_customer_count`（past 月为 `null`）。
  - `backend/app/routes/analytics.py`：trend 缓存 key 升 `fctrend:v2:`。
  - `frontend/src/api/analytics.ts`：`ForecastTrendItem` 扩展字段。
  - `frontend/src/views/analytics/Forecast.vue`：tooltip 增加计算口径块（`confine` + 340px 自动换行），按月份状态切换文案。
  - 测试：`backend/tests/test_analytics_service.py`（mock 目标改为 `_forecast_month_details`，新增月份状态/参数断言）、`backend/tests/integration/test_forecast_api.py`（base_total、season_factor、活跃客户数、过去月 `null`）。
  - 规范：`.trellis/spec/backend/analytics-forecast.md`。
- 验证结果（最后一次编辑后执行）：
  - `pytest tests/test_analytics_service.py -k forecast`：24 passed。
  - `pytest tests/integration/test_forecast_api.py -k forecast_trend`：1 passed。
  - `ruff check`（4 个后端文件）：通过。
  - `pnpm type-check`、`eslint`、`prettier --check`（2 个前端文件）：通过。
  - 浏览器实测（admin 登录，本地 dev 前后端）：
    - 已结束月 2026-04：「已结束月份按实盘消费计，不做预测」。
    - 未来月 2027-11：「计算口径：预测 = Σ(活跃客户基准月金额 × 该月季节因子)」+「基准合计 ¥754,146.25 · 平均因子 1.02 · 活跃客户 123」。
    - 当前月 2026-12：同上 +「当月整月预测不低于已发生额」；活跃客户数与汇总卡片「覆盖客户 123」一致。

## Notes

- 平均季节因子包含结算兜底模型（因子 1.0），属真实加权口径，不单独剔除。
- 方案由用户在样例确认环节选定为「公式 + 该月实际参数」。
