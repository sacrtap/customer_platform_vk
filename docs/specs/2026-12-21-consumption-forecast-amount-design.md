> 归档来源：根目录 `FORECAST_AMOUNT_PLAN.md`（2026-12-21 移入归档，原件已删除）

**创建日期**: 2026-12-21
**状态**: 已实现（v2；季节门槛/截断/宇宙已被 v3/v4 取代，见下）
**相关模块**: 客户分析-预测消费（`backend/app/services/analytics.py`、`frontend/src/views/analytics/Forecast.vue`）

> **核实与取代说明**（2026-12-21 对照实现核实）：
> - 仍生效：金额优先 3:2:1 加权、缺金额月单价补齐、结算净额兜底（设备类型「结算」）、趋势逐月总额、估算用量 = 基准÷单价。
> - 被 v3（`2026-12-21-consumption-forecast-calibration-design.md`）取代：3×中位数截断 → 真实锚定不截断 / 估算行 3×P95；宇宙限定正式账号；新增当月地板。
> - 被 v4（`2026-12-21-consumption-forecast-seasonal-design.md`）取代：季节门槛「12/12 月 cost>0」→「≥6 用量月」且统一「用量×单价」口径；绝对月索引 → 日历月键（跨年复用）；明细忽略 year/month → 随所选月；新增 base 三级回退（自身近 12 月历史优先于 peers）。
> - 现行权威口径：`.trellis/spec/backend/analytics-forecast.md`。

# 预测消费 v2：金额优先 + 同比季节调整 + 结算兜底（forecast-amount）

## Context

用户判断当前「预测消费」结果不符合预期：现有引擎（`backend/app/services/analytics.py` `forecast_consumption`，上一轮已改为 3 月加权移动平均）只用 `order_count × 单价矩阵` 估算金额，完全忽略了 `daily_consumptions.total_cost` 里已有的真实消费金额。用户要求：① 有几个月实际消耗数据后，以各客户真实月均消费金额为预测基准；② 数据足够时结合同比（去年同月）更准确地推测；③ 缺少金额时用预测参数（单价×用量）或近几个月平均结算金额兜底；④ 趋势图给出后续各月整月预测金额。

已核实的数据事实（本会话读过源码）：
- `DailyConsumption.total_cost`（Numeric(12,2)）由 `cost_calc.py:193-203` 在同步时按计费规则写入；**无计费规则的行 cost=0 但 order_count>0**（`has_pricing_rule=False`）——这正是「缺少金额」的真实形态。
- 结算双模块：`Invoice`（`billing.py:135`）与 `VrSettlement`（`vr_settlement.py:33`），均有 `customer_id / period_start / period_end / total_amount / discount_amount / status`；净额 = `total_amount - coalesce(discount_amount,0)`；终态 `completed`（扣款成功）、`customer_confirmed`（客户已确认）。
- 现引擎固定 3 条 SQL（单价/月聚合/客户全集），锚点 `_get_latest_usage_month` 取最新完整 CST 月；趋势 `get_forecast_trend` 对所有未来月画同一个扁平值 `_estimate_future_consumption()`。
- `record_prediction_accuracy`（analytics.py:2287）调用 `_estimate_future_consumption()`，须保留该入口。

目标终态：明细金额 = 真实月金额加权平均（缺金额月自动用单价×用量补）；客户有整 12 个月金额数据时，未来各月按「去年同月 / 去年月均」季节因子调整；从无消费记录但有结算的客户用近 3 月结算净额均值兜底；明细/汇总口径 = 当前 CST 月整月预测，趋势未来各月 = 基准 × 该月季节因子。

## Approach

步骤 1-4 为后端同一文件 `backend/app/services/analytics.py`（1 是 2/3/4 的前置）；步骤 5 前端可与后端并行；步骤 6 测试依赖 1-4。

### 步骤 1：新增内部引擎 `_build_forecast_models`（重构自 `forecast_consumption`，analytics.py:1654-1854）

签名：
```python
async def _build_forecast_models(
    self,
    customer_id: Optional[int] = None,
    keyword: Optional[str] = None,
    device_type: Optional[str] = None,
    mine_user_id: Optional[int] = None,
) -> List[Dict[str, Any]]:
```
返回 model dict 列表，每项键：`customer_id, company_id, customer_name, device_type, consume_level, is_active, base_amount(float, 截断后未乘季节因子的加权月金额), estimated_usage(int), unit_price(float), forecast_method(str), seasonal(dict[int, float])`。`seasonal` 键为月索引 `y*12+m-1`、值为季节因子；同一客户的多设备行共享同一个 dict 对象。

