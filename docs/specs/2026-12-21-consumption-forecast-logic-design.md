> 归档来源：根目录 `FORECAST_LOGIC_PLAN.md`（2026-12-21 移入归档，原件已删除）

**创建日期**: 2026-12-21
**状态**: 已实现（v1；基线与截断口径已被 v2/v3 取代，见下）
**相关模块**: 客户分析-预测消费（`backend/app/services/analytics.py`、`frontend/src/views/analytics/Forecast.vue`）

> **核实与取代说明**（2026-12-21 对照实现核实）：
> - 仍生效：最新完整 CST 月锚点、3:2:1 加权、休眠 0 元行与覆盖客户分母、跨年趋势与 forecast_months 语义、汇总当月实盘口径、row_id 合成键。
> - 被 v2（`2026-12-21-consumption-forecast-amount-design.md`）取代：基线由「用量×单价」改为金额优先（真实金额优先、缺金额月单价补齐）。
> - 被 v3（`2026-12-21-consumption-forecast-calibration-design.md`）取代：3×月总量中位数截断改为「真实锚定行不截断、估算行 3×P95」；预测宇宙限定正式账号。
> - 现行权威口径：`.trellis/spec/backend/analytics-forecast.md`。

# 预测消费逻辑优化（forecast-logic）

## Context

用户要求：详细分析「预测消费」页（`frontend/src/views/analytics/Forecast.vue` + `backend/app/services/analytics.py` 预测段）的预测逻辑，基于现状实现合理的「基于历史用量估算的未来消费预测」；并解释/修复「覆盖客户恒为 11/11、活跃客户预测数不对」。

已核实的根因（全部在本会话读过源码）：

1. **覆盖客户 11/11 的直接原因**：`forecast_consumption` 主查询以 `usage_subq`（最新数据月有消费记录的客户×设备）为驱动表（analytics.py:1754），而活跃窗口 = 最新月 + 前 2 个月（analytics.py:1720），必然包含最新月 → 凡出现在结果里的客户 `is_active` 恒为 True → `active_customer_count == total_customer_count` 恒成立。
2. **11 这个数字的来源**：`forecast_months`（前端默认 12）被错误用于截断明细**行数**：`forecasts = forecasts[:forecast_months]`（analytics.py:1834-1836）。12 行客户×设备去重后 11 个客户 → 「11/11」。summary 也基于截断后的列表计算，预测总额同样被低估。
3. **基线月不是完整月**：`_get_latest_usage_month`（analytics.py:2127）取 `max(consumption_date)` 所在月；当月数据只同步到月中时，半月用量被当作整月基线 → 系统性低估。
4. **冷启动量级错误**：`_get_median_usage_by_type_and_level`（analytics.py:2135）对**日行** `order_count` 取 AVG（日均），却当作**月用量**使用。
5. **离群截断量级错误 + N+1**：`_cap_outlier`（analytics.py:2175）用 3×日均截断**月总量**，几乎每行都被截断（「截断修正」刷屏且金额被大幅压低），且每行发一条 SQL。
6. **算法只有单月保持**：最新月偶然波动被原样放大到所有未来月。
7. **参数语义混乱**：`year/month/apply_to/forecast_until` 对明细列表完全无效；趋势里 `end_month = start_month + forecast_months - 1` 在 `apply_to=all` 时从 1 月起算（选 3 个月只显示 1-3 月全是实盘），且封顶 12 个月 → 前端「24 个月」选项永远无法生效；趋势把「无数据的过去月」标成 `is_actual=False` 并画未来预测值，误导。
8. **汇总口径错误**：`month=None` 时「本月实盘」实际是年初至今累计（analytics.py:1887-1888），环比用 YTD 对比上月全月。
9. **时区**：用量窗口用 naive `date` 边界比较 `timestamptz`（analytics.py:1710-1711）；`consumption_date` 存「CST 日期的 UTC 起点」（见 analytics.py:268 注释），UTC 会话下会漏掉 CST 每月 1 号。
10. **前端 row-key 重复**：`row-key="customer_id"`（Forecast.vue:259），同客户多设备行 key 重复。

目标终态：加权移动平均的月用量预测（数据不足自动降级为保持/冷启动），休眠客户可见且不计入预测总额，覆盖客户卡片分子分母语义正确，预测月数参数真正控制趋势图时间范围（支持跨年 24 个月）。

## Approach

