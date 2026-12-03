# 客户管理列表增加「是否对账」筛选（PRD）

## 背景

客户表已有 `require_reconciliation`（是否对账，Boolean，可空，默认 false），详情页/新增/编辑/批量编辑、
导入导出、结算提交分流均已使用该字段；但客户管理列表页的筛选条（`CustomerFilters`）没有对应筛选项，
运营无法按「是否对账」圈定客户。

该字段的业务语义是 **NULL 视为「否」**（`backend/app/services/billing.py` 按真值分流，
模型注释明确「NULL/False=否」），因此筛选「否」必须把历史 NULL 数据一并纳入，
否则用户会看到「列表中明明显示『否』，筛『否』却筛不出来」。

## 需求

| # | 需求 |
|---|---|
| 1 | 客户管理列表筛选条「更多」区域新增「是否对账」下拉（是/否/全部），交互与「是否结算」「是否停用」等布尔筛选一致 |
| 2 | `GET /api/v1/customers` 支持 `require_reconciliation=true/false`：`true` 仅匹配真值；`false` 匹配 `false` 与 `NULL` |
| 3 | `GET /api/v1/customers/export` 支持同一参数，保证「先筛选后导出」与列表结果同源 |
| 4 | 前端筛选状态纳入重置（`handleReset` 后不再携带该参数）、列表请求与导出请求参数 |
| 5 | 列表接口响应无需新增字段（`require_reconciliation` 已在列表序列化中） |

## 约束

- 不新增数据库列/迁移；`require_reconciliation` 字段已存在。
- 筛选语义与结算提交分流口径一致：NULL 与 false 均视为「否」。
- 不修改表格列、新增/编辑表单、详情页、KPI 卡片口径。
- 沿用现有 `FilterDropdown` + `BOOLEAN_FILTER_OPTIONS` 约定，不引入第二套布尔筛选实现。

## 验收标准

1. 列表筛「是」只返回 `require_reconciliation=true` 的客户；筛「否」返回 `false` 与 `NULL` 的客户。
2. 「是否对账」可与其他筛选（关键字、账号类型、行业、重点客户等）组合，结果取交集。
3. 应用该筛选后点击导出，导出文件行数与列表筛选结果一致（含 NULL 归入「否」）。
4. 点击「重置」后列表请求不再携带 `require_reconciliation`，恢复全量。
5. 缓存键随筛选变化（不同取值不命中同一缓存）。
6. 后端单元测试覆盖 `true`/`false` 两个 SQL 分支（`false` 分支断言包含 `IS NULL`）；
   集成测试覆盖列表与导出的 `NULL` 归属；前端测试断言请求参数拼装正确。
7. `ruff check`、`pytest`（相关用例）、`pnpm type-check`、前端相关单测通过。

## 非目标

- 不在客户表格新增「是否对账」列。
- 不改变 KPI 顶部统计的筛选维度（现状只按账号类型/行业/可见范围统计）。
- 不修改结算/审批流程中对 `require_reconciliation` 的既有判定。
