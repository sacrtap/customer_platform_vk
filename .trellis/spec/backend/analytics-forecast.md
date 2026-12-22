# Analytics Consumption Forecast Spec

> 预测消费功能的技术契约。记录接口签名、算法口径、数据字段约定。

## Scope / Trigger

- 触发：预测消费（替代旧"预测回款"）
- 关键决策：金额优先——先用真实消费金额（`total_cost`），缺失月份才用「用量 × 单价矩阵」补齐
- 宇宙：仅 `account_type == "正式账号"`（与客户管理/余额页口径一致；内部账号/客户测试账号不参与预测）
- 算法（v4）：
  - 基线 = 最新完整 CST 月；窗口 = 基线月及前 2 个完整月
  - 客户×设备月金额 = `total_cost > 0 ? total_cost : order_count × 单价`
  - 基准金额 = 窗口内月金额 3:2:1 加权平均（金额先算再平均，不是先平均用量再乘单价）
  - 仅 1 个月有金额 → 保持该月（`amount_hold` / `historical_hold`）
  - 窗口无该设备用量 → 回退**自身近 12 月**月金额（补齐口径；单月 hold / 多月均值），仍无才 peers 冷启动
  - 季节因子：近 12 月窗口（anchor-11..anchor）**≥6 个有用量月**（`MIN_SEASONAL_MONTHS`）即生成；
    全窗口统一「用量×单价」口径（单价在比值中约掉 → 纯用量季节性）；
    因子 = 该日历月补齐额 / 可用月均值，clamp 0.5~2；**日历月键**（任意未来月含第 13 个月复用同日历月因子）；
    缺数据日历月因子 1.0；字段 `seasonal_factor`
  - 明细目标月 = 所选 `month`（未选 = 当前 CST 月）；summary 透传 month 自动跟随
  - 客户活跃但该设备窗口与近 12 月均零用量 → 同设备×消费等级真实月均金额冷启动
  - 从无消费记录但有已确认结算单的客户 → 近 3 月结算净额加权平均兜底（`device_type="结算"`，无季节因子）
  - 休眠客户（窗口内无用量）保留 0 元行
  - 截断：**真实锚定行不削顶**（真实历史金额是事实）；纯估算行（含自身历史回退）与冷启动行按
    `3×P95（同设备真实月金额）` 截断，设备无真实月时回退 `3×P95（同设备估算月金额）`
  - 当前月整月预测 ≥ 当月已发生额（summary 与趋势同规则）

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
async def get_forecast_trend(year, apply_to="all", forecast_months=None, forecast_until=None, month=None, customer_id=None, keyword=None, device_type=None) -> List[Dict]
async def _forecast_month_details(months, mine_user_id=None, customer_id=None, keyword=None, device_type=None) -> Dict[tuple, Dict]
# 三筛选透传给 _build_forecast_models，禁止只传 mine_user_id（否则图表忽略设备/客户筛选）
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

- 用户提供的可靠全年均值（元/套），仅用于**金额缺失月**的补齐
- 金额口径：`total_cost > 0` 直接取真实金额；为 0 的月份再用 `order_count × 单价` 补齐
  （开发环境部分历史 `total_cost` 不可靠，故不能无条件信任；但对有金额的月份优先用真实值）
- 正确用量口径 = `order_count`（套数），非 `total_floor_count`（楼层）

### forecast 响应

```json
{
  "forecasts": [{
    "customer_id": 1, "company_id": "C001", "customer_name": "客户A",
    "device_type": "L",
    "estimated_usage": 100, "unit_price": 14.5, "forecast_amount": 1450.0,
    "forecast_method": "amount_average|amount_hold|moving_average|historical_hold|settlement_average|cold_start|trimmed|dormant",
    "is_active": true, "consume_level": "C1", "seasonal_factor": 1.0
  }],
  "summary": {
    "total_forecast": 145000.0, "year_forecast": 1740000.0,
    "actual_this_month": 80043.0,
    "month_over_month_change": 5.2,
    "active_customer_count": 90, "total_customer_count": 2705,
    "confidence": "low|medium|high"
  }
}
```

