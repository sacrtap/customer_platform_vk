# 预测消费逻辑优化 — Design

## 边界与契约

- 改动面：`backend/app/services/analytics.py`（预测段）、`frontend/src/views/analytics/Forecast.vue`、`frontend/src/api/analytics.ts`、测试。
- 接口路径/参数不变；响应字段不变，仅 `forecast_method` 枚举扩展 `moving_average` / `dormant`。
- 口径优先级（沿用 spec，`cold_start` 最高）：`cold_start > trimmed > moving_average > historical_hold`。计划文档中「截断覆盖标签」的写法按 spec 修正为冷启动不被截断覆盖。

## 数据流（后端，3 条 SQL）

1. `get_unit_prices()` — 单价矩阵（表 → config 回退）。
2. `_get_latest_usage_month()` — 最新**完整** CST 月 `anchor`：
   - `max(consumption_date)` → CST 月首；
   - 若等于当前 CST 月且存在更早数据 → `anchor -= 1 月`；只有当月数据（新部署）保留当月。
3. 查询 A（月聚合）：窗口 = anchor 及前 2 月，CST 边界（`dt(...,tzinfo=CST).astimezone(UTC)`）；月桶 `date_trunc('month', consumption_date AT TIME ZONE 'Asia/Shanghai')`；`sum(order_count)` group by 客户×设备×月。
4. 查询 B（全集）：驱动表 `select distinct customer_id, device_type from daily_consumptions`（全时），join 客户（软删过滤 + 四类筛选项 + `mine_user_id`），outerjoin 画像、outerjoin 活跃子查询（窗口内 `sum(order_count) > 0` 的客户）。

Python 内计算：
- `cap_by_device = 3 × median(月总量列表)`（`statistics.median`；均值会被离群值自身抬高导致截断失效）。
- 冷启动均值：`(device, level)` 月总量均值 → device 兜底。
- 逐行：休眠 → 0 / `dormant`；窗口有用量 → 权重按月降序 `[3,2,1]` 加权均值，1 月 → `historical_hold`，≥2 月 → `moving_average`；活跃但该设备零用量 → 冷启动；截断仅作用于非 cold_start 行；`amount = round(est × price, 2)`。

汇总：
- `total_forecast` = 活跃行之和；`active_customer_count` = 活跃客户去重；`total_customer_count` = 明细客户去重（含休眠）。
- 实盘月 = `month` 或当前 CST 月；环比 = 该月 vs 上一自然月（CST 边界，双>0 才计算）。

趋势：
- 起止月为 `(y,m)` 元组；`future_only` 且当年 → 起于当前 CST 月；`forecast_until` 解析 → 终点（可跨年）；`forecast_months` → 终点 = 当前 CST 月 + N - 1（N 上限 24）；否则 12 月。
- 过去月 `is_actual=True, forecast=actual`；当月 `is_actual=actual>0, forecast=future_forecast`；未来月 `forecast=future_forecast, actual=None`。
- `_estimate_future_consumption` 与 summary 同口径（无截断后自动一致）。

## 兼容性与回滚

- 响应向后兼容：仅枚举扩展，旧消费方（表格、图表）继续工作。
- 回滚：单文件服务段回滚即可；无 DB 迁移、无缓存键变更（`fc:` / `fctrend:` 前缀不变）；缓存 TTL 30 分钟，前端查询带 `force_refresh=true`，回滚即时生效。

## 权衡

- 加权移动平均而非回归/季节模型：数据仅数月，复杂模型不可信；缺失月不计 0，避免新客户被过度衰减。
- 分母取「有历史客户」而非全量客户：与筛选一致、单查询来源；全量覆盖率由 data-readiness 表达。
- 休眠客户保留 0 元行：让状态列与分母成立；如需隐藏可后续加筛选，不影响口径。

## 风险

- `AT TIME ZONE` 为 PG 方言，测试库/生产均为 PG，可接受。
- 集成测试依赖本地 test PG；不可用则如实报告缺失（单测 + type-check + 冒烟兜底）。