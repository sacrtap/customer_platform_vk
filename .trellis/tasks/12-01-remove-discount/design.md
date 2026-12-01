# 设计：移除减免

## 现状

- `InvoiceService.apply_discount`（`backend/app/services/billing.py`）与 `VrSettlementService.apply_discount`（`backend/app/services/vr_settlement.py`）都以 `discount_amount == 0` 为拒绝条件，因此无法通过「保存 0」回到无减免。
- 位置：`PUT /billing/invoices/<id>/discount`、`PUT /billing/vr-settlements/<id>/discount`。
- 前端入口：`InvoiceDetailDrawer.vue` / `VrSettlementDetailDrawer.vue` 的「设置/修改减免」按钮 → `DiscountEditModal.vue` / `VrSettlementDiscountModal.vue`。

## 最小行为差

当前：已设置减免 → 只能改成另一个非 0 值。
目标：已设置减免 → 可显式移除，恢复 `discount_amount=0` 且清空审批痕迹。

## 变更边界

### 后端

| 文件 | 变更 |
|---|---|
| `backend/app/services/billing.py` | 抽出 `_INVOICE_DISCOUNT_EDITABLE_STATUSES`；新增 `InvoiceService.remove_discount` |
| `backend/app/services/vr_settlement.py` | 复用 `_DISCOUNT_EDITABLE_STATUSES`；新增 `VrSettlementService.remove_discount` |
| `backend/app/routes/billing/invoices.py` | 新增 `DELETE .../discount`：鉴权、权限、scope、缓存失效、业务审计、明细重生成 |
| `backend/app/routes/billing/vr_settlements.py` | 新增 `DELETE .../discount`：鉴权、权限、scope、缓存失效 |
| `backend/app/services/audit_describe.py` | ACTION_LABELS 增加 `remove_discount` |

服务层行为：

- 状态校验窗口与 apply 完全一致，避免前端按钮与后端拒绝不一致。
- 无减免（`discount_amount` 为空或 0）→ 返回失败「当前无减免信息」。
- 清空七个字段。
- Invoice 若在 `pending_discount_approval`：用 `_discount_reject_revert_status(customer)` 计算回退节点（与驳回对称），状态回退；其余状态保持。
- 写一条历史：`discount_amount=0`，`discount_reason="移除减免（原 ¥X：原因）"`，`applied_at=now`，`applied_by=操作人`。

### 前端

| 文件 | 变更 |
|---|---|
| `frontend/src/api/billing.ts` | `removeInvoiceDiscount(id)` → DELETE |
| `frontend/src/api/vrSettlement.ts` | `removeVrDiscount(id)` → DELETE |
| `frontend/src/composables/useInvoice.ts` | `doRemoveDiscount`（成功提示 + 详情/列表刷新） |
| `frontend/src/composables/useVrSettlement.ts` | `doRemoveDiscount` |
| `frontend/src/views/billing/components/InvoiceDetailDrawer.vue` | 新增「移除减免」按钮 + emit |
| `frontend/src/views/billing/components/VrSettlementDetailDrawer.vue` | 同上 |
| `frontend/src/views/billing/Invoices.vue` | 绑定 `remove-discount` → `Modal.confirm` → `doRemoveDiscount` |
| `frontend/src/views/billing/VrSettlements.vue` | 同上 |
| `frontend/src/components/common/DiscountHistoryTable.vue` | 金额 0 显示「已移除」 |

按钮显示条件 = 有权限 + `discount_amount` 非 0 + 状态在各自窗口内，与后端逐一对应。

## 关键取舍

1. **审批中移除是否允许**：Invoice 的「修改减免」窗口包含 `pending_discount_approval`，若移除按钮不覆盖该状态，会出现「能改不能删」的缺口。选择允许并回退到确认节点（撤回申请），不绕过审批：移除只会让客户应付金额升高。
2. **VR 不扩展审批中移除**：VR 的「修改减免」窗口本身不含 `pending_discount_approval`，移除按钮与修改按钮保持同一窗口，避免引入新的状态回退路径。
3. **历史留痕**：写 0 金额历史而非静默清空，保证审计可追溯；展示层用「已移除」替代 `+¥0.00`。
4. **接口形态**：使用 DELETE 子资源 `/discount`，语义为删除减免；无需 body，避免与「金额 0 = 无减免」的歧义。

## 兼容与回滚

- 无数据库结构变化，旧客户端不受影响；新增接口独立。
- 回滚只需移除新增路由/方法/按钮与历史映射。
