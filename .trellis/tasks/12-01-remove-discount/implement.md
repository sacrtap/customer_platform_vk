# 执行计划：移除减免

## 顺序

1. **后端 service**
   - `billing.py`：抽常量 `_INVOICE_DISCOUNT_EDITABLE_STATUSES`；实现 `remove_discount`（状态校验、无减免校验、清空字段、审批中回退、写 0 金额历史）。
   - `vr_settlement.py`：实现 `remove_discount`（同窗口、清空、写历史）。
2. **后端路由**
   - `invoices.py`：`DELETE /invoices/<id>/discount`，`@auth_required` + `@require_permission("billing:discount_apply")` + `_ensure_invoice_scope` + `cache_service.invalidate_billing_cache()` + `create_audit_entry(action="remove_discount")` + 明细重生成。
   - `vr_settlements.py`：`DELETE /vr-settlements/<id>/discount`，`@auth_required` + `@require_permission("vr_settlement:discount_apply")` + `_ensure_settlement_scope` + 缓存失效。
   - `audit_describe.py`：ACTION_LABELS 增加 `remove_discount: "移除减免"`。
3. **后端测试**
   - `tests/unit/test_billing_service.py`：清空字段、审批中回退、pending_customer 拒绝、无减免拒绝、历史写入。
   - `tests/unit/test_vr_settlement_service.py`：清空字段、窗口外拒绝、无减免拒绝、历史写入。
4. **前端 API / composable**
   - `billing.ts` / `vrSettlement.ts` 新增 DELETE 函数。
   - `useInvoice.ts` / `useVrSettlement.ts` 新增 `doRemoveDiscount` 并导出。
5. **前端 UI**
   - 两个 DetailDrawer：`remove-discount` emit + 按钮（权限/金额/状态条件）。
   - 两个 View：`Modal.confirm` 二次确认 → `doRemoveDiscount`。
   - `DiscountHistoryTable.vue`：0 金额显示「已移除」。
6. **前端测试**
   - `VrSettlementDrawerDiscount.test.ts`：有减免显示移除按钮、点击 emit、无减免/审批中不显示、历史 0 显示已移除。
   - 新增 `InvoiceDetailDrawer.discount.test.ts`：同样的按钮条件与 emit。

## 验证命令

```bash
cd backend && .venv/bin/python -m pytest tests/unit/test_billing_service.py tests/unit/test_vr_settlement_service.py -q
cd backend && .venv/bin/ruff check app/services/billing.py app/services/vr_settlement.py app/routes/billing/invoices.py app/routes/billing/vr_settlements.py app/services/audit_describe.py
cd frontend && pnpm type-check
cd frontend && pnpm vitest run src/views/billing/components/__tests__/VrSettlementDrawerDiscount.test.ts src/views/billing/components/__tests__/InvoiceDetailDrawer.discount.test.ts
```

## 回滚点

- 后端 service/路由为纯新增，删除即回滚；前端按钮与 API 同理。
- 无迁移。
