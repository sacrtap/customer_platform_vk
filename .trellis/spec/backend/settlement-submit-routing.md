# Settlement Submit Routing（结算单提交审批分流契约）

> 覆盖 `draft` 提交时如何决定进入 `pending_ops` / `pending_sales` / `pending_discount_approval` / `pending_customer`，以及「是否对账」（`customers.require_reconciliation`）与两个经理字段（`manager_id` / `sales_manager_id`）的联动边界。
> 关联：[Settlement Approval Assignee](./settlement-approval-assignee.md)（当前审批人解析）、[Analytics Dashboard](./analytics-dashboard.md)（状态机与待办口径）、[Database Guidelines](./database-guidelines.md)（迁移与回填）。

## Scenario: settlement-submit-routing

### 1. Scope / Trigger
- 触发：「提交结算单后为什么跳过运营/销售确认」「单张提交与批量提交结果不同」「迁移后所有单都不走经理确认」三类问题。
- 影响层：`services/billing.py`（`submit_invoice` / `batch_submit` / `_route_to_approval_or_customer` / `_discount_reject_revert_status`）、`services/customers.py`（开对账校验）、Alembic 迁移、前端客户表单与提交弹窗。

### 2. Signatures
- `InvoiceService.submit_invoice(invoice_id: int, approver_id: int) -> Tuple[bool, str]` — 单张提交。
- `InvoiceService.batch_submit(invoice_ids: list[int], approver_id: int, scope_user_id: int | None) -> dict` — 批量提交，逐条状态流转、单事务。
- `InvoiceService._route_to_approval_or_customer(invoice) -> None` — 「客户确认前分流」：`discount_amount != 0` → `pending_discount_approval`，否则 → `pending_customer`。
- `Customer.require_reconciliation: bool | None` — 是否对账（NULL 视为否）。
- `Customer.manager_id` / `Customer.sales_manager_id` — 运营经理 / 销售（商务）经理，实时读取，不落结算单快照。

### 3. Contracts
- **分流规则必须只有一份实现。** 单张提交与批量提交必须复用同一个纯函数（入参：客户 + 结算单），禁止各写一套 `if manager / elif sales / else`。当前是两套，见「已知缺陷」。
- **当前已实现的单张提交规则（2026-12-02 现状）**：
  - `require_reconciliation is True`：`manager_id` 有值 → `pending_ops`；否则 `sales_manager_id` 有值 → `pending_sales`；两者皆无 → 客户确认前分流。
  - `require_reconciliation` 为 `False`/`NULL`：**无条件**走客户确认前分流（跳过运营与销售两个确认节点）。
- **当前已实现的批量提交规则（2026-12-02 现状）**：**不读取 `require_reconciliation`**，固定按经理配置分流——`manager_id` → `pending_ops`；否则 `sales_manager_id` → `pending_sales`；否则客户确认前分流。
- **客户保存校验**：`require_reconciliation is True` 时 `manager_id` 与 `sales_manager_id` 均必须非空（`services/customers.py` 的 create/update，校验必须先于字段赋值）。因此「有销售、无运营」的客户无法开启对账；`submit_invoice` 中「开对账 + 无运营 + 有销售 → pending_sales」分支对新数据**不可达**。
- **迁移回填**：`335fb6b0948d_add_require_reconciliation_drop_auto_` 以 `server_default=false` 新增列且未回填，历史客户全部为「否」。该迁移的显式设计是「所有客户默认否」，但代价是上线后所有存量客户的结算单都跳过经理确认。
- **跳过的节点不产生确认记录**：`ops_confirmed_by` / `sales_confirmed_by` / `*_at` 仅在真实确认时写入；列表/详情必须据此判断「未经过该节点」，不得把跳过当作已完成。
- **前端提示**：提交弹窗（`SubmitModal.vue`）当前只提示减免字段，不展示「本单将进入哪些确认节点」。分流规则变化时必须同步提示，避免用户只能从状态推断。