SQL 执行顺序（单测 mock 按此序）：① `get_unit_prices()` ② 查询 A ③ 查询 C ④ 查询 D-Invoice ⑤ 查询 D-Vr ⑥ 查询 B。

1. **锚点**：`anchor = await self._get_latest_usage_month()`（不改）。`None` 时回退 `anchor = cst_today().replace(day=1) - relativedelta(months=1)`（消费表全空时结算兜底仍可产出；两者皆空自然返回 `[]`）。窗口 = anchor 及前 2 个完整月，CST 边界照抄现有 1696-1699。
2. **查询 A（扩展现有 usage_stmt 1705-1717）**：select 列追加 `func.coalesce(func.sum(DailyConsumption.total_cost), 0).label("cost")`，其余不变。
3. **查询 C（新增，同比季节 profile）**：窗口 = anchor 前 11 个月至 anchor（共 12 个月），CST 边界同上写法：
   ```python
   ly_stmt = (
       select(DailyConsumption.customer_id, cst_month.label("month_start"),
              func.coalesce(func.sum(DailyConsumption.total_cost), 0).label("cost"))
       .where(DailyConsumption.consumption_date >= ly_start,
              DailyConsumption.consumption_date <= window_end)
       .group_by(DailyConsumption.customer_id, cst_month)
   )
   ```
   Python：`cost_months[cid][month_idx] = float(cost)`（仅 cost>0 的月）。**仅当该客户 12 个月全部有 cost>0** 时生成季节 profile：`avg = sum/12`；对 k=1..12，`seasonal[idx(anchor+k)] = min(2.0, max(0.5, cost_months[cid][idx(anchor+k-12)] / avg))`。不足 12 个月 → `seasonal = {}`（因子恒 1，数据就绪度卡片已表达积累进度）。clamp [0.5, 2.0] 防离群。
4. **查询 D（新增，结算兜底）**：只覆盖「从无任何 DailyConsumption 行」的客户。`consumption_cids = select(DailyConsumption.customer_id).distinct()`；对 `Invoice` 与 `VrSettlement` 各发一条：
   ```python
   select(M.customer_id, M.period_start, M.period_end,
          (M.total_amount - func.coalesce(M.discount_amount, 0)).label("net"))
   .where(M.customer_id.isnot(None),
          M.customer_id.notin_(consumption_cids),
          M.status.in_(["customer_confirmed", "completed"]),
          M.period_start >= window_start, M.period_start <= window_end)
   ```
   Python：`period_start/end` 转 CST 定月；`span = (end.y*12+end.m) - (start.y*12+start.m) + 1`；`monthly = float(net) / max(1, span)` 累入 `settle_buckets[cid][idx(period_start CST 月)]`。每个 cid 生成一个 model：`device_type="结算"`（字面量，中文直接进表格/设备图）、`is_active=True`、`base_amount` = 桶内月份降序 3:2:1 加权（单月即该月值）、`forecast_method="settlement_average"`、`estimated_usage=0`、`unit_price=0.0`、`seasonal={}`、`consume_level` 取画像（查询 B 的 profile_subq 不覆盖这些客户，置 `""`）。窗口内无结算的纯结算客户不进明细（无近期信号）。
5. **查询 B（现有 1722-1773 不动）**：pairs/profile/active 子查询与四个筛选原样保留，仍只驱动消费客户。
6. **Python 计算（替换现有 1775-1851）**：
   - 月金额序列：`usage[(cid,dev)][month] = (orders, cost)`；`amt = float(cost) if cost > 0 else orders * unit_price`；`real = cost > 0`。
   - 休眠（`is_active` False）：`base_amount=0, method="dormant", estimated_usage=0`，保留行。
   - 有月数据：月份降序权重 (3,2,1) 加权 → `base_amount = round(Σw·amt/Σw, 2)`。method：仅 1 月 → 该月 real 则 `"amount_hold"` 否则 `"historical_hold"`；≥2 月 → 任一月 real 则 `"amount_average"` 否则 `"moving_average"`。
   - 活跃但该设备窗口零用量（冷启动）：桶统计改用**月金额序列**（cost-or-price）——`cold_by_level[(dev,level)]`、`cold_by_device[dev]` 取均值；`base_amount` 依次取，无桶则跳过行（沿用现有 continue）；`method="cold_start"`。
   - 截断：`cap_by_device[dev] = 3 * median(该设备全部客户月金额)`（`statistics.median`，金额口径替代原用量口径）；`base_amount > cap` → 截断，method 改 `"trimmed"`（cold_start 标注优先，沿用现有优先级）。
   - 展示用量统一公式：`estimated_usage = int(round(base_amount / unit_price)) if unit_price > 0 else 0`（纯用量路径 base=用量×单价，结果与原值一致）。
   - `seasonal` 按 cid 附上（步骤 3 的 profile，缺省 `{}`）。