按步骤顺序实施；步骤 1-5 为后端（同一文件 `backend/app/services/analytics.py`），步骤 6 前端，步骤 7 测试。步骤 3 依赖步骤 2（删旧 helper）；步骤 4、5 依赖步骤 2 的新口径；步骤 6 与后端可并行。

### 步骤 1：`_get_latest_usage_month` 改为「最新完整 CST 月」（analytics.py:2127-2133）

保持签名 `async def _get_latest_usage_month(self) -> Optional[date]`，返回月首 `date`。新逻辑：

1. 现有 `max(consumption_date)` 查询不变；无数据返回 `None`。
2. `max_date` 转 CST 日期定月：`from ..utils.timezone import CST, cst_today`；`cst_max = max_date.astimezone(CST)`；`anchor = date(cst_max.year, cst_max.month, 1)`。
3. 若 `anchor == cst_today().replace(day=1)`（最新数据月就是进行中的当前月）：查一条 EXISTS——`select(DailyConsumption.id).where(DailyConsumption.consumption_date < dt(anchor.year, anchor.month, 1, tzinfo=CST).astimezone(UTC)).limit(1)`（`dt` 即 `datetime`，文件内已有 `from datetime import datetime as dt` 局部导入模式，照抄 analytics.py:1883 的写法）。存在更早数据 → `anchor -= relativedelta(months=1)`；不存在（只有当月数据的新部署）→ 保留当月作基线（有数据总比没有强，置信度本来就是 low）。
4. 返回 `anchor`。

调用方 `forecast_consumption`（1691）与 `record_prediction_accuracy`（2335）自动受益，无需改动调用处。

### 步骤 2：重写 `forecast_consumption`（analytics.py:1654-1838）

签名不变（`year/month/apply_to/forecast_months/forecast_until` 继续接受；docstring 注明：明细是「未来每月」的用量×单价估算，与 year/month 筛选无关；`forecast_months/forecast_until` 只影响趋势接口）。**删除 1834-1836 的行截断块**。新实现固定 3 条 SQL（单价 + 月聚合 + 主查询），不再逐行查询：

1. `unit_prices = await self.get_unit_prices()`（现有方法，2223）。
2. `anchor = await self._get_latest_usage_month()`；`None` → 返回 `[]`。
3. 窗口 = anchor 及其前 2 个完整月（共 3 个月）。边界用 CST-aware datetime（照抄 analytics.py:1883-1885 模式）：
   - `window_start = dt(first.year, first.month, 1, tzinfo=CST).astimezone(UTC)`，`first = anchor - relativedelta(months=2)`
   - `window_end = dt(anchor.year, anchor.month, monthrange(...)[1], 23, 59, 59, tzinfo=CST).astimezone(UTC)`
4. **查询 A（月聚合）**：
   ```python
   cst_month = func.date_trunc("month", DailyConsumption.consumption_date.op("AT TIME ZONE")("Asia/Shanghai"))
   usage_stmt = (
       select(
           DailyConsumption.customer_id,
           DailyConsumption.device_type,
           cst_month.label("month_start"),
           func.coalesce(func.sum(DailyConsumption.order_count), 0).label("orders"),
       )
       .where(DailyConsumption.consumption_date >= window_start,
              DailyConsumption.consumption_date <= window_end)
       .group_by(DailyConsumption.customer_id, DailyConsumption.device_type, cst_month)
   )
   ```
   `AT TIME ZONE 'Asia/Shanghai'` 把 timestamptz 转成 CST 墙钟 timestamp 再 trunc，月桶不依赖会话时区。结果存 `usage: dict[(cid, dev), dict[month_start, int]]`（`month_start` 是 naive datetime，直接作 key）。
