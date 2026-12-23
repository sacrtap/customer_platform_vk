# Analytics 消耗分析筛选契约

> 消耗分析页（`/analytics/consumption`）多维度筛选的跨层契约。新增筛选项时必须同步
> 四个位置，否则出现「筛选似生效但数据不变」。

## Scope / Trigger

- 触发：消耗分析页新增/修改筛选项
- 涉及端点：`/consumption/trend`、`/consumption/top`、`/consumption/device-distribution`
  （该页筛选器为**三者共用**，见 `Consumption.vue` 注释「统一筛选（趋势图 + 设备分布 + 客户排行共用）」）
- 既有筛选项：时间范围、关键词、账号类型、是否房产客户（默认“是”）、行业、规模等级、消费等级、运营经理、销售经理、ERP系统

## 四处必须同步（漏一处即缺陷）

| 层 | 文件 | 内容 |
|---|---|---|
| 1 前端筛选态 | `frontend/src/views/analytics/Consumption.vue` | `createDefaultFilters()` 加字段 + `handleReset()` 重置 + 模板 `FilterDropdown` + 字典 ref/加载函数/`onMounted` 调用 |
| 2 前端 API 签名 | `frontend/src/api/analytics.ts` | `getConsumptionTrend` / `getTopCustomers` / `getDeviceDistribution` 三个函数签名加参数 |
| 3 路由 | `backend/app/routes/analytics.py` | 读 `request.args.get(...)` → 透传 service → **cache_key 纳入** |
| 4 服务 | `backend/app/services/analytics.py` | `get_consumption_trend_with_metric` / `get_device_type_distribution_with_metric` 独立加参数 + `stmt.where(...)`；`get_top_customers_with_metric` 与 `get_consumption_customer_counts` 共用 `_apply_consumption_customer_filters`，改筛选只改 helper 一处 |

> 注意：不要复用同文件后方的 `_apply_customer_filters`（回款分析专用，走 `Invoice.customer_id`、
> 画像字段用 `Customer.scale_level/consume_level`、无 `erp_system`）。消耗分析筛选已抽为
> `_apply_consumption_customer_filters`（`CustomerProfile` + `IndustryType` + `erp_system`）。

## 缓存 key 陷阱（最关键）

三个端点均有 Redis 缓存，namespace 分别为 `analytics_consumption_trend` /
`analytics_top_customers` / `analytics_device_distribution`（TTL 900s）。

**新增筛选参数若不纳入 cache_key，切筛选值后会命中上一次筛选的缓存**，表现为：
UI 显示已选新值、网络请求已发出、但返回数据与上一次完全相同。这是本类需求最
高发的假生效 bug。

三个 cache_key 均为 f-string 拼接，`is_real_estate` 插在 `account_type` 与 `industry` 之间
（2026-12-21 新增房产筛选）；`erp_system` 插在 `consume_level` 与 `manager_id` 之间：

```python
cache_key = f"{start_date}:{end_date}:{cid}:{account_type}:{is_real_estate}:{industry}:{scale_level}:{consume_level}:{erp_system}:{manager_id}:{sales_manager_id}:scope:{scope_user_id or 'all'}"
```

> 注：`top` 端点的 key 在前面多 `{limit}:{metric}:{keyword}`，结构不同，勿盲目复制；
> 且现以 `v2:` 开头（2026-12-21 响应新增 `active_customers`/`total_customers` 后升版本，
> 避免旧缓存缺字段）。

**cache_key 里放的是 Python f-string 的 repr，不是查询参数原值**：`is_real_estate`
解析为 `bool`，落进 key 是 `True`/`False`（大写）；缺省是 `None`。断言 key 内容的测试
必须大小写不敏感或直接断言 `":True:"`/`":False:"`——2026-12-23 修复的 nightly 红灯
（`test_consumption_trend_real_estate_cache_isolation`）就是按 `":true:"` 断言 bool 插值，
且该测试只在 nightly 全量 job 执行，PR 阶段未拦住。

**响应字段扩展必须升 cache_key 版本**：旧缓存命中时新字段缺失，前端只能回退 0，
表现为「改了后端但页面数据不对」直到 TTL 过期。

## ERP 系统筛选取值口径

- 存储：`Customer.erp_system`（`String(100)`），存 **`ErpSystem.value`**（如 `yonyou`/`kingdee`），**不是 name**
- 字典：`GET /api/v1/erp-systems` → `[{id, name, value, sort_order, created_at}]`
- 前端选项：`label = es.name`，`value = es.value`（与客户管理页/余额管理页/结算单页完全一致）
- 后端匹配：`stmt.where(Customer.erp_system == erp_system)` 精确等值
- 三个 service 查询**均已 join `Customer`**（`DailyConsumption.customer_id == Customer.id`），
  故只需追加 where，**无需新增 join**；也不要放进 `if industry or scale_level or consume_level:`
  的 CustomerProfile join 守卫块内（ERP 字段在 Customer 表，不在 CustomerProfile）