7. 顶部导入追加 `from ..models.vr_settlement import VrSettlement`（`Invoice` 已导入，见文件头 13-21 行）。

### 步骤 2：`forecast_consumption` 变为薄包装（原 1654-1854 主体移入步骤 1）

签名与参数全部不变（`year/month/apply_to/forecast_months/forecast_until` 继续接受；docstring 改为：明细金额 = **当前 CST 月的整月预测**，基于近 3 完整月真实金额加权平均，缺金额月用单价×用量补；整 12 月金额数据时含同比季节调整；`forecast_months/forecast_until` 只影响趋势）。实现：
```python
models = await self._build_forecast_models(customer_id, keyword, device_type, mine_user_id)
today = cst_today()
tidx = today.year * 12 + today.month - 1
rows = []
for m in models:
    factor = m["seasonal"].get(tidx, 1.0)
    rows.append({
        "customer_id": m["customer_id"], "company_id": m["company_id"],
        "customer_name": m["customer_name"], "device_type": m["device_type"],
        "estimated_usage": m["estimated_usage"], "unit_price": m["unit_price"],
        "forecast_amount": round(m["base_amount"] * factor, 2),
        "forecast_method": m["forecast_method"], "is_active": m["is_active"],
        "consume_level": m["consume_level"] or "",
        "seasonal_factor": round(factor, 2),
    })
rows.sort(key=lambda x: x["forecast_amount"], reverse=True)
return rows
```
新增公开字段 `seasonal_factor`（float，1.0 = 无同比调整）。`get_forecast_summary`（1856-1942）**不改代码**——它对 rows 求和，口径自动变为「当前月整月预测」；仅 docstring 同步一句。

### 步骤 3：未来各月总额 `_forecast_month_totals` + 保留 `_estimate_future_consumption` 入口

替换现有 `_estimate_future_consumption`（2174-2183）为：
```python
async def _forecast_month_totals(
    self, months: List[tuple], mine_user_id: Optional[int] = None
) -> Dict[tuple, float]:
    models = await self._build_forecast_models(mine_user_id=mine_user_id)
    active = [m for m in models if m["is_active"]]
    return {
        (y, m): round(sum(mm["base_amount"] * mm["seasonal"].get(y * 12 + m - 1, 1.0)
                          for mm in active), 2)
        for (y, m) in months
    }

async def _estimate_future_consumption(self, mine_user_id: Optional[int] = None) -> float:
    today = cst_today()
    totals = await self._forecast_month_totals([(today.year, today.month)], mine_user_id)
    return totals[(today.year, today.month)]
```
`record_prediction_accuracy`（2304 调用处）不改。删除原实现里的 `now = datetime.utcnow()`。

### 步骤 4：`get_forecast_trend` 未来月用逐月值（analytics.py:2002, 2036）

- 2002 行改为 `future_totals = await self._forecast_month_totals(months, mine_user_id=mine_user_id)`（months 列表已在 1994-1999 生成）。
- 2036 行 `forecast = future_forecast` 改为 `forecast = future_totals.get((y, m), 0.0)`。
- 过去月/当月判定、actual 查询、范围计算全部不动。docstring「每月返回预测金额（用量×单价）」改为「未来各月 = 客户基准月金额 × 该月同比季节因子之和」。
- 路由 `backend/app/routes/analytics.py:838-841` docstring 同步改为金额优先口径（仅注释，无逻辑改动）。

### 步骤 5：前端（2 个文件）

`frontend/src/api/analytics.ts`（284-296）：
- `ConsumptionForecast.forecast_method` 联合类型扩为 `'historical_hold' | 'moving_average' | 'amount_average' | 'amount_hold' | 'settlement_average' | 'cold_start' | 'trimmed' | 'dormant'`。
- 接口追加 `seasonal_factor?: number`。

