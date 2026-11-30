# Settlement Approval Assignee（结算单「当前审批人」解析契约）

> 覆盖结算单管理（`invoices`）与 VR 编辑费用结算（`vr_settlements`）的审批人绑定口径、展示口径与节点卡死预警。
> 关联：[Invoice Detail Consistency](./invoice-consistency.md)、[Permission Model](./permission-model.md)、[Billing Balance Stats](./billing-balance-stats.md)。

## Scenario: settlement-pending-approver

### 1. Scope / Trigger
- 触发：「列表/详情看不到当前该谁审批」「变更客户销售后审批人是否跟着变」「单据卡在某节点无人能确认」三类问题的契约。
- 影响层：services（`approval_assignee`）、routes（`billing/vr_settlements`、`billing/invoices`）、前端（`VrSettlements.vue`、`Invoices.vue`、两个详情抽屉）。

### 2. Signatures
- `services/approval_assignee.ApprovalNodeRule(label, assignee_type, permission, missing_warning=None)`
  - `assignee_type`: `customer_ops`（客户运营经理）/ `customer_sales`（客户销售经理）/ `permission_role`（角色权限节点，无指定人）/ `none`。
- `collect_assignee_ids(records, rules) -> set[int]` — 批量收集负责人 ID（列表 N+1 防线）。
- `build_pending_approvers(records, rules, terminal_labels, permissions_map, names) -> dict[record_id, payload]` — 纯函数组装。
- `load_permissions_map(db, user_ids) -> dict[int, set[str]]` — 一次 JOIN 查权限码，**不读权限缓存**（展示需反映最新授权）。
- `resolve_user_names(db, user_ids) -> dict[int, str]` — 真实姓名优先，回退用户名。
- API 字段：`pending_approver: {node, label, assignee_type, user_id, user_name, has_permission, warning}`，列表与详情都返回。
- 前端类型单一来源：`frontend/src/api/billing.ts` 的 `PendingApprover`，`api/vrSettlement.ts` re-export，禁止两份定义。

### 3. Contracts
- **审批人不落快照**：`invoices` / `vr_settlements` 表无 `manager_id` / `sales_manager_id` 列；只有 `ops_confirmed_by` / `sales_confirmed_by` 等「谁已确认」审计列。每次请求按 `customer.manager_id` / `customer.sales_manager_id` 实时解析 → 客户换人后刷新即换审批人，旧负责人立即失去操作按钮。
- 节点映射（普通结算单）：`pending_ops → customer_ops(billing:ops_approve)`；`pending_sales → customer_sales(billing:sales_approve)`；`pending_discount_approval → permission_role(billing:discount_approve)`；`pending_customer`/`customer_confirmed → customer_sales(billing:confirm)`（展示口径）。
- 节点映射（VR）：`pending_cs_supervisor → permission_role(vr_settlement:cs_approve)`；`pending_sales`/`pending_customer`/`customer_confirmed → customer_sales`；`pending_discount_approval → permission_role(billing:discount_approve)`。
- **客户确认节点的口径差异必须显式区分**：
  - VR：`confirm_customer` 校验客户当前销售 → 缺销售 = 节点真正卡死（默认 warning「无法流转」）。
  - 普通结算单：`confirm_invoice` 只要求 `billing:confirm` + 客户负责人之一（`_ensure_invoice_scope` 放行 `customers:view_all`）→ 展示仍对齐销售姓名，但缺销售时用中性 `missing_warning`（「将由运营负责人或管理员确认」），**不得**套用「无法流转」。
- **已完成的确认不可回溯**：换人后历史 `*_confirmed_by` 保留为审计事实；回退（rollback）到上一步时，可操作者按客户**当前**负责人判定，与确认同口径。
- 前端：列表列 `pending_approver`（132px，ellipsis+tooltip）；`warning` 非空 → 红字 + `!` 红点，`title` 显示原因；详情步骤条 pending 节点显示「待XXX确认」，已确认显示确认人，`warning` 用 `a-alert type="warning"`。
- 角色权限节点（减免审批/客服主管审批）不指定个人、不做个体权限告警（是否流转取决于是否存在持该权限的账号，属组织配置问题）。

### 4. Validation & Error Matrix
| 条件 | 展示结果 |
|---|---|
| 客户已指定负责人且具备节点权限 | `user_name` + `has_permission=true`，无 warning |
| 客户已指定负责人但缺节点权限 | 仍显示负责人姓名 + `has_permission=false` + warning「缺少 xxx 权限，节点可能无法流转」 |
| 客户未指定运营/销售（普通结算单开启对账时保存已拦截，仍可能被历史数据/直接改库触发） | `user_id=null` + warning「未指定…，节点无法流转」 |
| 普通结算单 `pending_customer` 且未指定销售 | 中性 warning（运营/管理员可确认），非「无法流转」 |
| 角色权限节点 | `assignee_type=permission_role`，`user_id=null`，`has_permission=null`，无 warning |
| 终态/草稿 | `assignee_type=none`，label 取 `待提交/已完成/已取消` |

### 5. Good/Base/Bad Cases
- Good：客户 A 的销售由张三换成李四后，`pending_sales` 单据刷新列表即显示李四，张三的「销售确认」按钮立刻变灰；李四若无 `billing:sales_approve` 则列上出现红点提示。
- Base：新员工接替后未配权限 → 单据流转前即可在列表发现，不必等到有人反馈「点不了」。
- Bad：把 `sales_manager_id` 快照进 `invoices` 表当审批人 → 换人后单据永久指向离职员工；详情只展示 `sales_confirmed_name` → 未确认节点空白，管理员无法判断卡在谁手上；两个模块各写一份规则表 → 一处改权限码另一处漏改。

### 6. Tests Required
- 单测：`backend/tests/unit/test_invoice_pending_approver.py`、`test_vr_pending_approver.py`（换人即时生效、缺权限告警、未指定负责人、角色节点、终态）。
- 集成：列表/详情端点返回 `pending_approver`；清空负责人后同一张单的审批人即时变化。
- 前端：`npm run type-check` + `npx vitest run src/views/billing`。

### 7. Wrong vs Correct
- Wrong：`invoice.customer.sales_manager_id` 在生成结算单时复制到业务表 → 换人不生效。
- Correct：只在查询时 JOIN `customers` 取当前负责人，规则表与权限码集中在 `approval_assignee`。

```python
# Wrong：快照
invoice.sales_manager_id = customer.sales_manager_id

# Correct：实时解析（列表/详情同源）
pending_approvers = await _build_pending_approvers(db, invoices, customer_manager_names)
```
