# Design：预测消费 v2

## 边界

- 后端唯一改动文件：`backend/app/services/analytics.py`（预测段 1654-1854、`_estimate_future_consumption` 2174-2183、趋势接线 2002/2036）+ 路由 docstring。
- 前端：`frontend/src/api/analytics.ts`（类型）、`frontend/src/views/analytics/Forecast.vue`（标签/插槽/卡片文案/样式）。
- 不改 API 签名；响应新增可选字段 `seasonal_factor`。

## 数据流

```
daily_consumptions ──查询A（3月窗口：orders+cost）──┐
daily_consumptions ──查询C（12月窗口：月cost）─────┤
invoices/vr_settlements ──查询D（窗口内净额，仅无消费客户）─┤→ _build_forecast_models
customers/customer_profiles ──查询B（客户×设备全集+活跃）──┘
                                                        │
                     ┌──────────────────────────────────┴───────────────────┐
          forecast_consumption（薄包装，取当前CST月）          _forecast_month_totals（逐月）
          → 明细行 + seasonal_factor                          → get_forecast_trend 未来月
```

## 关键契约

### `_build_forecast_models(customer_id, keyword, device_type, mine_user_id)`

返回 model dict：`customer_id, company_id, customer_name, device_type, consume_level, is_active, base_amount, estimated_usage, unit_price, forecast_method, seasonal(dict[int,float])`。`seasonal` 键 = 月索引 `y*12+m-1`。

SQL 顺序（单测 mock 依此）：① `get_unit_prices()` ② 查询 A ③ 查询 C ④ D-Invoice ⑤ D-Vr ⑥ 查询 B。

- 锚点 `anchor = _get_latest_usage_month()`；`None` 时回退 `cst_today().replace(day=1) - 1 month`（结算兜底仍可产出）。
- 月金额：`amt = cost if cost > 0 else orders * unit_price`；`real = cost > 0`。
- 加权：月份降序 3:2:1；method = 1 月时 `amount_hold`(real)/`historical_hold`，≥2 月时 `amount_average`(任一 real)/`moving_average`。
- 冷启动桶：同 `(dev, level)` → 同 `dev`，取月金额均值；无桶跳过行。
- 截断：`cap = 3 * median(同设备全部客户月金额)`；`base > cap` → 截断 + `trimmed`（cold_start 优先）。
- 展示用量：`estimated_usage = round(base/unit_price) if unit_price>0 else 0`。
- 季节 profile：近 12 月（anchor-11..anchor）每月 cost>0 才生成；`factor = clamp(去年同月/月均, 0.5, 2.0)`，键为 anchor+1..anchor+12。
- 结算兜底：`device_type="结算"`、`settlement_average`、`estimated_usage=0`、`unit_price=0.0`、`seasonal={}`、`is_active=True`；仅窗口内有结算的客户入行。

### `forecast_consumption`

签名不变；对 models 取 `target = 当前 CST 月` 索引，`forecast_amount = round(base * seasonal.get(idx, 1.0), 2)`，附 `seasonal_factor`（round 2）。按金额降序返回。`get_forecast_summary` 不改。

### `_forecast_month_totals(months, mine_user_id)`

一次构建 models，对活跃行逐月求和。`_estimate_future_consumption(mine_user_id)` 保留为「当前 CST 月」的薄包装（`record_prediction_accuracy` 依赖）。

### 方法标签

`amount_average|amount_hold|moving_average|historical_hold|settlement_average|cold_start|trimmed|dormant`

## 迁移与回滚

- 纯服务层算法替换，无表结构变更；回滚 = 还原 `analytics.py` 预测段与前端四处改动。
- 缓存：预测缓存 TTL 30 分钟，`force_refresh=true` 可绕过；无需清缓存。

## 风险

- 开发环境计费规则不可靠（spec 旧约束）——真实金额非零但错误时无法自动识别；以「cost>0 优先、=0 用单价」契约与页面方法标签让口径透明；spec 同步更新该旧约束。
- 同比依赖整 12 个月数据；短期数据自然退化为因子 1。