`frontend/src/views/analytics/Forecast.vue`：
- `methodLabel` map（547-556）追加：`amount_average: '金额平均'`、`amount_hold: '金额保持'`、`settlement_average: '结算平均'`。
- method 插槽（272-276）标签文本改为：`{{ methodLabel(record.forecast_method) }}{{ record.seasonal_factor && record.seasonal_factor !== 1 ? '·同比' : '' }}`。
- unit_price 插槽（266-268）：`<span>{{ record.forecast_method === 'settlement_average' ? '—' : '¥' + record.unit_price + '/套' }}</span>`。
- `estimated_usage` 列（496-502）加 `slotName: 'usage'`（去掉 dataIndex 渲染），新增插槽：`<template #usage="{ record }">{{ record.forecast_method === 'settlement_average' ? '—' : record.estimated_usage }}</template>`。
- 卡片标签（175）：`预测消费总额` → `预测消费总额（本月）`。
- 样式：`.method-moving_average` 同色系追加 `.method-amount_average, .method-amount_hold { background: #dbeafe; color: #1e40af; }`；新增 `.method-settlement_average { background: #ede9fe; color: #5b21b6; }`。
- 设备拆解图按 `device_type` 聚合，"结算" 自动成独立扇区，无需改图表代码。

### 步骤 6：测试

**重写 `backend/tests/test_analytics_service.py` `TestForecastConsumption`**（mock 风格沿用 `make_mock_execute_result` / `analytics_service` fixture；`_get_latest_usage_month` 继续 patch 为 `date(2026, 7, 1)`；`_usage_row` helper 追加 `cost` 属性）。mock execute 序列固定 6 项：① 单价（空表回退默认）② 查询 A ③ 查询 C ④ D-Invoice ⑤ D-Vr ⑥ 查询 B。用例：

1. **金额加权**：客户 1×L 三月 cost 1000/2000/3000（orders 随意）→ `forecast_amount == 2333.33`、`method == "amount_average"`、`estimated_usage == round(2333.33/14.5) == 161`、`seasonal_factor == 1.0`。
2. **缺金额走单价**：cost 全 0、orders 100/200/300 → `method == "moving_average"`、`forecast_amount == 3378.5`（233×14.5）。
3. **单月金额保持**：仅 2026-07 cost 1000 → `amount_hold`、1000.0。
4. **休眠**：查询 B 含 is_active=False 客户、A 无其月行 → 行保留、0.0、`dormant`。
5. **结算兜底**：查询 B 无该客户；D-Invoice 返回 `(cid=9, period_start=2026-07-01 CST, period_end=2026-07-31 CST, net=900)`、D-Vr 空 → 行 `device_type == "结算"`、`forecast_amount == 900.0`、`method == "settlement_average"`、`estimated_usage == 0`、`is_active True`。
6. **同比季节因子**：`freeze_time("2026-08-15 04:00:00")`（CST 2026-08，anchor=2026-07）；查询 C 给客户 1 满 12 个月（2025-08..2026-07）cost：2025-08=1500、其余 11 月=1000 → avg=1041.67，目标月 2026-08 的去年同月=2025-08 → `seasonal_factor == 1.44`；A 近 3 月 cost 均 1000 → base 1000 → `forecast_amount == 1440.0`。
7. **截断（金额中位数）**：某客户 L 月金额 [10000]，其余客户 L 月金额 [100, 200] → cap=600 → `forecast_amount == 600.0`、`trimmed`。
8. **冷启动金额桶**：活跃客户 3 的 L 设备窗口零用量，其他 C1 客户 L 月金额 [100, 200] → `forecast_amount == 150.0`、`cold_start`。
9. **无数据**：anchor patch None、6 项 mock 全空 → `[]`。
10. **不截断明细**：15 客户行 + `forecast_months=3` → 15 行。

**`TestGetForecastTrend` 调整**：patch 对象从 `_estimate_future_consumption` 改为 `_forecast_month_totals`（AsyncMock 返回 `{(y,m): 值}` dict，按用例月份序列构造）；既有跨年/forecast_until/过去月断言保留，新增一例：mock 返回当月 85874.0、次月 90000.0 → 趋势两月 forecast 不同（逐月生效）。

**扩展 `backend/tests/integration/test_forecast_api.py`**（真实 PG，造数模板沿用现有 fixture）：
- 现有 3 客户改造：A 的 L 设备三月行写 `total_cost = orders×10`（1000/2000/3000），当前月 999 单行 cost 9990（仍被排除）→ 断言 A `forecast_amount == 2333.33`、`amount_average`；B 的 N 设备 50 单 **cost=0** → `historical_hold`、`50×30 == 1500.0`；C 休眠不变。
- 新增客户 D（纯结算）：INSERT `invoices` 一行（`customer_id=D, invoice_no='TEST-FC-D', period_start/end=基线月 CST 起止, total_amount=1000, discount_amount=100, status='completed'`，其余必填列照表定义补默认）→ 断言 D 行 `device_type == "结算"`、`forecast_amount == 900.0`、`settlement_average`；`summary.active_customer_count == 3`（A/B/D）、`total_customer_count == 4`。
- 新增同比用例（独立 test）：客户 E 造 12 个月 L 行（anchor-11..anchor，cost 1500/其余 1000，orders 100）→ `seasonal_factor == 1.44`、`forecast_amount == 1440.0`；`forecast-trend?forecast_months=2` 中断言当月与次月 forecast 不相等。
- teardown 追加 `DELETE FROM invoices WHERE customer_id IN (...)`。