5. **查询 B（客户×设备全集 + 画像 + 活跃标记）**：驱动表改为「历史上出现过消费的客户×设备对」，休眠客户也能进明细：
   ```python
   pairs_subq = select(DailyConsumption.customer_id, DailyConsumption.device_type).distinct().subquery()
   active_subq = (
       select(DailyConsumption.customer_id.label("active_cid"))
       .where(DailyConsumption.consumption_date >= window_start,
              DailyConsumption.consumption_date <= window_end)
       .group_by(DailyConsumption.customer_id)
       .having(func.coalesce(func.sum(DailyConsumption.order_count), 0) > 0)
       .subquery()
   )
   ```
   `profile_subq` 沿用现有（1734-1741）。主查询 `select_from(pairs_subq).join(Customer, pairs_subq.c.customer_id == Customer.id).outerjoin(profile_subq, ...).outerjoin(active_subq, pairs_subq.c.customer_id == active_subq.c.active_cid)`，select 列与现有 1745-1753 相同（`device_type` 改取 `pairs_subq.c.device_type`，`is_active = active_subq.c.active_cid.isnot(None)`）。`Customer.deleted_at.is_(None)` 及 `customer_id/keyword/device_type/mine_user_id` 四个筛选条件原样保留（1761-1773，`device_type` 筛选改作用于 `pairs_subq.c.device_type`）。
6. **Python 内计算**（不再发 SQL）：
   - `level_by_cid = {row.customer_id: row.consume_level for row in result}`。
   - 遍历查询 A 中 `orders > 0` 的行，收集：`totals_by_device[dev].append(orders)`；`totals_by_level[(dev, level_by_cid.get(cid))].append(orders)`（level 为 None 时只进 device 桶）。
   - `cap_by_device = {dev: int(3 * median(v)) for dev, v in totals_by_device.items()}`（`from statistics import median` 顶部导入；3×**月总量中位数**——中位数对离群值自身免疫，均值会被离群值自身抬高导致截断失效）。
   - `cold_by_level = {k: int(sum(v)/len(v)) for k, v in totals_by_level.items() if k[1]}`、`cold_by_device = {dev: int(sum(v)/len(v)) ...}`（月均，替代日均）。
   - 逐行（客户×设备）：
     - `months = usage.get((cid, dev), {})`。
     - **休眠**（`is_active` False）：`est = 0`，`method = "dormant"`，`amount = 0.0`，保留行（前端「已休眠」标签从此可见）。
     - **活跃且窗口有用量**（`sum(months.values()) > 0`）：按月份降序排，权重依次 3、2、1（最近月 3）；`est = round(sum(w*u) / sum(w))`。只有 1 个有数据月 → `method = "historical_hold"`；≥2 个月 → `method = "moving_average"`。缺失月不参与（不按 0 计入，避免新客户被过度衰减）。
     - **活跃但该设备窗口零用量**：冷启动，依次查 `cold_by_level[(dev, level)]` → `cold_by_device[dev]` → 0；`method = "cold_start"`。
     - 截断：`cap = cap_by_device.get(dev)`；`cap` 存在且 `est > cap` → `est = cap`，`method = "trimmed"`（覆盖前面的方法标注）。
     - `unit_price = unit_prices.get(dev, 10.0)`；`amount = round(est * unit_price, 2)`。
     - 输出 dict 键与现有 1817-1830 完全一致（`estimated_usage = est`）。**不再跳过 amount<=0 的行**（休眠行 amount=0 需要展示）。
   - `forecasts.sort(key=lambda x: x["forecast_amount"], reverse=True)` 保留；直接返回，不截断。

### 步骤 3：删除旧 helper

`_cap_outlier`（2175-2185）与 `_get_median_usage_by_type_and_level`（2135-2173）整体删除。已核实调用方仅 `forecast_consumption` 与 `backend/tests/test_analytics_service.py` 的 patch（步骤 7 重写）。复核命令：`rg -n "_cap_outlier|_get_median_usage_by_type_and_level" backend/app` 应为 0 处。`_estimate_future_consumption`（2210-2219）保留不动——截断移除后它与 summary 口径自动一致。

### 步骤 4：`get_forecast_summary` 口径修复（analytics.py:1840-1949）

1. 计数（1870-1874）：`active_count = len({f["customer_id"] for f in forecasts if f["is_active"]})`；`total_count = len({f["customer_id"] for f in forecasts})`。分母现在是「明细中有历史的客户」（含休眠），分子是活跃子集 → 卡片出现真实的「活跃/总数」差异。`total_forecast` 仍只加活跃行。
2. 实盘月份：`today = cst_today()`；`target = date(year, month, 1) if month is not None else date(today.year, today.month, 1)`。`actual_start/actual_end` 用 target 月的 CST 边界（现有 1883-1885 写法，去掉 else 分支的 YTD 口径）。卡片「本月实盘」在未选月份时就是当前 CST 月。
3. 环比：`prev = target - relativedelta(months=1)`，上月查询边界改为 prev 月的 CST 起止（替换 1911-1924 的 `now` 推导）；`mom = round((actual/prev - 1)*100, 2)` 仅当两者 >0，否则 0.0。删除 `now = datetime.utcnow()`（1877）及相关导入若不再被用。
4. `confidence` 逻辑不动。