- `year_forecast` 与 `forecast-trend` **严格同口径**：已结束月取其实盘（无数据 = 0）、当前 CST 月取 `max(模型, 实盘)`、未来月取模型；因此「全年卡片 = 趋势图 12 柱之和」。
  历史年份卡片 = 全年实盘，未来年份卡片 = 12 个月纯预测（回归测试对当前年与未来年都断言）。
- 模型只有日历月季节因子、没有年趋势：两个未来年份的全年合计相同；与本年不同只因已发生月走了实盘。
- 多月实盘汇总必须走 `summary` 内的 `month_actuals()`（一条 SQL 按 CST 月分桶），禁止循环 12 次单月查询。

### trend 响应

```json
[{
  "month": "2026-07", "actual": 80042.5, "forecast": 80042.5,
  "is_actual": true, "month_status": "past|current|future",
  "base_total": null, "season_factor": null, "active_customer_count": null
}]
```

- **已结束的自然月恒为实盘**（`is_actual=true`，无数据时 `actual=null`、`forecast=0`），不把未来预测值画到过去月
- 当月：`is_actual = actual > 0`（整月预测柱 + 累计实盘线）；当月与未来月的 `forecast` 都来自
  `_forecast_month_details(months)` = Σ(活跃客户基准金额 × 该月季节因子)，当月值 = `summary.total_forecast`
- `month_status` 由后端按当前 CST 月判定（`past`/`current`/`future`），前端不自行推断时区
- `base_total` / `season_factor` / `active_customer_count` 与 `forecast` **同源**（同一次 `_build_forecast_models`）：
  - `base_total` = 活跃模型基准金额合计；`active_customer_count` = 活跃模型按 `customer_id` 去重数
  - `season_factor` = 预测合计 ÷ 基准合计（按基准金额加权的平均因子，含结算兜底模型的 1.0）
  - `past` 月三者均为 `null`（实盘月不展示预测参数）
  - 趋势图 tooltip 用这三个字段展示「计算口径 + 该月参数」；基准合计为 0 时前端省略参数行
- `forecast_months` 从**当前 CST 月**起算 N 个月（最多 24，可跨年），趋势起点按 `apply_to` 取 1 月或当前月；该参数**不影响 forecast 明细行数**
- 明细是「未来每月」的估算，`year/month` 只影响实盘与筛选，不做行截断
- ⚠️ 旧 `_estimate_month_consumption`（全部原始 order_count × 单价）与 summary 口径差 15 倍，已被移除——预测值必须口径统一
- cache key 前缀 `fctrend:v4:`：已纳入 `customer_id`/`keyword`/`device_type`（v3→v4 为筛选维度入 key）；响应加字段时继续升版本
- `/consumption/forecast` 的 key 为 `fc:v2:`，`customer_id` 与 `keyword` 分列；禁止再用 `keyword or customer_id` 单槽（两者同时传会串缓存）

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
| 消费表全空（`_get_latest_usage_month` 返回 None） | 锚点回退到上一完整月；仅有结算单的客户可出现 `结算` 行，否则 `[]` |
| 金额缺失月（`total_cost=0` 且有 `order_count>0`） | 该月金额 = `order_count × 单价`，method=`moving_average`/`historical_hold` |
| 近 12 月窗口 ≥6 个有用量月 | 季节因子 = 该日历月用量×单价 / 可用月均值（clamp 0.5~2），日历月键；<6 月或该日历月无数据 → 1.0 |
| 从无消费记录但有已确认结算单 | 近 3 月净额加权平均，`device_type="结算"`、`estimated_usage=0`、`unit_price=0`，method=`settlement_average` |
| 休眠客户（窗口内无用量金额） | is_active=false，forecast_amount=0，method=dormant，保留明细行 |
| 活跃客户该设备窗口零用量、近 12 月有历史 | 回退自身近 12 月补齐额（单月 hold / 多月均值），method=historical_hold/moving_average，受 3×P95 约束 |
| 活跃客户该设备窗口与近 12 月均零用量（有消费等级） | 同 device_type + consume_level 真实月均金额，缺失该组合时退到同 device_type 真实月均（再退估算均值），method=cold_start |
| 纯估算行（该客户×设备窗口内无任何真实金额） | 单价补齐参与加权；基准 > cap 时截断，method=trimmed |
| 离群上限 | `3×P95（同设备真实月金额）`；设备无真实月 → `3×P95（同设备估算月金额）` |
| 真实锚定行（窗口内 ≥1 个月真实金额） | **不截断**，method=amount_average/amount_hold（不降级为 trimmed） |
| 非正式账号（内部账号/客户测试账号） | 不进入预测宇宙（查询 B 与结算兜底均过滤），不计入覆盖客户数 |
| 当前月（CST）整月预测 < 已发生额 | 取已发生额：`max(模型合计, 本月实盘)`，summary 与趋势同规则；选中历史月不地板 |
| 冷启动后又被截断 | method 仍为 cold_start（优先级：cold_start > trimmed > amount_average/amount_hold/moving_average/historical_hold） |
| 最新数据月 = 当前月 | 存在更早数据时基线回退到上一月（避免半月用量当整月基线） |
| 明细/汇总选中月份 | 明细与 summary.total_forecast 取所选月日历因子；趋势逐月取日历因子；选中历史月不做本月地板 |

