# Settlement Submit Routing（结算单提交审批分流契约）

> 覆盖 `draft` 提交时如何决定进入 `pending_ops` / `pending_sales` / `pending_discount_approval` / `pending_customer`，以及「是否对账」（`customers.require_reconciliation`）与两个经理字段（`manager_id` / `sales_manager_id`）的联动边界。
> 关联：[Settlement Approval Assignee](./settlement-approval-assignee.md)（当前审批人解析）、[Analytics Dashboard](./analytics-dashboard.md)（状态机与待办口径）、[Database Guidelines](./database-guidelines.md)（迁移与回填）。

## Scenario: settlement-submit-routing

### 1. Scope / Trigger
- 触发：「提交结算单后为什么跳过运营/销售确认」「单张提交与批量提交结果不同」「迁移后所有单都不走经理确认」三类问题。
- 影响层：`services/billing.py`（`submit_invoice` / `batch_submit` / `_route_on_submit` / `_route_to_approval_or_customer` / `_discount_reject_revert_status`）、`services/customers.py`（开对账校验）、Alembic 迁移、前端客户表单与提交弹窗。

### 2. Signatures
- `InvoiceService.submit_invoice(invoice_id: int, approver_id: int) -> Tuple[bool, str]` — 单张提交。
- `InvoiceService.batch_submit(invoice_ids: list[int], approver_id: int, scope_user_id: int | None) -> dict` — 批量提交，逐条状态流转、单事务。
- `InvoiceService._route_on_submit(invoice, customer) -> None` — **提交分流唯一实现**（2026-12-02 抽取），单张与批量共用。
- `InvoiceService._route_to_approval_or_customer(invoice) -> None` — 「客户确认前分流」：`discount_amount != 0` → `pending_discount_approval`，否则 → `pending_customer`。
- `Customer.require_reconciliation: bool | None` — 是否对账（NULL 视为否）。
- `Customer.manager_id` / `Customer.sales_manager_id` — 运营经理 / 销售（商务）经理，实时读取，不落结算单快照。
- API：结算单列表与详情响应新增 `customer_require_reconciliation`（前端提交弹窗据此展示审批路径）。

### 3. Contracts
- **设计决策（2026-12-02 用户确认）**：`require_reconciliation` 是**审批链的显式硬开关**，不是「仅用于对账」的业务标记。
  - `True`：有运营 → `pending_ops`；无运营有销售 → `pending_sales`；两者皆无 → 客户确认前分流。
  - `False`/`NULL`：**无条件**跳过运营与销售两个确认节点，直接客户确认前分流。
  - 不要因为客户配置了销售经理就自动恢复销售确认；要恢复必须显式开启对账。
- **分流规则只有一份实现**：`_route_on_submit`。`submit_invoice` 与 `batch_submit` 都只负责取客户，然后调用它。禁止在任何入口再写 `if manager / elif sales / else`。
- **客户保存校验**：`require_reconciliation is True` 时 `manager_id` 与 `sales_manager_id` 均必须非空（`services/customers.py` 的 create/update，校验必须先于字段赋值）。
  - 因此「有销售、无运营」的客户若开启对账，`_route_on_submit` 会走 `pending_sales`（合法路径）。
  - 「仅销售确认、运营确实不需要」与「不对账、全跳」目前只能二选一；若业务需要独立的「仅销售确认」，必须新增开关，不能改现有开关语义。
- **迁移回填**：`335fb6b0948d_add_require_reconciliation_drop_auto_` 以 `server_default=false` 新增列且**有意不回填**——所有历史客户默认「否」，上线后其结算单提交即跳过经理确认。这是当时批准的设计，不是数据缺陷；但必须在发布说明中明确告知。
- **跳过的节点不产生确认记录**：`ops_confirmed_by` / `sales_confirmed_by` / `*_at` 仅在真实确认时写入；列表/详情必须据此判断「未经过该节点」，不得把跳过当作已完成。
- **前端提示**：提交弹窗（`SubmitModal.vue`）按与后端相同的口径展示「本单将进入哪些确认节点」或「将跳过运营/销售确认」。规则变化时必须同步该文案。

