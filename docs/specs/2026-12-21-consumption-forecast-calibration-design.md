> 归档来源：根目录 `FORECAST_CALIBRATION_PLAN.md`（2026-12-21 移入归档，原件已删除）

**创建日期**: 2026-12-21
**状态**: 已实现（v3；F1/F2/F3 均生效，F4 明确不实现）
**相关模块**: 客户分析-预测消费（`backend/app/services/analytics.py`）

> **核实说明**（2026-12-21 对照实现核实）：F1 正式账号宇宙、F2 真实不削顶/估算 3×P95、F3 当月地板均在代码中且验收通过（dev 12 月预测 ≈75.4 万且 ≥ MTD）；后续 v4 仅调整季节口径，不改变这三条规则。
> 现行权威口径：`.trellis/spec/backend/analytics-forecast.md`。

# 预测消费口径校准方案（v3）

> 目标：修复「12 月整月预测 36.6 万 ≪ 实测月均 ~75 万」的系统性低估。
> 本文档为**核查后的定稿**，取代上一轮口头建议 A/B/C/D 中被修正的部分。
> 关联：`2026-12-21-consumption-forecast-amount-design.md`（v2 金额优先引擎，已实现）、`.trellis/spec/backend/analytics-forecast.md`。

## 1. 问题与核查结论（dev 库实测，2026-12-21）

| 口径 | 金额 |
|---|---|
| 9–11 月实测月均 | ≈ 750,378 |
| v2 引擎原始加权（含「订单×单价」补齐） | 1,218,101 |
| 其中客户 939 一家虚增 | 452,533 |
| 剔除「全程无真实金额」对 | 753,057 |
| v2 套 3×中位数截断后 | 258,270（含虚增）/ 425,208（真实口径） |
| v2 最终输出 | 365,902 |
| **v3 规则模拟（本文方案）** | **753,946** ✅ |

三个独立缺陷，按贡献排序：

1. **非正式账号进入预测宇宙（根因，虚增 ~46 万）**
   - 客户 939 =「测试公司数据迁移」，`account_type=内部账号`，808 行 `has_pricing_rule=False`、283,229 单、`total_cost=0`；1442 = 客户测试账号。二者均无计费规则、无结算单。
   - v2 对 `total_cost=0` 的月无条件用 `order_count×单价` 补齐 → 939 单月被算成 ~46 万（全站月总额的 60%）。
   - 正式账号的零金额订单量极小（窗口内最大 32 单/3 月），补齐无害且符合用户「缺金额用预测参数」的意图。
   - **平台既有口径**：客户管理 / 余额页默认仅「正式账号」（`routes/customers.py:394` 默认值、`useBalance.ts` `DEFAULT_ACCOUNT_TYPE`）。预测页应一致。

2. **3×中位数截断砍掉真实大客户（重尾分布不适用）**
   - L 设备 331 客户中位数月金额仅 1,305 → cap 3,915；客户 13（乐有家，L 4.6–5.5 万/月）、830（上海太平洋房屋）、147（深圳中原）等稳定真实消费全被砍到 3,915，42 行损失 91.9 万。
   - 真实历史金额是**事实**不是估计，截断事实必然失真。

3. **本月整月预测低于本月已发生（自相矛盾）**
   - 12 月 MTD 467,369，整月预测却 365,902。缺少下限约束。

### 对上一轮建议的修正

- **A 修正**：原 A「仅当窗口内≥1 真实月才补齐，全程无金额走结算/冷启动/排除」会误伤 15 个正式纯估算对（用户明确要用单价补齐），且没点中根因。改为 **A′：预测宇宙排除非正式账号；正式账号保留单价补齐**。
- **B 修正**：原 B「全部行 1.5×P95」仍会削真实大客户（13/830）。改为 **B′：真实锚定行不截断；仅纯估算行（无真实月）与冷启动行截断，上限 = 3×P95(同设备真实月金额)**。
- **C 保留**：当前月预测下限 `max(模型合计, 本月已发生)`。
- **D 降级为可选**：总额/近 3 月实测均值比值越界提示，不在本次验收范围。

## 2. 最终方案（4 项改动，均在后端）

### F1 预测宇宙限定正式账号
- `_build_forecast_models` 查询 B（`analytics.py:~1860`，`pairs_subq` join `Customer`）与查询 D 结算兜底（join `Customer`）追加 `Customer.account_type == "正式账号"`。
- 复用字面量 `"正式账号"`（与 `routes/customers.py` 默认一致；后端无共享常量，不新建）。
- 影响：`summary.total_customer_count / active_customer_count` 自动只统计正式账号；覆盖客户数下降为业务真实值。