## 房产客户筛选取值口径

- 存储：`Customer.is_real_estate`（`Boolean`, nullable），NULL 表示历史未标记。
- 参数：`is_real_estate=true|false`；缺省/空串不筛选（返回全量）。
- 后端匹配：`Customer.is_real_estate.is_(True/False)` 精确匹配；**false 不包含 NULL**
  （与客户管理页 `Customer.is_real_estate == is_real_estate` 口径一致）。
- 页面默认 `is_real_estate=true`（下拉显示“是”），`handleReset()` 恢复为 true；
  后端不设默认值，未传即全量，便于其他调用方复用。
- 前端桥接：`filters.is_real_estate: boolean | null` ↔ `FilterDropdown` 的
  `'true' | 'false' | ''`（复用 `BOOLEAN_FILTER_OPTIONS`）。
- 该筛选同时作用于三个端点：trend/device 各自追加 where，
  top/counts 经 `_apply_consumption_customer_filters` 共用；因此也改变
  `active_customers` / `total_customers` 的分母范围。

## 空值与不存在值

| 输入 | 行为 |
|---|---|
| 空串 / 缺失 | 不加 where，返回全量（前端用 `filters.x \|\| undefined` 不拼参） |
| 不存在的 value | 结果为空列表（非报错）；device-distribution 返回 `[]`，trend/top 返回 `[]` |

## 数据可见性

`mine_user_id` scope 约束（服务端强制，无 `customers:view_all` 时仅统计当前用户负责的客户）
与 ERP 筛选是叠加关系：ERP 只是在 scope 之上再追加 where。scope 已并入 cache_key
（`scope:{scope_user_id or 'all'}` 后缀），新增筛选不要破坏该后缀。

## 客户数口径：活跃客户数占比（`/consumption/top`）

> 2026-12-21 修复：KPI「活跃客户数」占比原为前端占位公式
> `Math.round(activeCustomers / 100 * 100)`（恒等于活跃数），且活跃数来自 `limit=500`
> 的排行去重（超 500 被截断）。

### 契约

`GET /api/v1/analytics/consumption/top` 响应顶层新增（与 `data` 同级）：

| 字段 | 口径 |
|---|---|
| `active_customers` | 查询时间范围内有 `DailyConsumption` 的 `DISTINCT customer_id` 数，受全部筛选 + `mine_user_id` 约束 |
| `total_customers` | 当前筛选条件下 `Customer.deleted_at IS NULL` 的客户总数（`COUNT(DISTINCT Customer.id)`），**不受时间范围限制**；由 `get_consumption_customer_counts` 与 `get_top_customers_with_metric` 共用 `_apply_consumption_customer_filters` |

前端公式（`Consumption.vue::calculateStats`）：

```text
占比 = round(active_customers / total_customers * 100)，total_customers 为 0 时 0
```

页面默认筛选 `account_type='正式账号'` 且 `is_real_estate=true`，即
「活跃客户数 ÷ 当前筛选客户总数（默认：正式账号 + 房产客户）」。分母随全部筛选
（含账号类型、房产客户）变化，避免 >100%。

**禁止**：从 `data`（最多 `limit` 行）去重充当活跃客户数；用前端列表长度、截断数据或硬编码
常数当分母。

### 基线 → 预期改进

- **基线**：`Consumption.vue` 的 `activeRate` 用 `/ 100 * 100` 占位，占比显示值等于活跃客户数；
  活跃数由 `limit=500` 排行去重，客户数 >500 时被截断。
- **预期改进**：占比类 KPI 分子/分母均由后端按同一筛选口径返回；`total_customers` 不受时间范围
  限制；新增/修改筛选时同步 `_apply_consumption_customer_filters`；字段扩展升 cache_key 版本。
  对照验证：同类页面（回款/健康度）新增占比指标先核对后端是否已有同源计数，禁止前端兜底魔数。

### 客户数口径测试

- `backend/tests/test_analytics_service.py::TestGetConsumptionCustomerCounts` — 活跃/总数取值与零值
- `backend/tests/integration/test_analytics_api.py::test_top_customers_counts_filter_scope` —
  活跃受时间范围影响、总数不受；账号类型筛选同时作用于两者
- `frontend/tests/e2e/test_analytics.spec.ts`「统计卡片显示」— 占比文案为 `占比 N%` 且 ≤100

## Validation & Error Matrix

| 场景 | 预期 |
|---|---|
| `?erp_system=yiao` | 仅返回 erp_system=yiao 的客户的消耗 |
| `?is_real_estate=true` | 仅返回 `Customer.is_real_estate=true` 的客户；`=false` 仅返回 false（NULL 不匹配） |
| `?is_real_estate=`（空串） | 全量（后端不设默认，前端默认传 true） |
| `?erp_system=`（空串） | 全量 |
| `?erp_system=nonexistent` | `[]` |
| 连续请求不同 erp_system | 各自返回各自数据（缓存不串味） |
| 筛选条件下无客户 | `active_customers=0`、`total_customers=0`，前端占比 `0%` |
| 时间范围无消耗但筛选命中客户 | `active_customers=0`、`total_customers=N`，前端占比 `0%` |

