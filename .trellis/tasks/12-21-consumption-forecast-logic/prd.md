# 预测消费逻辑优化 — PRD

## 背景

「预测消费」页（`frontend/src/views/analytics/Forecast.vue`）当前预测逻辑存在结构性缺陷：

- 覆盖客户卡片恒显示 `N/N`（活跃数 == 总数），11/11 是截断后 12 行去重 11 个客户的巧合；
- 明细列表被 `forecast_months` 截断（默认 12 行），汇总总额同步失真；
- 基线用「最新数据月」而非完整月，冷启动用日均当月均，离群截断用 3×日均切月总量（几乎全部误标「截断修正」且金额被压低）；
- 预测月数参数不控制趋势范围（24 个月选项永远无效），过去无数据月被画成未来预测值；
- 「本月实盘」在未选月份时实为年初至今累计。

## 需求（用户可验收行为）

1. **预测算法**：以最近 3 个完整 CST 月的用量做加权移动平均（越近权重越高），仅 1 个月数据时退化为保持，无窗口用量但客户活跃时按同设备类型×消费等级的月均冷启动；离群按 3×同设备月总量中位数截断。
2. **覆盖客户卡片**：分子 = 活跃客户数（窗口内有用量），分母 = 明细中出现的客户数（含休眠）；两者可不同，且不再出现恒等。
3. **明细列表**：不再被 `forecast_months` 截断；休眠客户（3 个月窗口无用量）以预报金额 0、状态「已休眠」保留在明细中；方法列新增「移动平均」「休眠」两种标注。
4. **趋势图**：预测月数 N 表示从当前 CST 月起的 N 个预测月，允许跨年（N=24 时图表出现跨年月份；跨年时 x 轴标签带年份）；过去月一律视为实盘（无数据为 0，不画未来预测值），当月为部分实盘 + 整月预测柱。
5. **本月实盘卡片**：未选月份时显示当前 CST 月实盘；环比与上一自然月比较。
6. **列表行 key**：同客户多设备行不再 key 重复（前端合成 `row_id`）。
7. **接口与前端类型**：`forecast_method` 扩展 `moving_average` / `dormant`；其余响应字段不变（向后兼容）。

## 非目标

- 不做回归/季节/同比模型（数据不足 12 个月，就绪度横幅仍按 12 个月目标积累）。
- 不改变单价矩阵来源与配置接口；不引入 `total_cost` 校准（历史约定：开发环境不可信）。
- 不改数据同步、权限模型、缓存 TTL。

## 验收标准

1. `cd backend && .venv/bin/python -m pytest tests/test_analytics_service.py -k "Forecast or forecast" -q` 全绿，覆盖：加权值 233（100/200/300 → 3:2:1）、单月保持、休眠行 0 元、月均冷启动 150、中位数截断 600、`forecast_months` 不截断明细、汇总 active/total 分别为 2/3、趋势过去/当月/未来判定与 24 月跨年序列。
2. `cd backend && .venv/bin/python -m pytest tests/integration/test_forecast_api.py -q` 全绿（真实 PG）：active=2 / total=3、A 估算 233（当前进行中月的 999 单不参与）、C 休眠 0 元、24 月趋势末项 = 当前 CST 月 +23。
3. `cd frontend && npm run type-check && npm run lint` 通过（lint 0 error）。
4. 浏览器冒烟：覆盖客户卡片显示 `2/3`；明细出现「已休眠」与「移动平均」标签；预测月数 24 时趋势图出现带年份的跨年标签。
5. 回归：`tests/unit/services/test_analytics_service.py`、`tests/unit/test_timezone_fixes.py` 全绿；`tests/test_cache.py` 中 `analytics_prediction_forecast` TTL 用例不受影响。

## 约束

- 服务端强制数据可见性（`mine_user_id`）必须保留在全部查询中。
- 时间口径：`consumption_date` 为「CST 日期的 UTC 起点」，月桶与窗口必须 CST 化。
- 只读接口，不新增数据库事务；不新增表结构变更。