### 4. Validation & Error Matrix
| 条件 | 当前行为 | 期望契约（待决策） |
|---|---|---|
| `require_reconciliation=True` + 有运营 + 有销售 | `pending_ops` → `pending_sales` | 不变 |
| `require_reconciliation=True` + 无运营 + 有销售 | 正常数据不可达（保存时已拦截）；历史/直改库数据 → `pending_sales` | 应能表达「仅销售确认」 |
| `require_reconciliation=True` + 有运营 + 无销售 | 正常数据不可达；历史数据 → `pending_ops` 后由 `confirm_ops` 直接转客户确认 | 可接受 |
| `require_reconciliation=False/NULL` + 有运营/有销售 | **直接客户确认，两个节点全跳过** | 争议点：不应把「是否对账」当作「是否走审批流」的硬开关 |
| 单张提交 vs 批量提交（同一客户） | **结果可能不同**（批量读经理、单张读对账开关） | 必须一致 |
| 有减免 | 客户确认前 → `pending_discount_approval` | 不变（两条入口都要走同一分流函数） |

### 5. Diagnosis Recipe（先查数据，再读代码）
```sql
-- 1) 客户的分流输入
SELECT id, name, manager_id, sales_manager_id, require_reconciliation
FROM customers WHERE name = '<客户名>' AND deleted_at IS NULL;

-- 2) 该单是否真的没有确认记录（跳过 ≠ 已确认）
SELECT id, invoice_no, status, approver_id, ops_confirmed_by, sales_confirmed_by
FROM invoices WHERE customer_id = <id> ORDER BY id DESC LIMIT 10;

-- 3) 全量影响面：迁移后有多少单没有经理确认
SELECT count(*) AS total,
       count(*) FILTER (WHERE ops_confirmed_by IS NOT NULL) AS ops_confirmed,
       count(*) FILTER (WHERE sales_confirmed_by IS NOT NULL) AS sales_confirmed
FROM invoices WHERE created_at >= '<迁移上线日期>';
```
2026-12-02 实证：客户「哈尔滨舜嘉地产」（`id=27582`）`manager_id=NULL`、`sales_manager_id=48`、`require_reconciliation=false`；提交后直接 `pending_customer`。全库 1282 个客户 `require_reconciliation` 均为 false；迁移后 294 张结算单的 `ops_confirmed_by` / `sales_confirmed_by` 全为空。

### 6. Good/Base/Bad Cases
- Good：单张与批量共用 `_route_on_submit(customer, invoice)`；每个节点是否进入只由「该客户是否配置了对应负责人 / 是否有显式业务开关」决定，且开关语义在 spec、客户表单帮助文案、提交弹窗三处一致。
- Base：客户未配置任何经理 → 直接客户确认，符合预期。
- Bad：用 `require_reconciliation` 同时控制运营与销售两个节点 → 无法表达「仅销售确认」；`batch_submit` 另写一套分流 → 同一单因入口不同走向不同；迁移默认 false 且不回填 → 上线即静默绕过全部经理确认。

### 7. Tests Required
- 参数化测试：同一客户配置分别走 `submit_invoice` 与 `batch_submit`，断言目标状态一致（覆盖 有/无 运营、有/无 销售、有/无 对账 的组合）。
- 「有销售、无运营」客户提交 → `pending_sales`（若采纳按负责人分流）。
- 有减免 → `pending_discount_approval`；无减免 → `pending_customer`（两个入口都断言）。
- 迁移/回填：存量客户升级后的 `require_reconciliation` 期望值有明确断言。
- 前端：提交弹窗展示本单将进入的确认节点（或至少展示「跳过 X 确认」）。

### 8. Wrong vs Correct
```python
# Wrong：两个入口各写一套分流（当前）
# submit_invoice: require_reconciliation 非 True → 直接客户确认
# batch_submit:   忽略 require_reconciliation，按经理配置分流
if customer.require_reconciliation is True:
    ...
else:
    self._route_to_approval_or_customer(invoice)

# Correct：单一纯函数 + 入口只负责取客户
def _route_on_submit(customer, invoice) -> str:
    if customer.manager_id:
        return "pending_ops"
    if customer.sales_manager_id:
        return "pending_sales"
    return "pending_discount_approval" if invoice.discount_amount else "pending_customer"

# submit_invoice 与 batch_submit 都调用 _route_on_submit
```

> 待决策（2026-12-02）：`require_reconciliation` 是否继续作为审批流的硬开关。若保留「对账」业务语义，建议它只约束运营确认，不连带跳过销售确认；同时移除「开对账必须同时有运营与销售」的双非空校验，或改为按实际启用节点校验。