### 步骤 5：`get_forecast_trend` 重写月份序列与实盘判定（analytics.py:1951-2050）

签名不变。替换 1972-2001 的范围计算与 2035-2039 的判定：

1. `today = cst_today()`；`cur = (today.year, today.month)`。
2. 起点：`start = (year, 1)`；若 `apply_to == "future_only" and year == cur[0]` → `start = cur`。
3. 终点（元组比较 `(y, m)`）：
   - `forecast_until` 可解析 → `end = (ey, em)`（允许跨年；解析失败回退 `(year, 12)`，沿用现有 try/except）。
   - 否则 `forecast_months` 为正 → 预测期从**当前 CST 月**起算 N 个月：`idx = cur[0]*12 + cur[1]-1 + min(forecast_months, 24) - 1`；`end = (idx//12, idx%12 + 1)`。
   - 否则 `end = (year, 12)`。
   - `end < start` → 返回 `[]`。
4. 用整数索引循环生成 `[(y, m), ...]`（start 到 end 含端点），替换 `range(start_month, end_month+1)`；每月 actual 查询沿用现有 CST 边界写法（2012-2033），`month` 字段格式 `f"{y}-{m:02d}"`。
5. 判定：
   - `(y, m) < cur`（过去月）：`is_actual = True`，`forecast = actual`（哪怕 0——不再把未来预测值画到过去月上）。
   - `(y, m) == cur`（当月，部分实盘）：`is_actual = actual > 0`，`forecast = future_forecast`（整月估算 vs 部分实盘线）。
   - 未来月：`is_actual = False`，`actual = None`，`forecast = future_forecast`。
   - `actual` 字段维持 `round(actual, 2) if actual > 0 else None`。
6. `future_forecast = await self._estimate_future_consumption(mine_user_id=...)` 保留（2004）。

### 步骤 6：前端（2 个文件）

`frontend/src/api/analytics.ts`：
- `ConsumptionForecast.forecast_method` 联合类型扩为 `'historical_hold' | 'moving_average' | 'cold_start' | 'trimmed' | 'dormant'`（284-295）。
- 接口加可选字段 `row_id?: string`（前端合成键）。

`frontend/src/views/analytics/Forecast.vue`：
- `loadForecastData`（593）：`forecastList.value = (responseData.forecasts || []).map((f) => ({ ...f, row_id: \`${f.customer_id}-${f.device_type}\` }))`；DataTable `row-key="row_id"`（259）。
- `methodLabel`（546）map 增加 `moving_average: '移动平均'`、`dormant: '休眠'`。
- 覆盖客户卡片 trend-label（199）：`活跃客户预测数` → `活跃客户 / 有历史客户`。
- 列标题（497）：`估算用量` → `估算月用量`。
- `initForecastChart` 月份标签（662-665）：`const years = new Set(trendData.value.map((i) => i.month.split('-')[0]))`；跨年（`years.size > 1`）时标签用 `item.month`（YYYY-MM），否则维持 `${m}月`。
- 样式：在 `.method-trimmed`（1102-1105）后新增 `.method-moving_average { background: #dbeafe; color: #1e40af; }`（与 historical_hold 同色系）、`.method-dormant { background: #f1f5f9; color: #64748b; }`（与 inactive 同色系）。

### 步骤 7：测试

**重写 `backend/tests/test_analytics_service.py` 的 `TestForecastConsumption`（1693-1804）与 `TestGetForecastTrend`（1853-1908）**（mock 风格沿用 `make_mock_execute_result` / `analytics_service` fixture）。新查询执行顺序：`forecast_consumption` = ① `get_unit_prices`（`.scalars().all()`，空表回退默认）② 查询 A（`.all()`）③ 查询 B（`.all()`）；`_get_latest_usage_month` 继续用 `_patch.object(..., AsyncMock(return_value=date(2026, 7, 1)))`。用例（全部 patch 掉 `_get_latest_usage_month`）：