## Tests Required

`backend/tests/integration/test_analytics_api.py`：

- `test_consumption_trend_filter_erp_system` — 命中/不存在值/全量对比
- `test_top_customers_filter_erp_system` — 按 customer_id 断言命中与排除
- `test_device_distribution_filter_erp_system` — 命中/不存在值
- `test_consumption_trend_erp_system_cache_isolation` — **断言 cache_key 含筛选值**
- `test_top_customers_counts_filter_scope` — `active_customers`/`total_customers` 口径与筛选范围
- `test_consumption_filters_is_real_estate` — 房产/非房产排行互斥，客户数与 trend/device 金额同步筛选
- `test_consumption_trend_real_estate_cache_isolation` — cache_key 含 `is_real_estate` 值
- `frontend/tests/e2e/test_analytics.spec.ts`「是否房产客户筛选默认选中是」— 下拉存在且默认值为“是”

### 缓存隔离测试的正确写法（踩坑记录）

**不要**依赖 `mock_cache` fixture 替换全局 `base.cache_service` 来捕获 key：

1. `routes/analytics.py` 是 `from ..cache.base import cache_service` 的**模块级绑定**。
   若该模块在 fixture 替换全局之后被重新导入，请求会打到未 mock 的真实实例，
   捕获不到任何调用（表现为全量跑时 `mock_cache.set.call_args_list == []`，单跑却正常）。
2. 也不要做「端到端命中断言」：测试环境无 Redis，真实 `cache_service.get()` 遇连接
   异常会**静默返回 None**（异常被 `except` 吞掉只打 warning），永远"未命中"，
   无法暴露 cache_key 漏参缺陷。

**正确写法**：测试内 patch 路由模块的 cache_service，并断言 `set` 收到的 key。

```python
spy_cache = MagicMock()
spy_cache.get = AsyncMock(return_value=None)   # 永不命中，确保每次都写缓存
spy_cache.set = AsyncMock(return_value=True)
original = analytics_routes.cache_service
analytics_routes.cache_service = spy_cache
try:
    ...
    # cache_service.set(prefix, data, key) → key 是第三个位置参数
    trend_keys = [c.args for c in spy_cache.set.call_args_list
                  if c.args and c.args[0] == "analytics_consumption_trend"]
    assert any("yonyou" in str(a) for a in trend_keys[-1][2:])
finally:
    analytics_routes.cache_service = original
```

**有效性必须实证**：改好后注入 bug（临时从 cache_key 删掉 `:{erp_system}`）确认测试
FAILED，再还原确认 PASSED。只跑通过不注入验证，无法证明测试真的能捕获缺陷。

## 视图粒度（按天 / 按月）与前端聚合

> 2026-12-18：消耗趋势图新增「按天 / 按月」切换与结算费用 7/30 期移动平均线。接口不变，按月聚合在前端完成。

### 契约

- `/consumption/trend` 始终返回**按天**数据（`date` 已是 CST 日期串 `YYYY-MM-DD`）。
- 按月聚合在前端：`frontend/src/utils/trend.ts::aggregateMonthly` 按 `date.slice(0, 7)` 求和，
  跳过 `date` 为空的行，输出按月份升序。
- 移动平均：`movingAverage(values, window)`，窗口不足时对已有前缀求均值（partial window），
  输出与输入等长，保证曲线从第一个点连续。
- 粒度只影响图表：KPI（`calculateStats`）、客户排行、设备分布始终使用按天数据。

### 为什么不在 SQL 里按月聚合

`DailyConsumption.consumption_date` 是 `DateTime(timezone=True)`，存的是**本地日期的 UTC 起点**
（CST 每月 1 日 00:00 = UTC 上月最后一天 16:00）。直接
`date_trunc('month', consumption_date)` 会把每月 1 日的数据归到上个月。
若确需 SQL 侧聚合，必须先用 `timezone('Asia/Shanghai', consumption_date)` 再 `date_trunc`。

### Tests Required

- `frontend/src/utils/__tests__/trend.test.ts`：跨月边界分属不同月、同月求和、跳过空日期、
  空数组、单点、窗口不足（partial window）、窗口 1、滚动窗口。

### Wrong vs Correct

```ts
// Wrong：SQL 直接按月截断，每月 1 日数据落入上月
func.date_trunc("month", DailyConsumption.consumption_date)

// Correct：前端按已转好的 CST 日期串聚合
aggregateMonthly(consumptionTrend.value) // 按 date.slice(0, 7) 求和
```
