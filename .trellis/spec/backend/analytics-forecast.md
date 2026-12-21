# Analytics Consumption Forecast Spec

> 预测消费功能的技术契约。记录接口签名、算法口径、数据字段约定。

## Scope / Trigger

- 触发：预测消费页面 MVP 实现（替代旧"预测回款"）
- 关键决策：预测回款 → 预测消费；基于用量（order_count）× 单价矩阵估算
- 算法：基线 = 最新完整 CST 月；取基线月及前 2 月的客户×设备月用量做 3:2:1 加权移动平均；
  仅 1 月数据 → 保持；窗口内无记录但历史欠活跃 → 冷启动；休眠客户保留 0 元行

## Signatures

### 后端 API（`backend/app/routes/analytics.py`）

```
GET /api/v1/analytics/consumption/forecast
  params: year, month?, keyword?, device_type?, force_refresh?, apply_to?, forecast_months?, forecast_until?

GET /api/v1/analytics/consumption/forecast-trend
  params: year, force_refresh?, apply_to?, forecast_months?, forecast_until?

GET /api/v1/analytics/consumption/price-config
  params: (none)

PUT /api/v1/analytics/consumption/price-config  (@require_permission("analytics:forecast"))
  body: {"prices": {"L": 14.5, "N": 30.0, "X": 30.0}}

GET /api/v1/analytics/consumption/data-readiness
  params: (none)

POST /api/v1/analytics/consumption/accuracy  (@require_permission("analytics:forecast"))
  params: (none) — 记录最新数据月预测准确度
```

### 服务方法（`backend/app/services/analytics.py`）

```python
async def forecast_consumption(year, month=None, customer_id=None, keyword=None, device_type=None, apply_to="all", forecast_months=None, forecast_until=None) -> List[Dict]
async def get_forecast_summary(year, month=None, customer_id=None, keyword=None, device_type=None, apply_to="all", forecast_months=None, forecast_until=None) -> Dict
async def get_forecast_trend(year, apply_to="all", forecast_months=None, forecast_until=None) -> List[Dict]
async def get_unit_prices() -> Dict[str, float]
async def update_unit_prices(prices: Dict[str, float]) -> None
async def get_data_readiness() -> Dict
async def record_prediction_accuracy() -> Dict
```

### 单价配置模型（`backend/app/models/forecast_config.py`）

```python
class ForecastUnitPrice(Base):  # 直接继承 Base，非 BaseModel
    __tablename__ = "forecast_unit_prices"
    device_type = Column(String(10), primary_key=True)  # L/N/X
    unit_price = Column(Numeric(10, 2))
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
```

- **表结构约定**：`device_type` 为自然主键，不继承 `BaseModel`（避免引入 `id`、`created_at`、`deleted_at` 三列）
- **何时用 BaseModel**：需要自增 id 主键 + 软删除的表才继承 `BaseModel`；以业务字段为 PK 的表应直接继承 `Base`
- **回退策略**：表为空时回退到 `config.py` 的 `consumption_forecast_unit_prices` 默认值

## Contracts

### 单价矩阵（`backend/app/config.py`）

```python
consumption_forecast_unit_prices: dict = {"L": 14.5, "N": 30.0, "X": 30.0}
```

- 用户提供的可靠全年均值（元/套）
- **勿用 `DailyConsumption.total_cost`** 校准单价——开发环境计费规则不可靠，该字段不可信
- 正确用量口径 = `order_count`（套数），非 `total_floor_count`（楼层）

### forecast 响应

```json
{
  "forecasts": [{
    "customer_id": 1, "company_id": "C001", "customer_name": "客户A",
    "device_type": "L",
    "estimated_usage": 100, "unit_price": 14.5, "forecast_amount": 1450.0,
    "forecast_method": "moving_average|historical_hold|cold_start|trimmed|dormant",
    "is_active": true, "consume_level": "C1"
  }],
  "summary": {
    "total_forecast": 145000.0, "actual_this_month": 80043.0,
    "month_over_month_change": 5.2,
    "active_customer_count": 90, "total_customer_count": 2705,
    "confidence": "low|medium|high"
  }
}
```

### trend 响应

```json
[{
  "month": "2026-07", "actual": 80042.5, "forecast": 80042.5,
  "is_actual": true
}]
```

- **已结束的自然月恒为实盘**（`is_actual=true`，无数据时 `actual=null`、`forecast=0`），不把未来预测值画到过去月
- 当月：`is_actual = actual > 0`（整月预测柱 + 累计实盘线）；未来月 `forecast` 统一用 `_estimate_future_consumption()`（与 summary.total_forecast 一致）
- `forecast_months` 从**当前 CST 月**起算 N 个月（最多 24，可跨年），趋势起点按 `apply_to` 取 1 月或当前月；该参数**不影响 forecast 明细行数**
- 明细是「未来每月」的估算，`year/month` 只影响实盘与筛选，不做行截断
- ⚠️ 旧 `_estimate_month_consumption`（全部原始 order_count × 单价）与 summary 口径差 15 倍，已被移除——预测值必须口径统一

