# 预测消费页新增「全年总额」卡片并修正设备/客户筛选口径

## Goal

预测消费页（`/analytics/forecast`）在「预测消费总额（本月）」卡片**之前**新增「预测消费总额（全年）」卡片，按所选年份汇总**12 个月的模型预测合计**；同时修正「设备类型」「客户」筛选在选择指定值后对卡片与「月度消费预测」图表不生效的问题。

## 背景与已确认事实

| 事实 | 证据 |
|------|------|
| 筛选区：年份、月份、设备类型（`filters.deviceType`）、客户（`filters.keyword`，KeywordAutoComplete） | `frontend/src/views/analytics/Forecast.vue:30-74` |
| 明细接口 `/consumption/forecast` 已接收并透传 `customer_id`/`keyword`/`device_type`；预测明细、`total_forecast`、覆盖客户数受筛选影响 | `backend/app/routes/analytics.py:881-953`；`backend/app/services/analytics.py:2182-2210` |
| 「本月实盘」「环比」的 `month_actual` 仅按 `mine_user_id` 过滤，**忽略**设备/客户筛选 | `backend/app/services/analytics.py:2226-2252` |
| 趋势接口 `/consumption/forecast-trend` 与 `get_forecast_trend` **完全不接收** `customer_id`/`keyword`/`device_type`，cache_key 也不含 | `backend/app/routes/analytics.py:955-1000`；`backend/app/services/analytics.py:2273-2290` |
| `_forecast_month_details` 只接受 `mine_user_id`，下游 `_build_forecast_models` 已支持三筛选，透传即可 | `backend/app/services/analytics.py:1811-1817, 2521-2523` |
| 现有 4 张统计卡片，栅格 `repeat(4, 1fr)`；`<1200px` 2 列、`<768px` 1 列 | `frontend/src/views/analytics/Forecast.vue:162-203, 941-945, 1167-1178` |
| 前端趋势请求只传 `year`/`month`/`force_refresh` | `frontend/src/views/analytics/Forecast.vue:641-647` |
| e2e 断言 4 张卡片、索引 0–3，环比在第 2 张 | `frontend/tests/e2e/test_analytics_forecast.spec.ts:49-68` |

## 需求

- **R1 全年卡片**：在现「预测消费总额（本月）」卡片之前插入「预测消费总额（全年）」卡片。
  - 口径：**所选年份 12 个月的模型预测金额合计**（方案 A，已由用户确认）；当前 CST 月沿用「整月预测不低于已发生额」地板规则。
  - 随「年份」切换刷新，**不随「月份」切换变化**；卡片副行显示「{年份}年 12 个月预测合计」。
- **R2 筛选口径一致性**：设备类型 / 客户筛选必须一致作用于
  (a) 全年卡片与本月预测卡片；(b)「本月实盘」与「环比」；(c)「覆盖客户」；(d)「月度消费预测」图表的预测柱与实盘线。
  「数据就绪度」保持全局口径，不随筛选变化。
- **R3 接口契约**：`/consumption/forecast-trend` 新增 `customer_id`/`keyword`/`device_type` 并纳入 cache_key；`/consumption/forecast` 的 summary 新增 `year_forecast` 字段，cache_key 拆分 `customer_id` 与 `keyword`。
- **R4 测试**：后端集成测试覆盖筛选在 summary 与 trend 的生效及缓存隔离；前端 e2e 更新卡片数量/索引断言并校验新卡片存在。

## 验收标准

- [ ] 年份 2027 + 月份「全年」查询不报错；「预测消费总额（全年）」显示 2027 年 12 个月预测合计（>0），切换月份时该值不变。
- [ ] 选设备类型 `L` 查询：全年卡片、本月预测、本月实盘、环比、覆盖客户、趋势图预测与实盘均按 `L` 收窄；选「全部」恢复原值。
- [ ] 输入客户关键词查询：同一组数值与图表按该客户收窄。
- [ ] `year_forecast` 等于后端 12 个月预测明细之和（当前月按地板规则）；不同筛选下两次请求结果不串缓存。
- [ ] 5 张卡片在 1440px 下同一行显示，数值不换行。
- [ ] `test_forecast_api.py`、`tests/unit -k forecast`、`vue-tsc`、ESLint、e2e G03 全部通过。

## 范围外

- 不改预测算法（基准加权、季节因子、结算兜底、截断规则）。
- 不改「数据就绪度」接口与口径。
- 不新增图表维度、导出能力或卡片下钻。