### F2 截断只作用于估算行
- 组织月金额时（`analytics.py:~1926`）区分：`real[(cid,dev)]` 仅收 `cost>0` 的月；`usage` 仍含补齐月。
- `amount_by_device / amounts_by_level`（冷启动均值与 cap 的来源）**只从真实月金额构建**，避免 939 类补齐值污染_peer 均值。
- 构建模型时（`analytics.py:~1946`）：
  - 真实锚定（`real` 含该对）→ 基准 = `usage` 加权，**不截断**，method 保持 amount_average/amount_hold/moving_average/historical_hold。
  - 纯估算（`real` 不含该对但有补齐月）→ 基准 = 加权后 `min(base, cap)`，cap = `3×P95(该设备真实月金额)`；被截断 method=trimmed。
  - 冷启动 → 同设备×等级真实月均，同样套 cap。
  - 设备无真实月时 cap 回退 `3×P95(该设备估算月金额)`（自限离群）。
- 删除现有「3×median」cap 逻辑。

### F3 当前月预测下限
- `get_forecast_summary`（`analytics.py:2082`）：当 `target == 当前 CST 月` 时 `total_forecast = max(total_forecast, actual_this_month)`。
- `get_forecast_trend`（`analytics.py:2138` 循环内）：当前月 `forecast = max(forecast, actual)`。
- 两处同规则 → summary 与趋势当月值一致。仅当前月生效，选中历史月不地板。

### F4（可选，不在验收范围）合理性提示
- summary 增加 `forecast_vs_actual_ratio`，前端越界 [0.6,1.5] 降置信度/提示。本次不实现。

## 3. 执行计划（按序）

1. **F1**：查询 B / 查询 D 加 `account_type == "正式账号"`。跑现有单测确认 mock 序列不受影响（查询 B/D 的 where 增加不影响 `.all()` mock）。
2. **F2**：重构组织月金额与 cap/冷启动来源；真实锚定不截断、估算行 3×P95 截断。更新 `TestForecastConsumption` 截断用例（原 3×median 断言改为 3×P95 且仅估算行），新增「真实大客户不被截断」用例。
3. **F3**：summary / trend 当前月地板。新增/更新 `TestGetForecastSummary`、`TestGetForecastTrend` 地板用例（模型合计 < MTD 时取 MTD）。
4. **集成**：`test_forecast_api.py` 增「内部账号被排除」用例（造一个内部账号+大订单零金额，断言不出现在 forecasts）；现有金额口径用例保持。
5. **spec 同步**：`.trellis/spec/backend/analytics-forecast.md` 更新宇宙口径、截断规则、地板规则、方法枚举不变。
6. **验证**：单测 + 集成 + `vue-tsc`/`eslint`（前端无改动则跳过）+ `ruff`；浏览器实测 admin 看 12 月预测 ≈ 75 万、覆盖客户为正式账号数、无「预测<已发生」。

## 4. 验收边界

- 改动文件：`backend/app/services/analytics.py`、`backend/tests/test_analytics_service.py`、`backend/tests/integration/test_forecast_api.py`、`.trellis/spec/backend/analytics-forecast.md`。前端不改。
- 通过标准：
  1. dev 库 12 月整月预测 ∈ [70 万, 80 万]（模拟 753,946），且 ≥ 12 月 MTD。
  2. 客户 939/1442 不在 forecasts；13/830/147 的 forecast_amount 等于其真实加权（不被截断）。
  3. `summary.total_forecast == trend 当前月 forecast`。
  4. 单测/集成全绿；ruff 通过。
- 回滚：F1/F2/F3 相互独立，可单独 revert；前端无耦合。

## 5. 风险

- 排除非正式账号是**业务可见变更**（覆盖客户数下降），与客户管理/余额默认口径一致，视为正确口径；如业务需看测试账号预测，另加开关（本次不做）。
- 3×P95 对「合法单月爆发」仍可能削顶估算行；真实行不截断已保护大客户。上线后观察 trimmed 命中列表再调系数。
- dev 库 939 为脏/测试数据，恰好验证了补齐缺少保护；生产分布需复核 P95 稳定性（小样本设备 P95≈max，cap 宽松，可接受）。