## Good/Base/Bad Cases

- Good: 活跃客户 3 月金额 1000/2000/3000（越近越大，cost 均为真实值）→ 2333.33 元，method=amount_average
- Base: 冷启动客户窗口内无 L 用量但 consume_level=C2 → 用 (L,C2) 真实月均金额，method=cold_start
- Bad: 先平均用量再乘单价（233 套 × 14.5 = 3378.5）——金额口径应为 1450/2900/4350 加权得 3383.33
- Bad: 用中位数截断（3×median）——L 设备中位数 1,305 时 cap=3,915，会把乐有家等真实大客户砍到 3,915，总额腰斩
- Good: 客户 8 个用量月（去年同月翻倍）→ 当前月因子 1.85，base 3383.33 → 6246.15；选低用量月 → 2082.05
- Bad: 季节 profile 用 real 优先口径——真实账单单价低于矩阵时，补齐月被系统性高估，把价格口径差误读成季节性
- Bad: 活跃客户一年前只用过 6 单的设备给 peers 月均（19,861）——应回退自身历史 180 元

## Tests Required

- `tests/test_analytics_service.py`:
  - TestForecastConsumption: 金额加权 / 单价补齐 / 单月保持 / 休眠 0 元 / 冷启动 / 自身历史回退先于冷启动 / 估算行 3×P95 截断 / 真实大客户不截断 / 结算兜底 / 12 月用量季节因子 / 门槛 6 与缺月 1.0 / 明细随所选月 / 口径不变性（真实金额乘 k 因子不变） / forecast_months 不截断明细 / no_data（6 次 mock 序列）
  - TestGetForecastSummary: active 与 total 分离、本月地板（模型合计 < 实盘取实盘）、选中历史月不地板
  - TestGetForecastTrend: mixed（patch `_forecast_month_details`，未来月逐月取值 + 月份状态/参数断言）/ 24 月跨年 / forecast_until / future_only / 当月地板 / 日历月键（2027-12 复用 12 月因子） / no_data
  - TestGetDataReadiness: no_data / one_month
