# 结算单/VR 结算单：支持移除已设置的减免信息

## 背景与问题

结算单管理与 VR 结算单均支持「设置减免 / 修改减免」，但没有任何撤销入口：

- 前端减免弹窗把金额清空后提交 `discount_amount=0`，后端直接拒绝「减免金额不能为 0」。
- 一旦误填减免并保存，只能改成另一个非 0 金额，无法回到「无减免」状态；若已进入减免审批节点，情况下更糟。
- 误填减免会直接影响最终结算金额与扣款额。

## 需求

在结算单管理（Invoice）与 VR 结算单两个模块中，对**已经设置减免**的单据提供「移除减免」能力，清空减免金额、说明、附件及审批信息，恢复为无减免状态。

### 功能要求

1. 详情抽屉中存在减免（`discount_amount` 非 0）时，与「修改减免」并列展示「移除减免」按钮。
2. 点击后二次确认，确认后调用后端移除接口；成功后刷新列表与详情，提示「减免已移除」。
3. 移除会清空：`discount_amount`、`discount_reason`、`discount_attachment`、`discount_applied_at`、`discount_approver_id`、`discount_approved_at`、`discount_approval_comment`。
4. 权限与「设置/修改减免」一致：
   - Invoice：`billing:discount_apply`
   - VR：`vr_settlement:discount_apply`
5. 可移除状态窗口与各模块「修改减免」窗口一致：
   - Invoice：draft / pending_ops / pending_sales / pending_discount_approval
   - VR：draft / pending_cs_supervisor / pending_sales
6. Invoice 在 `pending_discount_approval`（减免审批中）移除视为撤回减免申请：清空减免后按正向分流退回对应确认节点（对账+销售经理→pending_sales；对账仅运营经理→pending_ops；其余→draft），避免审批节点空转。
7. 移除操作写入减免修改历史（金额 0，说明注明原减免金额与原因），历史表格对 0 金额显示「已移除」。
8. 后端移除接口：`DELETE /billing/invoices/<id>/discount`、`DELETE /billing/vr-settlements/<id>/discount`，均需鉴权、权限校验与数据范围校验；Invoice 侧同步失效结算缓存并在明细文件已生成时重新生成。

### 非目标

- 不改变「修改减免」的现有窗口与审批流转规则。
- 不新增数据库字段或迁移。
- 不处理 VR 减免弹窗附件移除的既有交互缺陷。

## 验收标准

- [ ] 两个模块详情抽屉：有减免且在可编辑窗口内出现「移除减免」；无减免或已过窗口不出现。
- [ ] 点击移除 → 二次确认 → 成功提示，详情显示「无减免」，最终金额恢复为总额。
- [ ] 后端两个接口：无减免时返回 400；越过窗口返回 400；Invoice 审批中移除状态回退正确。
- [ ] 历史记录新增一条「已移除」记录，不再显示为 `+¥0.00`。
- [ ] 双模块后端 service 单测、前端抽屉测试覆盖新增行为；lint/type-check 通过。

## 约束

- 遵循项目硬规则：写操作事务、`@auth_required`、权限装饰器、缓存失效。
- VR 与 Invoice 双模块必须同时改动（见 `vr-invoice-dual-module-discount-check` 技能）。