1. **加权移动平均**：客户 1×L 三个月用量（2026-05/06/07 = 100/200/300），查询 B 给 `is_active=True`、`consume_level="C1"` → `estimated_usage == round((300*3+200*2+100*1)/6) == 233`，`method == "moving_average"`，`amount == 233*14.5`。（cap = 3×median([100,200,300]) = 600，不触发截断。）
2. **单月保持**：只有 2026-07 = 100 → `method == "historical_hold"`，`estimated_usage == 100`。
3. **休眠客户**：查询 B 含客户 2（`is_active=False`），查询 A 无其月行 → 结果含客户 2 行：`amount == 0.0`、`method == "dormant"`、`is_active is False`。
4. **冷启动（月均）**：客户 3 活跃（另一设备 N 有用量），L 设备窗口零用量；查询 A 中其他客户 L 月总量 [100, 200]、level 均 C1，客户 3 level C1 → L 冷启动 `est == 150`，`method == "cold_start"`。
5. **截断（中位数口径）**：某客户 L 月用量 [10000]，其余客户 L 月总量 [100, 200] → 中位数 200，cap = 600 → `est == 600`，`method == "trimmed"`。
6. **forecast_months 不截断明细**：构造 15 个客户行，`forecast_consumption(year=2026, forecast_months=3)` 返回 15 行。
7. **无数据**：`_get_latest_usage_month → None` → `[]`（沿用现有用例，mock 序列改为仅 ①）。

`TestGetForecastSummary`（新增类）：patch `service.forecast_consumption` 返回固定列表（2 活跃客户 + 1 休眠），mock 后续 3 个 `.scalar()`（本月 actual、上月 actual、置信度月份数）；断言 `active_customer_count == 2`、`total_customer_count == 3`、`total_forecast` 只含活跃行；`month=None` 时实盘窗口为当前 CST 月（用 `freeze_time` 固定日期，直接断言环比数值）。

`TestGetForecastTrend` 重写：`freeze_time("2026-08-15 04:00:00")`（UTC → CST 同日 12:00），patch `_estimate_future_consumption → 85874.0`，12 个 `.scalar()` 中 7 月 = 80042.5 其余 0：
- 7 月（过去）：`is_actual True`、`forecast == 80042.5`；1 月（过去、零数据）：`is_actual True`、`forecast == 0.0`、`actual is None`（新口径，改旧断言）。
- 8 月（当月）：`forecast == 85874.0`；9 月（未来）：`is_actual False`、`forecast == 85874.0`。
- **跨年**：`get_forecast_trend(year=2026, forecast_months=24)`（默认 apply_to=all）→ 序列 2026-01 起，预测期从当月 2026-08 起 24 个月到 2028-07，共 31 项；断言末项 `month == "2028-07"`、`len == 31`。mock `.scalar()` 按序列长度给 0。
- `forecast_until="2027-03"` → 末项 `2027-03`。
- 无数据用例沿用（全 0 → 过去月 forecast 0，未来月 0）。

**新增集成测试 `backend/tests/integration/test_forecast_api.py`**（真实 PG，验证 SQL 正确性——mock 测不到 `AT TIME ZONE`/月聚合）：
- fixture 用 `db_session` + `test_client` + `auth_token`；客户造数照抄 `import_customer`（conftest.py:345-390）的 raw SQL INSERT 模式（不需要 customer_balances，预测不查余额），造 3 个客户：A（活跃，L 设备在基线月及前 2 月各 100/200/300 单，另在**当前进行中月**加一行 999 单验证不完整月被排除）、B（活跃，N 设备在**基线月** 50 单——不能放当前月，否则落在窗口外被判休眠）、C（休眠，仅 6 个月前有 L 设备记录）。`daily_consumptions` INSERT 字段：`customer_id, consumption_date, device_type, layer_type('L'), order_count, total_cost, created_at, updated_at`；`consumption_date` 写「CST 日期的 UTC 起点」：`datetime.combine(cst_day, time(0,0), tzinfo=CST).astimezone(UTC)`（`from app.utils.timezone import CST, UTC`）。基线月 = 当前 CST 月的上一月（因存在更早数据），测试用 `cst_today()` 动态推导，不依赖运行日期。
- 请求 `GET /api/v1/analytics/consumption/forecast?force_refresh=true`，headers `{"Authorization": f"Bearer {auth_token}"}`；断言：`summary.active_customer_count == 2`、`summary.total_customer_count == 3`（**11/11 类问题回归**）；A 的 L 行 `estimated_usage == 233`（当前月 999 单不参与）、`forecast_method == "moving_average"`；C 行 `is_active False`、`forecast_amount == 0`、`forecast_method == "dormant"`；`forecast_months=3` 时明细行数不变。
- `GET /api/v1/analytics/consumption/forecast-trend?year=<cst_today().year>&forecast_months=24&force_refresh=true` → 末项月份 = 当前 CST 月 +23，含跨年项。
- 清理：fixture teardown `DELETE FROM daily_consumptions WHERE customer_id IN (...)` + `DELETE FROM customers ...`（照 import_customer 模式；db_session 的 TRUNCATE 兜底）。