- `tests/integration/test_forecast_api.py`（真实 PG）：金额优先加权 3383.33 × 当前月因子 1.85 = 6246.15、选低用量月 2082.05、当月不完整数据排除、active 3/total 4、休眠行、内部账号排除、stale 设备自身历史 180、forecast_months 不截断、24 月跨年序列 + 日历月因子三值对照
- 结算兜底目前仅单测覆盖（集成夹具需造 Invoice 数据，未加）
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
export interface ConsumptionForecast { ... forecast_method: 'amount_average'|'amount_hold'|'moving_average'|'historical_hold'|'settlement_average'|'cold_start'|'trimmed'|'dormant', is_active, estimated_usage, unit_price, forecast_amount, seasonal_factor?, row_id? ... }
// row_id = `${customer_id}-${device_type}`，同客户多设备行的表格 row-key
export interface ForecastSummary { total_forecast, year_forecast, actual_this_month, month_over_month_change, active_customer_count, total_customer_count, confidence }
export interface ForecastTrendItem { month, actual: number|null, forecast, is_actual, month_status: 'past'|'current'|'future', base_total: number|null, season_factor: number|null, active_customer_count: number|null }
// 趋势图 tooltip：金额行下方按 month_status 展示计算口径；past 只显示实盘说明，
// current/future 显示公式 + 基准合计/平均因子/活跃客户数（current 追加当月地板说明）
export interface DataReadiness { months_with_data, total_months_target, customer_coverage_pct, confidence, ... }
```

- 页面 `frontend/src/views/analytics/Forecast.vue`：标题"预测消费"，含数据就绪度横幅、5 张统计卡片（首位「预测消费总额（全年）」、次位「预测消费总额（本月/所选月）」、然后「本月实盘」「覆盖客户」「数据就绪度」）、趋势图（实盘/预测区分）、设备拆解图、明细表（方法+活跃标注）；栅格 5 列，`<1200px` 2 列、`<768px` 1 列
- `ForecastSummary` 新增字段必须在 `loadForecastData` 的逐字段赋值块中显式赋值（该处不用 `Object.assign`，漏写会静默显示默认 0）
- 侧边栏/布局：`AppSidebar.vue`、`useAppLayout.ts` 中"预测回款"→"预测消费"
- 旧接口 `/analytics/prediction/*` 保留兼容（旧函数 getMonthlyPrediction/getPredictionTrend 仍在）

## 查询参数契约（year / month）

- `month` 不传 = 全年汇总；`1..12` = 指定月。前端「全年」选项必须以「不传」表达，
  不能把 label 当值（Arco Select 陷阱详见 `guides` → `frontend/component-guidelines.md`）。
- 路由层不得裸 `int(request.args.get(...))`：非法/越界值回退默认（month→None，year→当前年），
  否则手改 URL 或旧前端缓存会直接 500 全局错误页（Sanic 的英文 Internal Server Error 页）。
- 回归测试：`test_forecast_invalid_month_and_year_params`（`month=全年/13/abc`、`year=abc` → 200）。
- `forecast-trend` 也接受 `month`（1–12）：提供时只返回该月，忽略 `apply_to`/`forecast_months`/`forecast_until`。
- **趋势图范围由筛选决定**：年份 + 月份决定范围，前端 `loadTrendData` 传 `year`/`month` + `keyword`/`device_type`（后两者不传会让图表与卡片口径分裂）；
  若再传 `forecast_months=12`，会把「2027 全年」截成 1–11 月（`end = 当前月 + 11`）。
- 回归测试：`test_forecast_trend_follows_filters`（全年 12 条 1–12 月；`month=3` 仅 1 条）。

## 设备/客户筛选一致性

- 前端 `loadForecastData` 与 `loadTrendData` 都必须传 `keyword`/`device_type`；少传任一，图表与卡片就会口径分裂。
- 后端三处必须同步追加筛选条件，缺一处就是「某个数字不随筛选变化」：
  - `get_forecast_summary.month_actual` — 本月实盘、环比
  - `get_forecast_trend` 的 `actual_stmt` — 趋势实盘线
  - `_forecast_month_details` → `_build_forecast_models` — 预测明细、`total_forecast`、`year_forecast`
- 匹配口径：`keyword` → `Customer.name ILIKE`；`device_type` → `DailyConsumption.device_type ==`；`customer_id` → `DailyConsumption.customer_id ==`。
- 「数据就绪度」保持全局口径，不加筛选。
- 回归测试：`test_forecast_filters_apply_to_summary`、`test_forecast_year_total_matches_trend_and_filters`（含 cache key 隔离断言，`patch("app.routes.analytics.cache_service")` 才能截到路由层真实调用）。

## 重新预测的触发方式

预测不落库：`_build_forecast_models` 每次请求实时计算，无持久化快照、无后台批量任务。
因此「重新预测」就是一次带 `force_refresh=true` 的查询，触发点：

- 「预测参数」弹窗（现只剩单价配置）→「保存并重新预测」：`PUT /consumption/price-config` 成功后
  立即 `loadData()`，按新单价重算并刷新明细/汇总/图表（主要触发点）。
- 页面「查询」「刷新」按钮：按当前筛选重算。
- 年份/月份/设备/客户筛选变更：随查询即时重算。

换单价后不需要额外任务，也不需要清缓存：前端所有预测请求带 `force_refresh=true`。