### 4. Validation & Error Matrix
| 条件 | 当前行为 | 是否符合设计 |
|---|---|---|
| `require_reconciliation=True` + 有运营 + 有销售 | `pending_ops` → `pending_sales` | 是 |
| `require_reconciliation=True` + 无运营 + 有销售 | `pending_sales`（保存时允许该组合，校验只要求双非空；历史数据亦可） | 是 |
| `require_reconciliation=True` + 有运营 + 无销售 | `pending_ops`；`confirm_ops` 后直接客户确认 | 是 |
| `require_reconciliation=False/NULL` + 有运营/有销售 | **直接客户确认，两个节点全跳过** | 是（硬开关语义） |
| 单张提交 vs 批量提交（同一客户） | 走同一 `_route_on_submit`，结果一致（2026-12-02 修复前不一致） | 是 |
| 有减免 | 客户确认前 → `pending_discount_approval` | 是（两条入口都经同一分流函数） |
| 客户不存在 | `_route_on_submit` 按「不对账」处理 → 客户确认前分流 | 是（防御） |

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
2026-12-02 实证：客户「哈尔滨舜嘉地产」（`id=27582`）`manager_id=NULL`、`sales_manager_id=48`、`require_reconciliation=false`；提交后直接 `pending_customer`。全库 1282 个客户 `require_reconciliation` 均为 false；迁移后 294 张结算单的 `ops_confirmed_by` / `sales_confirmed_by` 全为空——均为硬开关的设计结果。

### 6. Good/Base/Bad Cases
- Good：单张与批量共用 `_route_on_submit`；提交弹窗在提交前就告诉用户「将跳过哪些确认」。
- Base：客户未配置任何经理 → 直接客户确认，符合预期。
- Bad：`batch_submit` 另写一套分流 → 同一单因入口不同走向不同（2026-12-02 前）；迁移默认 false 却不在发布说明中标注 → 用户误以为审批流坏了；把「跳过」渲染成「已完成」→ 审计轨迹失真。

### 7. Tests Required
- 入口对拍：同一客户配置分别走 `submit_invoice` 与 `batch_submit`，断言目标状态一致（覆盖 有/无 运营、有/无 销售、有/无 对账 的组合）。
- `batch_submit` 三个关键分支：不对账（有经理也跳过）、对账+有运营、对账+仅销售。
- 有减免 → `pending_discount_approval`；无减免 → `pending_customer`（两个入口都断言）。
- 前端：`npm run type-check` + `npx vitest run src/views/billing`（提交弹窗文案与审批路径）。

### 8. Wrong vs Correct
```python
# Wrong：两个入口各写一套分流（2026-12-02 已修复）
# submit_invoice: require_reconciliation 非 True → 直接客户确认
# batch_submit:   忽略 require_reconciliation，按经理配置分流

# Correct：单一实现 + 入口只负责取客户
def _route_on_submit(self, invoice, customer) -> None:
    if customer is not None and customer.require_reconciliation is True:
        if customer.manager_id:
            invoice.status = "pending_ops"
            return
        if customer.sales_manager_id:
            invoice.status = "pending_sales"
            return
    self._route_to_approval_or_customer(invoice)
```

```typescript
// Correct：前端提示与后端同口径（SubmitModal.vue）
if (inv.customer_require_reconciliation !== true) {
  return `该客户未开启对账，提交后将跳过运营/销售确认，直接进入${tail}`
}
```

> 已落地（2026-12-02）：抽取 `_route_on_submit`，`submit_invoice` / `batch_submit` 统一调用；新增批量一致性测试；列表/详情返回 `customer_require_reconciliation`；提交弹窗展示审批路径。