## Critical files & anchors

- `backend/app/services/analytics.py:1654-2219` — 预测段全部改动（forecast_consumption / summary / trend / helper 删除）；行号为当前快照，编辑前重读。
- `backend/app/services/analytics.py:2127` — `_get_latest_usage_month`，步骤 1 唯一锚点。
- `frontend/src/views/analytics/Forecast.vue:192-211,593-621,662-665` — 卡片、数据加载、图表标签三处分散改动。
- `backend/tests/test_analytics_service.py:1693-1908` — 需整体重写的两个测试类；`make_mock_execute_result`（235）复用。
- `backend/tests/integration/conftest.py:345-390` — `import_customer` 造数模板（只读参考，不改）。

## Verification

1. 后端单测（改完步骤 1-5、7 后）：`cd backend && .venv/bin/python -m pytest tests/test_analytics_service.py -k "Forecast or forecast" -x -q`。预期全绿，含加权值 233、休眠行、forecast_months 不截断、跨年趋势断言。
2. 集成测试（需本地 test PG `customer_platform_test`，conftest 默认 `postgres:postgres@localhost:5432`）：`cd backend && .venv/bin/python -m pytest tests/integration/test_forecast_api.py -x -q`。这是新行为的主证据：真实 SQL 下 active=2/total=3、A 估算 233、C 休眠 0、24 月跨年趋势。
3. 前端静态检查：`cd frontend && npm run type-check && npm run lint`（0 error；既有 warning 不处理）。
4. 浏览器冒烟（本地 dev 库无消费数据，先造数）：写一次性脚本 `backend/scripts/seed_forecast_demo.py`（同步引擎模式照抄 `scripts/backfill_customer_balances.py:1-45`：`settings.database_url.replace("+asyncpg","")`），按集成测试同样的 3 客户数据造数（客户名加 `DEMO_` 前缀便于清理）；`cd backend && .venv/bin/python scripts/seed_forecast_demo.py` 后启动前后端 dev 服务，浏览器打开预测消费页验证：覆盖客户卡片显示 `2/3`（不再是 N/N）、明细含「已休眠」行与「移动平均」标签、预测参数选 24 个月后趋势图出现跨年月份标签（YYYY-MM）。验证后删除 DEMO 数据（脚本加 `--clean` 分支按名称前缀删除）并删除该脚本、停止 dev 服务。
5. 回归确认：`cd backend && .venv/bin/python -m pytest tests/unit/services/test_analytics_service.py tests/unit/test_timezone_fixes.py -q`（单价回退与 CST 口径不受影响）。

## Assumptions & contingencies

- **算法选型**：3 个月加权移动平均（3:2:1）+ 单月保持 + 月均冷启动 + 3×月总量中位数截断。不上回归/季节性模型——当前数据只有几个月（就绪度横幅按 12 个月目标积累），复杂模型无数据支撑。若用户后续要趋势外推，在 `moving_average` 分支上扩展。
- **覆盖客户分母**＝明细中有历史的客户数（含休眠），不是全部客户；全部客户覆盖率已由「数据就绪度」卡片与横幅表达。若用户要分母为全部客户，把 `total_count` 改为带 `mine_user_id` 筛选的 `Customer` count 查询即可。
- **休眠客户进明细**（预测 0）：让「状态」列与分母有意义；若用户不想看休眠行，前端加状态筛选即可，不影响口径。
- 若本地 test PG 未运行：集成测试会连接失败——先 `pg_isready -h localhost -p 5432` 确认；不可用则如实报告集成验证缺失，单测 + type-check + 浏览器冒烟（dev 库）仍构成最小验证闭环。
- 若 dev 库 `forecast_unit_prices` 表缺失：`get_unit_prices` 已有回退（analytics.py:2228-2233），不影响验证。