## Critical files & anchors

- `backend/app/services/analytics.py:1654-1854` — 引擎主体重构区（forecast_consumption → _build_forecast_models + 薄包装）；行号为当前快照，编辑前重读。
- `backend/app/services/analytics.py:2174-2183, 2002, 2036` — `_estimate_future_consumption` 替换与趋势两处接线。
- `frontend/src/views/analytics/Forecast.vue:175, 266-276, 496-502, 547-556` — 卡片/插槽/列/标签四处分散改动。
- `backend/tests/test_analytics_service.py` `TestForecastConsumption` / `TestGetForecastTrend` — 整体重写；`make_mock_execute_result` 复用。
- `backend/tests/integration/test_forecast_api.py` — 造数与断言扩展（含 invoices 清理）。

## Verification

1. 后端单测（步骤 1-4、6 完成后）：`cd backend && .venv/bin/python -m pytest tests/test_analytics_service.py -k "Forecast or forecast" -x -q`。预期全绿，含 2333.33 金额加权、900 结算兜底、1.44 同比因子、600 金额截断。
2. 集成测试（本地 test PG `customer_platform_test`，先 `pg_isready -h localhost -p 5432`）：`cd backend && .venv/bin/python -m pytest tests/integration/test_forecast_api.py -x -q`。新行为主证据：真实 SQL 下 A=2333.33（金额路径）、B=1500（单价兜底）、D=900（结算兜底）、active 3/total 4、E 同比 1440、趋势逐月差异。
3. 前端静态检查：`cd frontend && npm run type-check && npm run lint`（0 error，既有 warning 不处理）。
4. 浏览器冒烟：重建一次性脚本 `backend/scripts/seed_forecast_demo.py`（同步引擎模式照 `scripts/backfill_customer_balances.py:1-45`，`settings.database_url.replace("+asyncpg","")`；客户名 `DEMO_` 前缀；按集成测试同样造 A/B/C/D/E 五客户含 invoices；`--clean` 分支按前缀删消费/结算/客户）。`cd backend && .venv/bin/python scripts/seed_forecast_demo.py` 后起前后端 dev，浏览器验证：卡片「预测消费总额（本月）」数值 = 明细活跃行之和；明细出现「金额平均」「结算平均」标签、D 行单价/用量列显示「—」、E 行标签带「·同比」后缀；趋势图未来月柱高随季节因子变化（E 存在时当月≠次月）。验证后 `--clean`、删脚本、停 dev 服务。
5. 回归：`cd backend && .venv/bin/python -m pytest tests/test_cache.py tests/unit/test_timezone_fixes.py -q`（缓存 TTL 快照与 CST 口径不受影响）。

## Assumptions & contingencies

- **结算口径**：`status in ('customer_confirmed','completed')` 的净额（客户已确认即代表真实消费，扣款失败不影响消费事实）；若用户只要已完成扣款，把状态列表改为 `['completed']` 一处即可。
- **同比门槛**：客户须有整 12 个月 cost>0 才启用季节因子（不足则因子 1，预测退化为加权平均）——当前数据只有几个月时同比自动不生效，属预期而非缺陷；clamp [0.5, 2.0] 防单月异常放大。
- **明细/汇总口径 = 当前 CST 月整月预测**（含该月季节因子）；趋势未来各月逐月计算。若用户希望明细展示「未来月均」而非当月，把步骤 2 的 `tidx` 改为 anchor+1 的月索引即可，其余不变。
- **结算兜底只覆盖从无消费记录的客户**（有消费但缺金额的客户走单价参数兜底，符合用户「预测参数或结算金额」的优先顺序）；跨月结算单按 period 月数摊薄到月。
- 若本地 test PG 未运行：如实报告集成验证缺失，单测 + type-check + 浏览器冒烟（dev 库）仍构成最小验证闭环。
- 若 dev 库 `forecast_unit_prices` 表缺失：`get_unit_prices` 已有回退（analytics.py:2187-2191），不影响验证。