### data-readiness 响应

```json
{
  "months_with_data": 1, "total_months_target": 12,
  "customer_coverage_pct": 6.6, "confidence": "low",
  "earliest_data_month": "2026-07-01", "latest_data_month": "2026-07-31"
}
```

### accuracy 响应（POST /consumption/accuracy）

```json
{"recorded": true, "year": 2026, "month": 7,
 "forecast_total": 85874.0, "actual_total": 80042.5,
 "mape": 7.29, "deviation_pct": 7.29, "alert": false}
```

- 写入 `audit_logs`（action=`forecast_accuracy`, extra_metadata=JSON）
- `alert = deviation_pct > 30`

## Validation & Error Matrix

| Condition | Behavior |
|-----------|----------|
| 无消费数据（`_get_latest_usage_month` 返回 None） | forecast 返回 `[]`，readiness 返回 months=0/low |
| 冷启动客户（窗口内无用量但历史有记录，且恰有消费等级数据） | 同 device_type + consume_level 月均，缺失该组合时退到同 device_type 月均，method=cold_start |
| 离群（估算 > 3×同设备月总量中位数） | 截断到 3×中位数，method=trimmed |
| 休眠客户（窗口内用量为 0） | is_active=false，forecast_amount=0，method=dormant，保留明细行 |
| 冷启动后又被截断 | method 仍为 cold_start（优先级：cold_start > trimmed > moving_average/historical_hold） |
| 最新数据月 = 当前月 | 存在更早数据时基线回退到上一月（避免半月用量当整月基线） |

## Good/Base/Bad Cases

- Good: 活跃客户 3 月用量 100/200/300（越近越大）→ 233 套，method=moving_average, is_active=true
- Base: 冷启动客户 0 套 + consume_level=C2 → 用 L/C2 均值, method=cold_start
- Bad: 冷启动客户被误标为 trimmed（修复前 bug：用替换后的 orders 判断导致冷启动优先于截断丢失）

## Tests Required

- `tests/test_analytics_service.py`:
  - TestForecastConsumption: 加权移动平均 / 单月保持 / 休眠 0 元 / 冷启动 / 截断 / forecast_months 不截断明细 / no_data
  - TestGetForecastSummary: active 与 total 分离、实盘月与环比按自然月
  - TestGetForecastTrend: mixed（当月实盘+未来预测）/ 24 月跨年 / forecast_until / future_only / no_data
  - TestGetDataReadiness: no_data / one_month
- `tests/integration/test_forecast_api.py`（真实 PG）：算法口径 233、当月不完整数据排除、active 2/total 3、休眠行、forecast_months 不截断、24 月跨年序列
- 断言点：forecast_method 优先级、estimated_usage、is_active、口径一致性（trend 未来月 = summary.total_forecast）

## Wrong vs Correct

### Wrong

```python
# 用替换后的 orders 判断 → 冷启动客户被标为 trimmed
if orders <= 0:
    method = "cold_start"
elif int(row.total_orders or 0) != orders:
    method = "trimmed"
```

### Correct

```python
# 用原始用量判断方法，cold_start 优先级最高
if used_cold_start:
    method = "cold_start"
elif original_orders > 0 and capped_orders != orders:
    method = "trimmed"
```

## 前端契约（`frontend/src/api/analytics.ts`）

```typescript
export interface ConsumptionForecast { ... forecast_method: 'moving_average'|'historical_hold'|'cold_start'|'trimmed'|'dormant', is_active, estimated_usage, unit_price, forecast_amount, row_id? ... }
// row_id = `${customer_id}-${device_type}`，同客户多设备行的表格 row-key
export interface ForecastSummary { total_forecast, actual_this_month, month_over_month_change, active_customer_count, total_customer_count, confidence }
export interface ForecastTrendItem { month, actual: number|null, forecast, is_actual }
export interface DataReadiness { months_with_data, total_months_target, customer_coverage_pct, confidence, ... }
```

- 页面 `frontend/src/views/analytics/Forecast.vue`：标题"预测消费"，含数据就绪度横幅、置信度标签、趋势图（实盘/预测区分）、设备拆解图、明细表（方法+活跃标注）
- 侧边栏/布局：`AppSidebar.vue`、`useAppLayout.ts` 中"预测回款"→"预测消费"
- 旧接口 `/analytics/prediction/*` 保留兼容（旧函数 getMonthlyPrediction/getPredictionTrend 仍在）
