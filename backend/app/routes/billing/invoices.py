"""发票管理路由 — 生成、审批、支付、导出"""

import asyncio
import logging
import os
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO
from typing import Any, Dict, List, Sequence
from urllib.parse import quote

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sanic.request import Request
from sanic.response import file as response_file
from sanic.response import json, raw
from sqlalchemy import or_
from sqlalchemy.ext.asyncio import AsyncSession

from ...cache.base import cache_service
from ...config import settings
from ...constants.error_codes import ErrorCodes
from ...middleware.auth import (
    auth_required,
    customer_scope_user_id,
    ensure_permission,
    get_current_user,
    require_permission,
)
from ...models.users import User
from ...repository import InvoiceRepository, PricingRepository
from ...services.approval_assignee import (
    ApprovalNodeRule,
    build_pending_approvers,
    collect_assignee_ids,
    load_permissions_map,
    resolve_user_names,
)
from ...services.billing import InvoiceService
from ...tasks.invoice_detail_generator import generate_invoice_detail
from ...utils.audit_helpers import create_audit_entry
from ...utils.excel_export import excel_response
from ...utils.excel_import import read_import_dataframe
from ...utils.tiers import TierFormatError
from ...utils.timezone import (
    cst_today,
    local_date_range_to_utc,
    local_date_to_utc_end,
    local_date_to_utc_start,
    naive_cst_datetime_str,
    utc_to_cst_date_str,
)
from . import billing_bp

logger = logging.getLogger(__name__)


def _content_disposition(filename: str) -> str:
    """生成 Content-Disposition 响应头值，附带 RFC 5987 的 filename*。

    中文文件名在部分 HTTP 客户端/浏览器下会乱码或下载失败；这里保留原始
    ``filename`` 兜底，并追加百分号编码的 ``filename*=UTF-8''...``，让支持
    RFC 5987 的客户端正确解码中文文件名。
    """
    return f"attachment; filename=\"{filename}\"; filename*=UTF-8''{quote(filename, safe='')}"


async def _ensure_invoice_scope(request: Request, invoice: Any) -> Any | None:
    """数据可见性（服务端强制）：无 customers:view_all 时，非本人负责客户的结算单拒绝访问。

    返回 403 响应对象时调用方应直接返回；返回 None 表示通过。
    """
    scope_user_id = await customer_scope_user_id(request)
    if scope_user_id is not None and not (
        invoice.customer
        and (
            invoice.customer.manager_id == scope_user_id
            or invoice.customer.sales_manager_id == scope_user_id
        )
    ):
        return json({"code": ErrorCodes.FORBIDDEN, "message": "无权访问该结算单"}, status=403)
    return None


# 当前节点 → 待审批人描述元数据（结算单管理）。
# customer_ops / customer_sales：绑定客户当前 manager_id / sales_manager_id，
#   无审批人快照——客户换人后刷新即由新负责人审批；
# permission_role：仅按权限点判定，无指定人。
# 「客户确认」展示口径对齐 VR（显示客户当前销售经理）；但实际校验是
# billing:confirm + 客户负责人/管理员（_ensure_invoice_scope 放行 view_all），
# 故未指定销售时不提示「无法流转」，避免误导。
_INVOICE_APPROVAL_NODE_META: dict[str, ApprovalNodeRule] = {
    "pending_ops": ApprovalNodeRule(
        label="运营经理确认",
        assignee_type="customer_ops",
        permission="billing:ops_approve",
    ),
    "pending_sales": ApprovalNodeRule(
        label="销售经理确认",
        assignee_type="customer_sales",
        permission="billing:sales_approve",
    ),
    "pending_discount_approval": ApprovalNodeRule(
        label="减免审批",
        assignee_type="permission_role",
        permission="billing:discount_approve",
    ),
    "pending_customer": ApprovalNodeRule(
        label="客户确认",
        assignee_type="customer_sales",
        permission="billing:confirm",
        missing_warning="该客户未指定销售经理，将由运营负责人或管理员确认",
    ),
    "customer_confirmed": ApprovalNodeRule(
        label="重试扣款",
        assignee_type="customer_sales",
        permission="billing:confirm",
        missing_warning="该客户未指定销售经理，将由运营负责人或管理员重试扣款",
    ),
}

_INVOICE_TERMINAL_NODE_LABELS = {"draft": "待提交", "completed": "已完成", "cancelled": "已取消"}


async def _build_pending_approvers(
    db: AsyncSession,
    invoices: Sequence[Any],
    names: dict[int, str] | None = None,
) -> dict[int, dict[str, Any]]:
    """按结算单当前状态解析「当前待审批人」（展示口径，与 VR 结算单共用规则引擎）。

    names: 调用方已解析的 {user_id: 姓名}；为 None 时内部批量查询。
    """
    assignee_ids = collect_assignee_ids(invoices, _INVOICE_APPROVAL_NODE_META)
    permissions_map = await load_permissions_map(db, assignee_ids)
    if names is None:
        names = await resolve_user_names(db, set(assignee_ids))
    return build_pending_approvers(
        invoices,
        _INVOICE_APPROVAL_NODE_META,
        _INVOICE_TERMINAL_NODE_LABELS,
        permissions_map,
        names,
    )


def _write_cell_text_safe(cell, value):
    """把值写入 xlsx 单元格，防御公式/CSV 注入（CWE-1236）。

    openpyxl 会把以 ``=`` 开头的字符串当作公式存储（data_type=``f``），导入接口
    允许 invoice_no 为任意自由文本，若含 ``=HYPERLINK(...)`` 等前缀，导出的 xlsx
    在 Excel 中打开时会执行公式/外部链接。这里对危险前缀的字符串显式标记
    ``data_type='s'``（以 inlineStr 存储为纯文本）：值本身保持不变（区别于加前导
    单引号/空格会污染值），因此纯数字/普通单号不受影响，导出文件可无损回填导入。
    """
    cell.value = value
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
        cell.data_type = "s"


async def _trigger_detail_generation_for_app(app: Any, invoice_id: int):
    """触发结算单明细文件异步生成（请求无关版本，供启动恢复钩子复用）"""
    from ...tasks.scheduler import get_scheduler

    session_factory = app.ctx.async_session_maker

    scheduler = get_scheduler()
    scheduler.add_job(
        generate_invoice_detail,
        args=[session_factory(), invoice_id, session_factory],
        id=f"invoice_detail_{invoice_id}",
        name=f"结算单明细生成-{invoice_id}",
        replace_existing=True,
        # 无 trigger 的 add_job 默认 DateTrigger(run_time=now) + misfire_grace_time=1s：
        # 事件循环繁忙（批量生成尾部连续 add_job）超过 1s 即被 APScheduler
        # 静默丢弃（EVENT_JOB_MISSED），结算单永久停在 pending。放宽宽限与
        # coalesce，确保任务最终执行。
        misfire_grace_time=600,
        coalesce=True,
    )


async def _trigger_detail_generation(request: Request, invoice_id: int):
    """触发结算单明细文件异步生成（保持现有调用点签名不变）"""
    await _trigger_detail_generation_for_app(request.app, invoice_id)


@billing_bp.get("/invoices")
@auth_required
@require_permission("billing:view")
async def get_invoices(request: Request):
    """获取结算单列表"""
    db: AsyncSession = request.ctx.db_session
    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    customer_id = int(request.args.get("customer_id")) if request.args.get("customer_id") else None
    keyword = request.args.get("keyword")  # 客户名称模糊搜索
    status = request.args.get("status")
    industry_type = request.args.get("industry_type")
    erp_system = request.args.get("erp_system")
    manager_id = int(request.args.get("manager_id")) if request.args.get("manager_id") else None
    sales_manager_id = (
        int(request.args.get("sales_manager_id")) if request.args.get("sales_manager_id") else None
    )
    # 月份筛选：语义为「周期开始日所在 CST 自然月」，只接受 YYYY-MM
    period_month_raw = (request.args.get("period_month") or "").strip()
    period_month = None
    if period_month_raw:
        try:
            period_month = date.fromisoformat(f"{period_month_raw}-01")
        except ValueError:
            return json(
                {"code": ErrorCodes.BAD_REQUEST, "message": "月份格式错误，应为 YYYY-MM"},
                status=400,
            )
    page = int(request.args.get("page", 1))
    page_size = int(request.args.get("page_size", 20))

    # 排序参数
    sort_by = request.args.get("sort_by", "")
    sort_order = request.args.get("sort_order", "desc")
    if sort_order not in ("asc", "desc"):
        sort_order = "desc"

    # 数据可见性（服务端强制）：无 customers:view_all 时仅返回当前用户负责客户的结算单
    scope_user_id = await customer_scope_user_id(request)

    invoices, total = await invoice_service.get_invoices(
        customer_id=customer_id,
        keyword=keyword,
        status=status,
        period_month=period_month,
        page=page,
        page_size=page_size,
        sort_by=sort_by,
        sort_order=sort_order,
        industry_type=industry_type,
        erp_system=erp_system,
        manager_id=manager_id,
        sales_manager_id=sales_manager_id,
        mine_user_id=scope_user_id,
    )

    # 客户负责人姓名（销售经理列 + 当前审批人列）：一次批量解析，避免 N+1
    customer_manager_ids: set[int] = set()
    for i in invoices:
        if i.customer:
            if i.customer.sales_manager_id:
                customer_manager_ids.add(i.customer.sales_manager_id)
            if i.customer.manager_id:
                customer_manager_ids.add(i.customer.manager_id)
    customer_manager_names = await resolve_user_names(db, customer_manager_ids)

    # 当前节点待审批人（实时按客户当前运营/销售解析，变更后刷新即生效）
    pending_approvers = await _build_pending_approvers(db, invoices, customer_manager_names)

    return json(
        {
            "code": 0,
            "message": "success",
            "data": {
                "list": [
                    {
                        "id": i.id,
                        "invoice_no": i.invoice_no,
                        "customer_id": i.customer_id,
                        "customer_name": i.customer.name if i.customer else None,
                        "settlement_account_id": i.settlement_account_id,
                        "settlement_account_name": (
                            i.settlement_account.name if i.settlement_account else None
                        ),
                        # 客户指定的运营/销售经理（前端据此判断按钮是否可点击）
                        "customer_manager_id": i.customer.manager_id if i.customer else None,
                        "customer_sales_manager_id": i.customer.sales_manager_id
                        if i.customer
                        else None,
                        "customer_require_reconciliation": i.customer.require_reconciliation
                        if i.customer
                        else None,
                        "customer_sales_manager_name": customer_manager_names.get(
                            i.customer.sales_manager_id  # pyright: ignore[reportArgumentType]
                        )
                        if i.customer and i.customer.sales_manager_id
                        else None,
                        # 当前节点待审批人（实时按客户当前运营/销售解析）
                        "pending_approver": pending_approvers.get(i.id),
                        "period_start": i.period_start.isoformat() if i.period_start else None,  # pyright: ignore[reportGeneralTypeIssues]
                        "period_end": i.period_end.isoformat() if i.period_end else None,  # pyright: ignore[reportGeneralTypeIssues]
                        "total_amount": float(i.total_amount),  # pyright: ignore[reportArgumentType]
                        "discount_amount": float(i.discount_amount) if i.discount_amount else 0,  # pyright: ignore[reportArgumentType, reportGeneralTypeIssues]
                        "final_amount": float(i.total_amount - (i.discount_amount or 0)),  # pyright: ignore[reportArgumentType]
                        "status": i.status,
                        "discount_approver_id": i.discount_approver_id,
                        "discount_approved_at": i.discount_approved_at,
                        "discount_approval_comment": i.discount_approval_comment,
                        "is_auto_generated": i.is_auto_generated,
                        "detail_file_status": i.detail_file_status or "pending",  # pyright: ignore[reportGeneralTypeIssues]
                        "created_at": i.created_at.isoformat() if i.created_at else None,  # pyright: ignore[reportGeneralTypeIssues]
                    }
                    for i in invoices
                ],
                "total": total,
                "page": page,
                "page_size": page_size,
            },
        }
    )


@billing_bp.get("/invoices/<invoice_id:int>")
@auth_required
@require_permission("billing:view")
async def get_invoice(request: Request, invoice_id: int):
    """获取结算单详情"""
    db: AsyncSession = request.ctx.db_session
    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    invoice = await invoice_service.get_invoice_by_id(invoice_id)

    if not invoice:
        return json({"code": 40401, "message": "结算单不存在"}, status=404)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可查看自己负责客户的结算单
    scope_user_id = await customer_scope_user_id(request)
    if scope_user_id is not None and not (
        invoice.customer
        and (
            invoice.customer.manager_id == scope_user_id
            or invoice.customer.sales_manager_id == scope_user_id
        )
    ):
        return json({"code": ErrorCodes.FORBIDDEN, "message": "无权访问该结算单"}, status=403)

    # 批量查询操作人姓名
    from sqlalchemy import select as sa_select

    from ...models.billing import InvoiceDiscountHistory

    operator_ids = {
        invoice.created_by,
        invoice.approver_id,
        invoice.discount_approver_id,
        invoice.ops_confirmed_by,
        invoice.sales_confirmed_by,
        invoice.customer_confirmed_by,
        invoice.completed_by,
        invoice.cancelled_by,
    }
    # 客户当前负责人：详情「当前审批人」展示需要其姓名
    if invoice.customer:
        operator_ids.add(invoice.customer.manager_id)
        operator_ids.add(invoice.customer.sales_manager_id)
    operator_ids.discard(None)

    # 查询减免历史记录
    discount_history_result = await db.execute(
        sa_select(InvoiceDiscountHistory)
        .where(
            InvoiceDiscountHistory.invoice_id == invoice_id,
            InvoiceDiscountHistory.deleted_at.is_(None),
        )
        .order_by(InvoiceDiscountHistory.applied_at.desc())
    )
    discount_histories = discount_history_result.scalars().all()

    # 收集历史记录中的操作人 ID
    for dh in discount_histories:
        if dh.applied_by:
            operator_ids.add(dh.applied_by)

    operator_names: dict[int, str] = {}
    if operator_ids:
        user_result = await db.execute(
            sa_select(User.id, User.real_name, User.username).where(User.id.in_(operator_ids))
        )
        for row in user_result:
            operator_names[row.id] = row.real_name or row.username

    def resolve_name(uid):
        return operator_names.get(uid) if uid else None

    # 当前节点待审批人（实时按客户当前运营/销售解析，变更后重开详情即生效）
    pending_approvers = await _build_pending_approvers(db, [invoice], operator_names)

    # 冻结快照组装（F4）：直接读 InvoiceItem + PricingRule，不再实时重算
    # calculate_items_from_rules —— 详情数字必须与生成时的冻结快照一致
    # （历史缺陷：两次打开中间插入同步，实时重算导致数字漂移）。
    # 包年计算分量（usage_cost/over_limit_* 等，前端 formatRuleDetail 消费）经
    # daily_consumptions 还原，公式与 calculate_items_from_rules 共用
    # billing._build_package_limited_breakdown，避免两处漂移；窗口口径共用
    # billing._rule_active_window_cst，跨期结算单不再按整期折算。
    from sqlalchemy import func as sa_func
    from sqlalchemy import select as sa_select

    from ...models.daily_consumption import DailyConsumption
    from ...services.billing import (
        _build_package_limited_breakdown,
        _compute_deductible_amount,
        _rule_active_window_cst,
    )

    async def _format_package_item(rule) -> dict:
        """包年 item 的冻结快照组装（含计算分量还原）

        天数与套餐用量按「规则有效期 ∩ 账期」窗口还原：包年到期日落在账期中间时，
        明细展示的分量必须与 calculate_items_from_rules 的分段结果同口径，
        否则详情公式与冻结小计矛盾。
        """
        limits = rule.package_limits or {}
        base_fee = Decimal(str(limits.get("base_fee", 0) or 0))
        window = _rule_active_window_cst(rule, invoice.period_start, invoice.period_end)
        period_days = (window[1] - window[0]).days + 1 if window else 0
        fields: dict = {"base_fee": float(base_fee), "period_days": period_days}
        if not limits.get("is_unlimited"):
            # 套餐累计订单数：窗口内全部 daily_consumptions.order_count 之和
            # （与 calculate_items_from_rules 同口径，不限设备类型）
            total_quantity = Decimal("0")
            if window is not None:
                pkg_result = await db.execute(
                    sa_select(sa_func.coalesce(sa_func.sum(DailyConsumption.order_count), 0)).where(
                        DailyConsumption.customer_id == invoice.customer_id,
                        DailyConsumption.consumption_date
                        >= local_date_to_utc_start(window[0].isoformat()),
                        DailyConsumption.consumption_date
                        <= local_date_to_utc_end(window[1].isoformat()),
                    )
                )
                total_quantity = Decimal(str(pkg_result.scalar() or 0))
            fields.update(_build_package_limited_breakdown(base_fee, limits, total_quantity))
        else:
            fields["package_type"] = "unlimited"
        return fields

    formatted_items = []
    for item in invoice.items:
        rule = item.pricing_rule
        entry = {
            "id": item.pricing_rule_id,
            "device_type": item.device_type,
            "layer_type": item.layer_type,
            "quantity": float(item.quantity),
            "unit_price": float(item.unit_price),
            # subtotal 兜底：历史行（F3 迁移前）为 NULL，回退 quantity × unit_price
            "subtotal": float(item.subtotal)
            if item.subtotal is not None
            else float(item.quantity * item.unit_price),
            # 多层计费两字段冻结优先：计费规则后续变更不漂移已生成单的详情公式；
            # 历史行（迁移前）两列为 NULL，回退实时 rule（与迁移前行为一致）
            "additional_floor_price": float(item.additional_floor_price)
            if item.additional_floor_price is not None
            else (
                float(rule.additional_floor_price)
                if rule is not None and rule.additional_floor_price is not None
                else None
            ),
            "multi_floor_pricing_type": item.multi_floor_pricing_type
            or (rule.multi_floor_pricing_type if rule else None),
            # order_count 兜底：历史行为 NULL，回退 quantity（前端同款兜底）
            "order_count": float(item.order_count)
            if item.order_count is not None
            else float(item.quantity),
            # pricing_type 冻结优先：扣款口径（包年段不扣余额）与详情展示同源，
            # 规则事后改类型不漂移已生成单；历史行回退规则当前值
            "pricing_type": item.pricing_type or (rule.pricing_type if rule else None),
            "pricing_rule_id": item.pricing_rule_id,
            "package_type": None,
            "base_fee": None,
            "limit_count": None,
            "over_limit_quantity": None,
            "over_limit_unit_price": None,
            "over_limit_cost": None,
            "usage_cost": None,
            "period_days": None,
            "tiers": rule.tiers if rule else None,
        }
        if entry["pricing_type"] == "package" and rule is not None:
            entry.update(await _format_package_item(rule))
        formatted_items.append(entry)

    # 本次客户确认将从余额扣减的金额（包年段不扣余额；应扣为 0 时确认即完成）
    deductible_amount, package_excluded_amount = _compute_deductible_amount(invoice)

    return json(
        {
            "code": 0,
            "message": "success",
            "data": {
                "id": invoice.id,
                "invoice_no": invoice.invoice_no,
                "customer_id": invoice.customer_id,
                "customer_name": invoice.customer.name if invoice.customer else None,
                "settlement_account_id": invoice.settlement_account_id,
                "settlement_account_name": (
                    invoice.settlement_account.name if invoice.settlement_account else None
                ),
                # 客户指定的运营/销售经理（前端据此判断按钮是否可点击）
                "customer_manager_id": invoice.customer.manager_id if invoice.customer else None,
                "customer_sales_manager_id": invoice.customer.sales_manager_id
                if invoice.customer
                else None,
                "customer_require_reconciliation": invoice.customer.require_reconciliation
                if invoice.customer
                else None,
                "pending_approver": pending_approvers.get(invoice.id),
                "period_start": invoice.period_start.isoformat() if invoice.period_start else None,  # pyright: ignore[reportGeneralTypeIssues]
                "period_end": invoice.period_end.isoformat() if invoice.period_end else None,  # pyright: ignore[reportGeneralTypeIssues]
                "total_amount": float(invoice.total_amount),  # pyright: ignore[reportArgumentType]
                "discount_amount": float(invoice.discount_amount) if invoice.discount_amount else 0,  # pyright: ignore[reportArgumentType, reportGeneralTypeIssues]
                "discount_reason": invoice.discount_reason,
                "discount_attachment": invoice.discount_attachment,
                "final_amount": float(invoice.total_amount - (invoice.discount_amount or 0)),  # pyright: ignore[reportArgumentType]
                # 实扣口径：包年段不扣余额，减免只冲抵应扣段；与 _execute_deduction 同源
                "deductible_amount": float(deductible_amount),
                "package_excluded_amount": float(package_excluded_amount),
                "status": invoice.status,
                "items": formatted_items,
                "approver_id": invoice.approver_id,
                "approver_name": resolve_name(invoice.approver_id),
                "approved_at": invoice.approved_at,
                "discount_applied_at": invoice.discount_applied_at,
                "discount_approver_id": invoice.discount_approver_id,
                "discount_approver_name": resolve_name(invoice.discount_approver_id),
                "discount_approved_at": invoice.discount_approved_at,
                "discount_approval_comment": invoice.discount_approval_comment,
                "ops_confirmed_by": invoice.ops_confirmed_by,
                "ops_confirmed_name": resolve_name(invoice.ops_confirmed_by),
                "ops_confirmed_at": invoice.ops_confirmed_at,
                "sales_confirmed_by": invoice.sales_confirmed_by,
                "sales_confirmed_name": resolve_name(invoice.sales_confirmed_by),
                "sales_confirmed_at": invoice.sales_confirmed_at,
                "customer_confirmed_at": invoice.customer_confirmed_at,
                "customer_confirmed_by": invoice.customer_confirmed_by,
                "customer_confirmed_name": resolve_name(invoice.customer_confirmed_by),
                "paid_at": invoice.paid_at,
                "completed_at": invoice.completed_at,
                "completed_by": invoice.completed_by,
                "completed_name": resolve_name(invoice.completed_by),
                "cancelled_at": invoice.cancelled_at,
                "cancelled_by": invoice.cancelled_by,
                "cancelled_name": resolve_name(invoice.cancelled_by),
                "created_by": invoice.created_by,
                "created_by_name": resolve_name(invoice.created_by),
                "detail_file_path": invoice.detail_file_path,  # pyright: ignore[reportGeneralTypeIssues]
                "detail_file_status": invoice.detail_file_status or "pending",  # pyright: ignore[reportGeneralTypeIssues]
                "created_at": invoice.created_at.isoformat() if invoice.created_at else None,  # pyright: ignore[reportGeneralTypeIssues]
                "discount_history": [
                    {
                        "id": dh.id,
                        "discount_amount": float(dh.discount_amount),  # pyright: ignore[reportArgumentType]
                        "discount_reason": dh.discount_reason,
                        "discount_attachment": dh.discount_attachment,
                        "applied_at": dh.applied_at,
                        "applied_by": dh.applied_by,
                        "applied_by_name": operator_names.get(dh.applied_by)
                        if dh.applied_by
                        else None,
                    }
                    for dh in discount_histories
                ],
            },
        }
    )


@billing_bp.post("/invoices/calculate-items")
@auth_required
@require_permission("billing:invoice_generate")
async def calculate_invoice_items(request: Request):
    """
    根据客户 + 结算周期，自动计算结算明细

    Body:
    {
        "customer_id": 1,
        "period_start": "2026-03-01",
        "period_end": "2026-03-31"
    }

    Returns:
    {
        "code": 0,
        "message": "计算成功",
        "data": {
            "items": [
                {"device_type": "N", "layer_type": "single", "quantity": 1234, "unit_price": 10.0, "subtotal": 12340.0}
            ],
            "total_amount": 12340.0
        }
    }
    """
    db: AsyncSession = request.ctx.db_session
    data = request.json

    # 参数校验：customer_id 必填（先于权限校验，缺参返回 400 而非 KeyError→500 / 误报 403）
    if not data.get("customer_id"):
        return json(
            {"code": ErrorCodes.MISSING_PARAMETER, "message": "客户 ID 不能为空"},
            status=400,
        )

    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可为自己负责的客户计算
    scope_user_id = await customer_scope_user_id(request)
    if scope_user_id is not None:
        from sqlalchemy import select as sa_select

        from ...models.customers import Customer

        cust = (
            await db.execute(
                sa_select(Customer).where(
                    Customer.id == data["customer_id"],
                    Customer.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if cust is None or not (
            cust.manager_id == scope_user_id or cust.sales_manager_id == scope_user_id
        ):
            return json(
                {"code": ErrorCodes.FORBIDDEN, "message": "无权访问该客户"},
                status=403,
            )

    # 日期转换：前端本地日期 → UTC datetime 范围
    period_start, period_end = local_date_range_to_utc(data["period_start"], data["period_end"])

    # 调用服务层计算
    try:
        items, total_amount = await invoice_service.calculate_items_from_rules(
            customer_id=data["customer_id"],
            period_start=period_start,
            period_end=period_end,
        )
    except TierFormatError as e:
        return json(
            {"code": ErrorCodes.INVALID_FORMAT, "message": f"阶梯配置格式错误：{e}"},
            status=400,
        )
    if not items:
        return json(
            {
                "code": 40002,
                "message": "该客户在结算周期内无用量数据或无匹配的计费规则",
            },
            status=400,
        )

    # 格式化返回数据
    formatted_items = [
        {
            "device_type": item["device_type"],
            "layer_type": item["layer_type"],
            "quantity": float(item["quantity"]),
            "unit_price": float(item["unit_price"]),
            "subtotal": float(item["subtotal"]),
            "additional_floor_price": float(item["additional_floor_price"])
            if item.get("additional_floor_price") is not None
            else None,
            "multi_floor_pricing_type": item.get("multi_floor_pricing_type"),
            "order_count": float(item["order_count"])
            if item.get("order_count") is not None
            else None,
            "pricing_type": item.get("pricing_type"),
            "pricing_rule_id": item.get("pricing_rule_id"),
            "package_type": item.get("package_type"),
            "base_fee": float(item["base_fee"]) if item.get("base_fee") is not None else None,
            "limit_count": item.get("limit_count"),
            "over_limit_quantity": item.get("over_limit_quantity"),
            "over_limit_unit_price": float(item["over_limit_unit_price"])
            if item.get("over_limit_unit_price") is not None
            else None,
            "over_limit_cost": float(item["over_limit_cost"])
            if item.get("over_limit_cost") is not None
            else None,
            "usage_cost": float(item["usage_cost"]) if item.get("usage_cost") is not None else None,
            "period_days": item.get("period_days"),
            "tiers": item.get("tiers"),
        }
        for item in items
    ]

    return json(
        {
            "code": 0,
            "message": "计算成功",
            "data": {
                "items": formatted_items,
                "total_amount": float(total_amount),
            },
        }
    )


@billing_bp.post("/invoices/preview-batch")
@auth_required
@require_permission("billing:view")
async def preview_batch_invoices(request: Request):
    """预览批量生成结算单的匹配客户列表

    Body:
    {
        "pricing_type": "fixed",              # 计费类型（可选）
        "industry_type_ids": [1, 2, 3],       # 行业类型 ID 列表（可选）
        "scale_levels": ["S", "A"],           # 规模等级列表（可选）
        "consume_levels": ["C1", "C2"],       # 消费等级列表（可选）
        "is_real_estate": true                # 是否房产客户（可选）
    }

    Returns:
    {
        "code": 0,
        "data": {
            "total": 5,
            "customers": [
                {"id": 1, "name": "客户A", "manager_id": 3, "sales_manager_id": 5, "has_manager": true, "has_sales_manager": true}
            ]
        }
    }
    """
    db: AsyncSession = request.ctx.db_session
    data = request.json or {}

    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    # 数据可见性（服务端强制）：无 customers:view_all 时仅预览当前用户负责的客户
    scope_user_id = await customer_scope_user_id(request)

    customers = await invoice_service.get_customers_for_batch(
        pricing_type=data.get("pricing_type"),
        industry_type_ids=data.get("industry_type_ids"),
        scale_levels=data.get("scale_levels"),
        consume_levels=data.get("consume_levels"),
        is_real_estate=data.get("is_real_estate"),
        mine_user_id=scope_user_id,
    )

    # 标记是否已指定经理
    result_list = [
        {
            "id": c["id"],
            "name": c["name"],
            "manager_id": c["manager_id"],
            "sales_manager_id": c["sales_manager_id"],
            "has_manager": bool(c["manager_id"]),
            "has_sales_manager": bool(c["sales_manager_id"]),
        }
        for c in customers
    ]

    return json(
        {
            "code": 0,
            "message": "success",
            "data": {"total": len(result_list), "customers": result_list},
        }
    )


@billing_bp.post("/invoices/generate-batch")
@auth_required
@require_permission("billing:invoice_generate")
async def generate_invoices_batch(request: Request):
    """按计费类型批量生成结算单

    为每个匹配的客户独立生成一张结算单（状态 draft）。

    Body:
    {
        "pricing_type": "fixed",
        "industry_type_ids": [1, 2, 3],
        "scale_levels": ["S", "A"],
        "consume_levels": ["C1", "C2"],
        "is_real_estate": true,
        "period_start": "2026-07-01",
        "period_end": "2026-07-31"
    }

    Returns:
    {
        "code": 0,
        "message": "批量生成完成",
        "data": {
            "success_count": 3,
            "generated": [...],
            "skipped": [...]
        }
    }
    """
    db: AsyncSession = request.ctx.db_session
    data = request.json
    user = get_current_user(request)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可为当前用户负责的客户批量生成
    scope_user_id = await customer_scope_user_id(request)

    # 日期转换：前端本地日期 → UTC datetime 范围
    period_start, period_end = local_date_range_to_utc(data["period_start"], data["period_end"])

    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    result = await invoice_service.generate_invoices_batch(
        pricing_type=data.get("pricing_type"),
        industry_type_ids=data.get("industry_type_ids"),
        scale_levels=data.get("scale_levels"),
        consume_levels=data.get("consume_levels"),
        is_real_estate=data.get("is_real_estate"),
        period_start=period_start,
        period_end=period_end,
        created_by=user["user_id"] if user else 1,
        mine_user_id=scope_user_id,
    )

    # 批量生成后清除缓存
    await cache_service.invalidate_billing_cache()

    # 记录审计日志
    await create_audit_entry(
        db_session=db,
        user_id=user.get("user_id") if user else None,
        action="generate_batch",
        module="billing",
        record_id=0,
        record_type="invoice",
        changes={
            "after": {
                "success_count": result["success_count"],
                "skipped_count": len(result["skipped"]),
            }
        },
        operation_type="batch",
        ip_address=request.headers.get(
            "x-real-ip", request.headers.get("x-forwarded-for", request.ip)
        ),
        auto_commit=True,
    )

    # 批量触发明细文件异步生成
    # 注意：service 返回的 generated 项键名为 invoice_id（见 services/billing.py
    # generate_invoices_batch），早年写成 "id" 导致 inv_id 恒为 None、任务从未
    # 入队，全部结算单卡在 pending。此处显式取 invoice_id 兜底。
    for inv in result.get("generated", []):
        inv_id = inv.get("invoice_id") if isinstance(inv, dict) else None
        if inv_id:
            try:
                await _trigger_detail_generation(request, inv_id)
            except Exception as e:
                logger.warning(f"结算单 {inv_id} 明细生成触发失败: {e}")

    return json(
        {
            "code": 0,
            "message": f"批量生成完成：成功 {result['success_count']} 个，跳过 {len(result['skipped'])} 个",
            "data": result,
        }
    )


@billing_bp.post("/invoices/generate-batch/export")
@auth_required
@require_permission("billing:invoice_export")
async def export_batch_generate_result(request: Request):
    """导出批量生成结果明细为 Excel（成功 + 跳过合并一个工作表）

    批量生成结果仅存在于 generate-batch 的响应中、未落库，故由前端回传
    generated/skipped 两个数组，本端点只负责组装 Excel，不查库。

    Body:
    {
        "generated": [{"customer_id": 1, "name": "A", "invoice_id": 10,
                       "invoice_no": "INV...", "total_amount": 100.0}],
        "skipped": [{"customer_id": 2, "name": "B", "reason": "无用量数据"}]
    }
    """
    data = request.json or {}
    generated = data.get("generated") or []
    skipped = data.get("skipped") or []

    records = [
        {
            "生成结果": "成功",
            "客户ID": item.get("customer_id"),
            "客户名称": item.get("name"),
            "结算单号": item.get("invoice_no"),
            "总金额": item.get("total_amount"),
            "跳过原因": "",
        }
        for item in generated
    ] + [
        {
            "生成结果": "跳过",
            "客户ID": item.get("customer_id"),
            "客户名称": item.get("name"),
            "结算单号": "",
            "总金额": "",
            "跳过原因": item.get("reason"),
        }
        for item in skipped
    ]
    # excel_response 对空 records 返回 40002「没有找到符合条件的数据」，
    # 前端按钮禁用兜底；本端点不写审计（与 export_invoices / export_roles 只读导出一致）
    return await asyncio.to_thread(excel_response, records, "批量生成结果", "批量生成结果")


@billing_bp.post("/invoices/generate")
@auth_required
@require_permission("billing:invoice_generate")
async def generate_invoice(request: Request):
    """
    生成结算单

    Body:
    {
        "customer_id": 1,
        "period_start": "2026-03-01",
        "period_end": "2026-03-31",
        "items": [
            {"device_type": "X", "layer_type": "single", "quantity": 100, "unit_price": 10}
        ]
    }

    注意：如果未提供 items，系统会自动根据客户的计费规则和用量数据生成。
    """
    db: AsyncSession = request.ctx.db_session
    data = request.json
    user = get_current_user(request)

    # 参数校验：customer_id 必填（先于权限校验，缺参返回 400 而非 KeyError→500 / 误报 403）
    if not data.get("customer_id"):
        return json(
            {"code": ErrorCodes.MISSING_PARAMETER, "message": "客户 ID 不能为空"},
            status=400,
        )

    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可为自己负责的客户生成结算单
    scope_user_id = await customer_scope_user_id(request)
    if scope_user_id is not None:
        from sqlalchemy import select as sa_select

        from ...models.customers import Customer

        cust = (
            await db.execute(
                sa_select(Customer).where(
                    Customer.id == data["customer_id"],
                    Customer.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if cust is None or not (
            cust.manager_id == scope_user_id or cust.sales_manager_id == scope_user_id
        ):
            return json(
                {"code": ErrorCodes.FORBIDDEN, "message": "无权访问该客户"},
                status=403,
            )

    # 日期转换：前端本地日期 → UTC datetime 范围
    period_start, period_end = local_date_range_to_utc(data["period_start"], data["period_end"])

    # 区分"未提供 items"和"items 为空列表"
    if "items" not in data:
        # 未提供 items，自动根据计费规则 + 用量计算
        try:
            items, _ = await invoice_service.calculate_items_from_rules(
                customer_id=data["customer_id"],
                period_start=period_start,
                period_end=period_end,
            )
        except TierFormatError as e:
            # 与 calculate-items 一致：阶梯配置非法时返回业务错误码而非 500
            return json(
                {"code": ErrorCodes.INVALID_FORMAT, "message": f"阶梯配置格式错误：{e}"},
                status=400,
            )
        if not items:
            return json(
                {
                    "code": 40002,
                    "message": "该客户在结算周期内无用量数据或无匹配的计费规则",
                },
                status=400,
            )
    elif not data["items"]:
        # 显式传入空列表，拒绝
        return json(
            {
                "code": 40001,
                "message": "结算项不能为空",
            },
            status=400,
        )
    else:
        items = data["items"]
    try:
        invoice = await invoice_service.generate_invoice(
            customer_id=data["customer_id"],
            period_start=period_start,
            period_end=period_end,
            items=items,
            created_by=user["user_id"] if user else 1,
        )
    except ValueError as e:
        # F5：周期重叠等业务校验失败（文案含已有单号）
        return json({"code": ErrorCodes.BAD_REQUEST, "message": str(e)}, status=400)

    # 结算单生成后清除相关缓存
    await cache_service.invalidate_billing_cache()

    # 触发明细文件异步生成
    await _trigger_detail_generation(request, invoice.id)  # pyright: ignore[reportArgumentType]

    return json(
        {
            "code": 0,
            "message": "生成成功",
            "data": {
                "id": invoice.id,
                "invoice_no": invoice.invoice_no,
                "total_amount": float(invoice.total_amount),  # pyright: ignore[reportArgumentType]
            },
        },
        status=201,
    )


@billing_bp.put("/invoices/<invoice_id:int>/discount")
@auth_required
@require_permission("billing:discount_apply")
async def apply_discount(request: Request, invoice_id: int):
    """
    应用/修改减免

    Body:
    {
        "discount_amount": 500.00,
        "discount_reason": "大客户优惠",
        "discount_attachment": "/uploads/proof.xlsx"
    }

    允许在 draft / pending_ops / pending_sales 状态下修改。
    （审批通过后 pending_customer 及审批节点 pending_discount_approval 均不可改，避免绕过审批）
    """
    db: AsyncSession = request.ctx.db_session
    data = request.json
    user = get_current_user(request)

    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    # 获取修改前的值（用于审计日志）
    invoice_before = await invoice_service.get_invoice_by_id(invoice_id)
    if not invoice_before:
        return json({"code": 40401, "message": "结算单不存在"}, status=404)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可操作自己负责客户的结算单
    denied = await _ensure_invoice_scope(request, invoice_before)
    if denied is not None:
        return denied

    old_discount = (
        float(invoice_before.discount_amount)
        if invoice_before and invoice_before.discount_amount
        else 0
    )
    old_reason = invoice_before.discount_reason if invoice_before else ""

    success, message = await invoice_service.apply_discount(
        invoice_id=invoice_id,
        discount_amount=Decimal(str(data.get("discount_amount", 0))),
        discount_reason=data.get("discount_reason", ""),
        discount_attachment=data.get("discount_attachment"),
        applied_by=user.get("user_id") if user else None,
    )

    if not success:
        return json({"code": 40001, "message": message}, status=400)

    # 结算单减免后清除相关缓存
    await cache_service.invalidate_billing_cache()

    # 记录审计日志（每次修改都产生记录）
    await create_audit_entry(
        db_session=db,
        user_id=user.get("user_id") if user else None,
        action="apply_discount",
        module="billing",
        record_id=invoice_id,
        record_type="invoice",
        changes={
            "old": {"discount_amount": old_discount, "discount_reason": old_reason},
            "new": {
                "discount_amount": float(data.get("discount_amount", 0)),
                "discount_reason": data.get("discount_reason", ""),
                "discount_attachment": data.get("discount_attachment"),
            },
        },
        operation_type="standard",
        ip_address=request.headers.get(
            "x-real-ip", request.headers.get("x-forwarded-for", request.ip)
        ),
        auto_commit=True,
    )

    # 返回更新后的 invoice 数据
    invoice_after = await invoice_service.get_invoice_by_id(invoice_id)
    if invoice_after is None:
        return json({"code": ErrorCodes.NOT_FOUND, "message": "结算单不存在"}, status=404)

    # 如果明细文件已生成，重新生成以更新合计 sheet 中的减免相关数值
    if invoice_after.detail_file_status == "completed":
        try:
            await _trigger_detail_generation(request, invoice_id)
        except Exception:
            pass  # 重新生成失败不影响减免修改结果

    return json(
        {
            "code": 0,
            "message": message,
            "data": {
                "id": invoice_after.id,
                "discount_amount": float(invoice_after.discount_amount)
                if invoice_after.discount_amount
                else 0,
                "discount_reason": invoice_after.discount_reason,
                "discount_attachment": invoice_after.discount_attachment,
                "discount_applied_at": invoice_after.discount_applied_at,
                "final_amount": float(
                    invoice_after.total_amount - (invoice_after.discount_amount or 0)
                ),
                "status": invoice_after.status,
            },
        }
    )


@billing_bp.delete("/invoices/<invoice_id:int>/discount")
@auth_required
@require_permission("billing:discount_apply")
async def remove_discount(request: Request, invoice_id: int):
    """移除减免（清空减免金额/说明/附件及减免审批痕迹）

    允许状态与修改减免一致：draft / pending_ops / pending_sales /
    pending_discount_approval。审批节点移除视为撤回减免申请，
    按正向分流退回确认节点（销售确认/运营确认/草稿）。
    """
    db: AsyncSession = request.ctx.db_session
    user = get_current_user(request)

    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    invoice_before = await invoice_service.get_invoice_by_id(invoice_id)
    if not invoice_before:
        return json({"code": ErrorCodes.NOT_FOUND, "message": "结算单不存在"}, status=404)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可操作自己负责客户的结算单
    denied = await _ensure_invoice_scope(request, invoice_before)
    if denied is not None:
        return denied

    old_snapshot = {
        "status": invoice_before.status,
        "discount_amount": float(invoice_before.discount_amount)
        if invoice_before.discount_amount
        else 0,
        "discount_reason": invoice_before.discount_reason,
        "discount_attachment": invoice_before.discount_attachment,
    }

    success, message = await invoice_service.remove_discount(
        invoice_id=invoice_id,
        applied_by=user.get("user_id") if user else None,
    )

    if not success:
        return json({"code": 40001, "message": message}, status=400)

    # 结算单减免后清除相关缓存
    await cache_service.invalidate_billing_cache()

    invoice_after = await invoice_service.get_invoice_by_id(invoice_id)
    if invoice_after is None:
        return json({"code": ErrorCodes.NOT_FOUND, "message": "结算单不存在"}, status=404)

    await create_audit_entry(
        db_session=db,
        user_id=user.get("user_id") if user else None,
        action="remove_discount",
        module="billing",
        record_id=invoice_id,
        record_type="invoice",
        changes={
            "old": old_snapshot,
            "new": {
                "status": invoice_after.status,
                "discount_amount": 0,
                "discount_reason": None,
                "discount_attachment": None,
            },
        },
        operation_type="standard",
        ip_address=request.headers.get(
            "x-real-ip", request.headers.get("x-forwarded-for", request.ip)
        ),
        auto_commit=True,
    )

    # 如果明细文件已生成，重新生成以更新合计 sheet 中的减免相关数值
    if invoice_after.detail_file_status == "completed":
        try:
            await _trigger_detail_generation(request, invoice_id)
        except Exception:
            pass  # 重新生成失败不影响减免移除结果

    return json(
        {
            "code": 0,
            "message": message,
            "data": {
                "id": invoice_after.id,
                "discount_amount": 0,
                "discount_reason": None,
                "discount_attachment": None,
                "discount_applied_at": None,
                "final_amount": float(invoice_after.total_amount),
                "status": invoice_after.status,
            },
        }
    )


@billing_bp.put("/invoices/<invoice_id:int>/settlement-account")
@auth_required
@require_permission("billing:edit")
async def update_settlement_account(request: Request, invoice_id: int):
    """
    修改结算单的结算账户（代扣余额对象）

    Body:
    {
        "settlement_account_id": 123  // null=清空（用客户自身余额）
    }

    仅允许在 draft / pending_ops / pending_sales / pending_discount_approval /
    pending_customer 状态下修改；
    客户确认后锁定（扣款以结算单上标记的结算账户为准）。
    """
    db: AsyncSession = request.ctx.db_session
    data = request.json
    user = get_current_user(request)

    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    invoice_before = await invoice_service.get_invoice_by_id(invoice_id)
    if not invoice_before:
        return json({"code": 40401, "message": "结算单不存在"}, status=404)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可操作自己负责客户的结算单
    denied = await _ensure_invoice_scope(request, invoice_before)
    if denied is not None:
        return denied

    settlement_account_id = data.get("settlement_account_id")
    if settlement_account_id is not None:
        try:
            settlement_account_id = int(settlement_account_id)
        except (TypeError, ValueError):
            return json(
                {"code": ErrorCodes.INVALID_FORMAT, "message": "结算账户客户ID格式不正确"},
                status=400,
            )

    success, message = await invoice_service.update_settlement_account(
        invoice_id=invoice_id,
        settlement_account_id=settlement_account_id,
    )

    if not success:
        return json({"code": 40001, "message": message}, status=400)

    # 结算单结算账户变更后清除相关缓存
    await cache_service.invalidate_billing_cache()

    await create_audit_entry(
        db_session=db,
        user_id=user.get("user_id") if user else None,
        action="update_settlement_account",
        module="billing",
        record_id=invoice_id,
        record_type="invoice",
        changes={
            "old": {"settlement_account_id": invoice_before.settlement_account_id},
            "new": {"settlement_account_id": settlement_account_id},
        },
        operation_type="standard",
        ip_address=request.headers.get(
            "x-real-ip", request.headers.get("x-forwarded-for", request.ip)
        ),
        auto_commit=True,
    )

    invoice_after = await invoice_service.get_invoice_by_id(invoice_id)
    if invoice_after is None:
        return json({"code": ErrorCodes.NOT_FOUND, "message": "结算单不存在"}, status=404)

    return json(
        {
            "code": 0,
            "message": message,
            "data": {
                "id": invoice_after.id,
                "settlement_account_id": invoice_after.settlement_account_id,
                "settlement_account_name": (
                    invoice_after.settlement_account.name
                    if invoice_after.settlement_account
                    else None
                ),
            },
        }
    )


@billing_bp.post("/invoices/<invoice_id:int>/submit")
@auth_required
@require_permission("billing:invoice_submit")
async def submit_invoice(request: Request, invoice_id: int):
    """提交结算单（商务确认）

    Body (可选减免信息):
    {
        "discount_amount": 500.00,
        "discount_reason": "大客户优惠",
        "discount_attachment": "/uploads/proof.xlsx"
    }
    """
    db: AsyncSession = request.ctx.db_session
    data = request.json or {}
    user = get_current_user(request)
    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可操作自己负责客户的结算单
    invoice_scope = await invoice_service.get_invoice_by_id(invoice_id)
    if not invoice_scope:
        return json({"code": 40401, "message": "结算单不存在"}, status=404)
    denied = await _ensure_invoice_scope(request, invoice_scope)
    if denied is not None:
        return denied

    # 如果传入了减免信息，先应用减免
    if "discount_amount" in data and data["discount_amount"]:
        discount_success, discount_msg = await invoice_service.apply_discount(
            invoice_id=invoice_id,
            discount_amount=Decimal(str(data["discount_amount"])),
            discount_reason=data.get("discount_reason", ""),
            discount_attachment=data.get("discount_attachment"),
            applied_by=user.get("user_id") if user else None,
        )
        if not discount_success:
            return json({"code": 40001, "message": discount_msg}, status=400)

    # 获取提交前状态
    invoice_before = await invoice_service.get_invoice_by_id(invoice_id)
    status_before = invoice_before.status if invoice_before else None

    success, message = await invoice_service.submit_invoice(
        invoice_id=invoice_id,
        approver_id=user["user_id"] if user else 1,
    )

    if not success:
        return json({"code": 40001, "message": message}, status=400)

    # 获取提交后状态
    invoice_after = await invoice_service.get_invoice_by_id(invoice_id)

    # 结算单提交后清除相关缓存
    await cache_service.invalidate_billing_cache()

    # 如果传入了减免信息且明细文件已生成，重新生成以更新合计 sheet 中的减免相关数值
    if (
        "discount_amount" in data
        and data["discount_amount"]
        and invoice_after
        and invoice_after.detail_file_status == "completed"  # pyright: ignore[reportOptionalMemberAccess]
    ):
        try:
            await _trigger_detail_generation(request, invoice_id)
        except Exception:
            pass  # 重新生成失败不影响提交结果

    # 记录审计日志
    await create_audit_entry(
        db_session=db,
        user_id=user.get("user_id") if user else None,
        action="submit",
        module="billing",
        record_id=invoice_id,
        record_type="invoice",
        changes={
            "before": {"status": status_before},
            "after": {"status": invoice_after.status if invoice_after else None},
        },
        operation_type="standard",
        ip_address=request.headers.get(
            "x-real-ip", request.headers.get("x-forwarded-for", request.ip)
        ),
        auto_commit=True,
    )

    return json({"code": 0, "message": message})


@billing_bp.post("/invoices/<invoice_id:int>/confirm")
@auth_required
@require_permission("billing:confirm")
async def confirm_invoice(request: Request, invoice_id: int):
    """客户确认结算单（第三步，线下确认后线上录入）

    确认后系统自动执行余额扣款，成功则进入 completed。
    """
    db: AsyncSession = request.ctx.db_session
    user = get_current_user(request)
    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    # 获取确认前状态
    invoice_before = await invoice_service.get_invoice_by_id(invoice_id)
    if not invoice_before:
        return json({"code": 40401, "message": "结算单不存在"}, status=404)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可操作自己负责客户的结算单
    denied = await _ensure_invoice_scope(request, invoice_before)
    if denied is not None:
        return denied

    status_before = invoice_before.status if invoice_before else None

    success, message = await invoice_service.confirm_invoice(
        invoice_id=invoice_id,
        user_id=user["user_id"] if user else 1,
    )

    if not success:
        return json({"code": 40001, "message": message}, status=400)

    # 获取确认后状态
    invoice_after = await invoice_service.get_invoice_by_id(invoice_id)

    # 结算单确认后清除相关缓存
    await cache_service.invalidate_billing_cache()

    # 记录审计日志
    await create_audit_entry(
        db_session=db,
        user_id=user.get("user_id") if user else None,
        action="confirm",
        module="billing",
        record_id=invoice_id,
        record_type="invoice",
        changes={
            "before": {"status": status_before},
            "after": {"status": invoice_after.status if invoice_after else None},
        },
        operation_type="standard",
        ip_address=request.headers.get(
            "x-real-ip", request.headers.get("x-forwarded-for", request.ip)
        ),
        auto_commit=True,
    )

    return json({"code": 0, "message": message})


@billing_bp.post("/invoices/<invoice_id:int>/confirm-ops")
@auth_required
@require_permission("billing:ops_approve")
async def confirm_ops(request: Request, invoice_id: int):
    """运营经理确认结算单（第一步）"""
    db: AsyncSession = request.ctx.db_session
    user = get_current_user(request)
    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    invoice_before = await invoice_service.get_invoice_by_id(invoice_id)
    if not invoice_before:
        return json({"code": 40401, "message": "结算单不存在"}, status=404)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可操作自己负责客户的结算单
    denied = await _ensure_invoice_scope(request, invoice_before)
    if denied is not None:
        return denied

    status_before = invoice_before.status if invoice_before else None

    success, message = await invoice_service.confirm_ops(
        invoice_id=invoice_id,
        user_id=user["user_id"] if user else 1,
    )

    if not success:
        return json({"code": 40001, "message": message}, status=400)

    invoice_after = await invoice_service.get_invoice_by_id(invoice_id)
    await cache_service.invalidate_billing_cache()

    await create_audit_entry(
        db_session=db,
        user_id=user.get("user_id") if user else None,
        action="confirm_ops",
        module="billing",
        record_id=invoice_id,
        record_type="invoice",
        changes={
            "before": {"status": status_before},
            "after": {"status": invoice_after.status if invoice_after else None},
        },
        operation_type="standard",
        ip_address=request.headers.get(
            "x-real-ip", request.headers.get("x-forwarded-for", request.ip)
        ),
        auto_commit=True,
    )

    return json({"code": 0, "message": message})


@billing_bp.post("/invoices/<invoice_id:int>/confirm-sales")
@auth_required
@require_permission("billing:sales_approve")
async def confirm_sales(request: Request, invoice_id: int):
    """销售经理确认结算单（第二步）"""
    db: AsyncSession = request.ctx.db_session
    user = get_current_user(request)
    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    invoice_before = await invoice_service.get_invoice_by_id(invoice_id)
    if not invoice_before:
        return json({"code": 40401, "message": "结算单不存在"}, status=404)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可操作自己负责客户的结算单
    denied = await _ensure_invoice_scope(request, invoice_before)
    if denied is not None:
        return denied

    status_before = invoice_before.status if invoice_before else None

    success, message = await invoice_service.confirm_sales(
        invoice_id=invoice_id,
        user_id=user["user_id"] if user else 1,
    )

    if not success:
        return json({"code": 40001, "message": message}, status=400)

    invoice_after = await invoice_service.get_invoice_by_id(invoice_id)
    await cache_service.invalidate_billing_cache()

    await create_audit_entry(
        db_session=db,
        user_id=user.get("user_id") if user else None,
        action="confirm_sales",
        module="billing",
        record_id=invoice_id,
        record_type="invoice",
        changes={
            "before": {"status": status_before},
            "after": {"status": invoice_after.status if invoice_after else None},
        },
        operation_type="standard",
        ip_address=request.headers.get(
            "x-real-ip", request.headers.get("x-forwarded-for", request.ip)
        ),
        auto_commit=True,
    )

    return json({"code": 0, "message": message})


@billing_bp.post("/invoices/<invoice_id:int>/approve-discount")
@auth_required
@require_permission("billing:discount_approve")
async def approve_discount(request: Request, invoice_id: int):
    """减免审批通过

    仅 pending_discount_approval 状态可审批；审批意见（comment）可选。

    Body:
    {
        "comment": "同意减免"  // 可选
    }
    """
    db: AsyncSession = request.ctx.db_session
    user = get_current_user(request)
    data = request.json or {}
    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    invoice_before = await invoice_service.get_invoice_by_id(invoice_id)
    if not invoice_before:
        return json({"code": 40401, "message": "结算单不存在"}, status=404)

    status_before = invoice_before.status

    comment = data.get("comment")
    success, message = await invoice_service.approve_discount(
        invoice_id=invoice_id,
        user_id=user["user_id"] if user else 1,
        comment=comment,
    )

    if not success:
        return json({"code": 40001, "message": message}, status=400)

    invoice_after = await invoice_service.get_invoice_by_id(invoice_id)
    await cache_service.invalidate_billing_cache()

    await create_audit_entry(
        db_session=db,
        user_id=user.get("user_id") if user else None,
        action="approve_discount",
        module="billing",
        record_id=invoice_id,
        record_type="invoice",
        changes={
            "before": {"status": status_before, "comment": comment},
            "after": {"status": invoice_after.status if invoice_after else None},
        },
        operation_type="standard",
        ip_address=request.headers.get(
            "x-real-ip", request.headers.get("x-forwarded-for", request.ip)
        ),
        auto_commit=True,
    )

    return json({"code": 0, "message": message})


@billing_bp.post("/invoices/<invoice_id:int>/reject-discount")
@auth_required
@require_permission("billing:discount_approve")
async def reject_discount(request: Request, invoice_id: int):
    """减免审批驳回

    仅 pending_discount_approval 状态可驳回；驳回理由（comment）必填。
    驳回后退回销售/运营确认阶段重新走流程。

    Body:
    {
        "comment": "减免幅度超出授权范围"  // 必填
    }
    """
    db: AsyncSession = request.ctx.db_session
    user = get_current_user(request)
    data = request.json or {}
    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    comment = (data.get("comment") or "").strip()
    if not comment:
        return json({"code": 40001, "message": "驳回必须填写理由"}, status=400)

    invoice_before = await invoice_service.get_invoice_by_id(invoice_id)
    if not invoice_before:
        return json({"code": 40401, "message": "结算单不存在"}, status=404)

    status_before = invoice_before.status

    success, message = await invoice_service.reject_discount(
        invoice_id=invoice_id,
        user_id=user["user_id"] if user else 1,
        comment=comment,
    )

    if not success:
        return json({"code": 40001, "message": message}, status=400)

    invoice_after = await invoice_service.get_invoice_by_id(invoice_id)
    await cache_service.invalidate_billing_cache()

    await create_audit_entry(
        db_session=db,
        user_id=user.get("user_id") if user else None,
        action="reject_discount",
        module="billing",
        record_id=invoice_id,
        record_type="invoice",
        changes={
            "before": {"status": status_before, "comment": comment},
            "after": {"status": invoice_after.status if invoice_after else None},
        },
        operation_type="standard",
        ip_address=request.headers.get(
            "x-real-ip", request.headers.get("x-forwarded-for", request.ip)
        ),
        auto_commit=True,
    )

    return json({"code": 0, "message": message})


@billing_bp.post("/invoices/<invoice_id:int>/rollback")
@auth_required
async def rollback_invoice(request: Request, invoice_id: int):
    """回退至上一步审核（理由必填）

    pending_ops → draft（billing:ops_approve + 客户指定运营经理身份）；
    pending_sales → pending_ops（billing:sales_approve + 客户指定销售经理身份）；
    pending_customer → pending_sales（billing:confirm，与客户确认同口径，无身份校验）。

    权限点随结算单当前状态变化，故不走 require_permission 装饰器，
    由 ensure_permission 按当前节点动态校验（见 test_permission_drift.py 豁免登记）。

    Body: { "comment": "回退理由（必填）" }
    """
    db: AsyncSession = request.ctx.db_session
    user = get_current_user(request)
    data = request.json or {}
    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    comment = (data.get("comment") or "").strip()
    if not comment:
        return json({"code": 40001, "message": "回退必须填写理由"}, status=400)

    invoice_before = await invoice_service.get_invoice_by_id(invoice_id)
    if not invoice_before:
        return json({"code": ErrorCodes.NOT_FOUND, "message": "结算单不存在"}, status=404)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可操作自己负责客户的结算单
    denied = await _ensure_invoice_scope(request, invoice_before)
    if denied is not None:
        return denied

    rollback_permission = {
        "pending_ops": "billing:ops_approve",
        "pending_sales": "billing:sales_approve",
        "pending_customer": "billing:confirm",
    }.get(invoice_before.status)  # pyright: ignore[reportArgumentType]
    if rollback_permission is None:
        return json(
            {"code": 40001, "message": f"当前状态（{invoice_before.status}）不支持回退"},
            status=400,
        )

    denied = await ensure_permission(request, rollback_permission)
    if denied is not None:
        return denied

    success, message = await invoice_service.rollback_invoice(
        invoice_id=invoice_id,
        user_id=user["user_id"] if user else 1,
        comment=comment,
    )
    if not success:
        return json({"code": 40001, "message": message}, status=400)

    invoice_after = await invoice_service.get_invoice_by_id(invoice_id)
    await cache_service.invalidate_billing_cache()

    await create_audit_entry(
        db_session=db,
        user_id=user.get("user_id") if user else None,
        action="rollback",
        module="billing",
        record_id=invoice_id,
        record_type="invoice",
        changes={
            "before": {"status": invoice_before.status, "comment": comment},
            "after": {"status": invoice_after.status if invoice_after else None},
        },
        operation_type="standard",
        ip_address=request.headers.get(
            "x-real-ip", request.headers.get("x-forwarded-for", request.ip)
        ),
        auto_commit=True,
    )

    return json({"code": 0, "message": message})


@billing_bp.post("/invoices/<invoice_id:int>/retry-deduction")
@auth_required
@require_permission("billing:confirm")
async def retry_deduction(request: Request, invoice_id: int):
    """重试扣款（客户确认后扣款失败时手动重试）"""
    db: AsyncSession = request.ctx.db_session
    user = get_current_user(request)
    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    invoice_before = await invoice_service.get_invoice_by_id(invoice_id)
    if not invoice_before:
        return json({"code": 40401, "message": "结算单不存在"}, status=404)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可操作自己负责客户的结算单
    denied = await _ensure_invoice_scope(request, invoice_before)
    if denied is not None:
        return denied

    status_before = invoice_before.status if invoice_before else None

    success, message = await invoice_service.retry_deduction(
        invoice_id=invoice_id,
        user_id=user.get("user_id") if user else 1,  # pyright: ignore[reportArgumentType]
    )

    if not success:
        return json({"code": 40001, "message": message}, status=400)

    invoice_after = await invoice_service.get_invoice_by_id(invoice_id)
    await cache_service.invalidate_billing_cache()

    await create_audit_entry(
        db_session=db,
        user_id=user.get("user_id") if user else None,
        action="retry_deduction",
        module="billing",
        record_id=invoice_id,
        record_type="invoice",
        changes={
            "before": {"status": status_before},
            "after": {"status": invoice_after.status if invoice_after else None},
        },
        operation_type="standard",
        ip_address=request.headers.get(
            "x-real-ip", request.headers.get("x-forwarded-for", request.ip)
        ),
        auto_commit=True,
    )

    return json({"code": 0, "message": message})


@billing_bp.post("/invoices/<invoice_id:int>/cancel")
@auth_required
@require_permission("billing:invoice_submit")
async def cancel_invoice_route(request: Request, invoice_id: int):
    """取消结算单"""
    db: AsyncSession = request.ctx.db_session
    user = get_current_user(request)
    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    # 获取取消前状态
    invoice_before = await invoice_service.get_invoice_by_id(invoice_id)
    if not invoice_before:
        return json({"code": 40401, "message": "结算单不存在"}, status=404)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可操作自己负责客户的结算单
    denied = await _ensure_invoice_scope(request, invoice_before)
    if denied is not None:
        return denied

    status_before = invoice_before.status if invoice_before else None

    success, message = await invoice_service.cancel_invoice(
        invoice_id=invoice_id,
        user_id=user["user_id"] if user else None,  # pyright: ignore[reportArgumentType]
    )

    if not success:
        return json({"code": 40001, "message": message}, status=400)

    # 获取取消后状态
    invoice_after = await invoice_service.get_invoice_by_id(invoice_id)

    # 结算单取消后清除相关缓存
    await cache_service.invalidate_billing_cache()

    # 记录审计日志
    await create_audit_entry(
        db_session=db,
        user_id=user.get("user_id") if user else None,
        action="cancel",
        module="billing",
        record_id=invoice_id,
        record_type="invoice",
        changes={
            "before": {"status": status_before},
            "after": {"status": invoice_after.status if invoice_after else None},
        },
        operation_type="standard",
        ip_address=request.headers.get(
            "x-real-ip", request.headers.get("x-forwarded-for", request.ip)
        ),
        auto_commit=True,
    )

    return json({"code": 0, "message": message})


@billing_bp.delete("/invoices/<invoice_id:int>")
@auth_required
@require_permission("billing:delete")
async def delete_invoice(request: Request, invoice_id: int):
    """删除结算单"""
    db: AsyncSession = request.ctx.db_session
    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可删除自己负责客户的结算单
    invoice = await invoice_service.get_invoice_by_id(invoice_id)
    if not invoice:
        return json({"code": 40401, "message": "结算单不存在"}, status=404)
    denied = await _ensure_invoice_scope(request, invoice)
    if denied is not None:
        return denied

    success = await invoice_service.delete_invoice(invoice_id)

    if not success:
        return json({"code": 40401, "message": "结算单不存在"}, status=404)

    # 结算单删除后清除相关缓存
    await cache_service.invalidate_billing_cache()

    return json({"code": 0, "message": "删除成功"})


def _build_invoices_excel(invoices: Sequence[Any]) -> bytes:
    """在独立线程中完成结算单导出的 Excel 组装（纯 CPU，避免阻塞事件循环）。

    时间列一律按 CST 墙钟输出，不做裸 isoformat：
    - period_start / period_end 是 timestamptz（DB 存 UTC）→ utc_to_cst_date_str
    - created_at 是 timestamp without time zone（PG 会话时区写入的 CST 墙钟）
      → naive_cst_datetime_str，不能再 astimezone（否则再偏 8 小时）
    """
    wb = Workbook()
    ws = wb.active
    assert ws is not None  # 新建 Workbook 必有活动工作表
    ws.title = "结算单导出"

    # 定义样式
    header_font = Font(bold=True, color="FFFFFF", size=11)
    header_fill = PatternFill(start_color="1F2937", end_color="1F2937", fill_type="solid")
    header_alignment = Alignment(horizontal="center", vertical="center")
    cell_alignment = Alignment(horizontal="left", vertical="center")
    thin_border = Border(
        left=Side(style="thin"),
        right=Side(style="thin"),
        top=Side(style="thin"),
        bottom=Side(style="thin"),
    )

    # 表头
    # 第 2 列必须是 company_id（客户编号）：导入端以它为主键列解析客户。
    # 导出若只给「客户名称」，用户拿导出文件回灌必然报
    # 「缺少必填列：company_id, period_start, period_end, total_amount」——
    # 文件本身没问题，却让用户以为文件损坏。与 balances/pricing-rules 导出
    # 的 company_id 约定保持一致（中文展示名仍保留，导入端做列名别名归一）。
    headers = [
        "结算单号",
        "company_id",
        "客户名称",
        "周期开始",
        "周期结束",
        "总金额",
        "减免金额",
        "最终金额",
        "状态",
        "创建时间",
    ]

    # 写入表头
    for col_num, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col_num, value=header)  # pyright: ignore[reportOptionalMemberAccess]
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_alignment
        cell.border = thin_border

    # 设置列宽
    column_widths = [20, 12, 30, 12, 12, 12, 12, 12, 18, 20]
    for col_num, width in enumerate(column_widths, 1):
        ws.column_dimensions[get_column_letter(col_num)].width = width  # pyright: ignore[reportOptionalMemberAccess]

    # 写入数据
    status_map = {
        "draft": "草稿",
        "pending_ops": "待运营经理确认",
        "pending_sales": "待销售经理确认",
        "pending_discount_approval": "待减免审批",
        "pending_customer": "待客户确认",
        "customer_confirmed": "客户已确认",
        "completed": "已结算",
        "cancelled": "已取消",
    }

    for row_num, invoice in enumerate(invoices, 2):
        # 获取客户名称（通过关联或查询）
        customer_name = (
            invoice.customer.name if hasattr(invoice, "customer") and invoice.customer else "未知"
        )

        row_data = [
            invoice.invoice_no,
            # 客户编号（导入主键列）：与导入模板的 company_id 对齐，使导出文件可回灌
            invoice.customer.company_id if invoice.customer else None,
            customer_name,
            utc_to_cst_date_str(invoice.period_start) or "",
            utc_to_cst_date_str(invoice.period_end) or "",
            float(invoice.total_amount),  # pyright: ignore[reportArgumentType]
            float(invoice.discount_amount) if invoice.discount_amount else 0,  # pyright: ignore[reportArgumentType, reportGeneralTypeIssues]
            float(invoice.total_amount - (invoice.discount_amount or 0)),  # pyright: ignore[reportArgumentType]
            status_map.get(invoice.status, invoice.status),  # pyright: ignore[reportCallIssue, reportArgumentType]
            naive_cst_datetime_str(invoice.created_at) or "",
        ]

        for col_num, value in enumerate(row_data, 1):
            cell = ws.cell(row=row_num, column=col_num, value=value)  # pyright: ignore[reportOptionalMemberAccess]
            # 防御公式注入：invoice_no / customer_name 等文本字段若以 = + - @ 开头，
            # 会被 openpyxl 当作公式存储，导出文件在 Excel 打开时可能执行恶意公式。
            _write_cell_text_safe(cell, value)
            cell.alignment = cell_alignment
            cell.border = thin_border

    # 添加统计信息行
    total_row = len(invoices) + 2
    ws.cell(row=total_row, column=1, value=f"共 {len(invoices)} 条记录")  # pyright: ignore[reportOptionalMemberAccess]
    ws.cell(  # pyright: ignore[reportOptionalMemberAccess]
        row=total_row,
        column=6,
        value=f"总金额：{sum(float(inv.total_amount) for inv in invoices):.2f}",  # pyright: ignore[reportArgumentType]
    )
    ws.cell(  # pyright: ignore[reportOptionalMemberAccess]
        row=total_row,
        column=8,
        value=f"最终总额：{sum(float(inv.total_amount - (inv.discount_amount or 0)) for inv in invoices):.2f}",  # pyright: ignore[reportArgumentType]
    )

    # 保存到内存
    output = BytesIO()
    wb.save(output)
    return output.getvalue()


@billing_bp.get("/invoices/export")
@auth_required
@require_permission("billing:invoice_export")
async def export_invoices(request: Request):
    """
    导出结算单为 Excel 文件

    查询参数（与列表接口同一口径，共用服务层筛选条件）:
    - customer_id: 客户 ID（可选）
    - keyword: 客户名称模糊搜索（可选）
    - status: 结算单状态（可选）
    - period_month: 周期开始日所在月份 YYYY-MM（可选）
    - industry_type / erp_system / manager_id / sales_manager_id（可选）

    响应:
    - Excel 文件下载
    """
    from ...models.billing import InvoiceStatus

    # 获取数据库会话
    db: AsyncSession = request.ctx.db_session
    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    # 获取查询参数
    customer_id = int(request.args.get("customer_id")) if request.args.get("customer_id") else None
    keyword = request.args.get("keyword")
    status = request.args.get("status")
    industry_type = request.args.get("industry_type")
    erp_system = request.args.get("erp_system")
    manager_id = int(request.args.get("manager_id")) if request.args.get("manager_id") else None
    sales_manager_id = (
        int(request.args.get("sales_manager_id")) if request.args.get("sales_manager_id") else None
    )

    # 月份筛选：与列表一致，只接受 YYYY-MM，语义为周期开始日所在 CST 自然月
    period_month_raw = (request.args.get("period_month") or "").strip()
    period_month = None
    if period_month_raw:
        try:
            period_month = date.fromisoformat(f"{period_month_raw}-01")
        except ValueError:
            return json(
                {"code": 40001, "message": "月份格式错误，应为 YYYY-MM"},
                status=400,
            )

    if status:
        # 验证状态值
        valid_statuses = [s.value for s in InvoiceStatus]
        if status not in valid_statuses:
            return json(
                {
                    "code": 40001,
                    "message": f"无效的状态值，有效值：{', '.join(valid_statuses)}",
                },
                status=400,
            )

    # 数据可见性（服务端强制）：无 customers:view_all 时导出仅限当前用户负责客户的结算单
    scope_user_id = await customer_scope_user_id(request)

    # 与列表共用同一筛选口径，避免「列表筛了、导出却是全量」
    invoices = await invoice_service.get_invoices_for_export(
        customer_id=customer_id,
        keyword=keyword,
        status=status,
        period_month=period_month,
        industry_type=industry_type,
        erp_system=erp_system,
        manager_id=manager_id,
        sales_manager_id=sales_manager_id,
        mine_user_id=scope_user_id,
    )

    if not invoices:
        return json(
            {"code": 40002, "message": "没有找到符合条件的结算单"},
            status=400,
        )

    # Excel 组装是纯 CPU 工作，全量导出（无分页上限）下会阻塞事件循环，
    # 与 pricing/balances 导出一致移入线程；只访问 selectinload 预加载的 customer 属性。
    output = await asyncio.to_thread(_build_invoices_excel, invoices)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"结算单导出_{timestamp}.xlsx"

    # 返回文件
    return raw(
        output,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": _content_disposition(filename),
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


# ==================== 结算单导入 ====================


@billing_bp.post("/invoices/import")
@auth_required
@require_permission("billing:invoice_import")
async def import_invoices(request: Request):
    """
    Excel 批量导入外部/历史结算单

    Form:
    - file: Excel 文件 (.xlsx)

    Excel 列要求:
    - company_id (必填) - 客户编号
    - period_start (必填) - 账期开始 YYYY-MM-DD
    - period_end (必填) - 账期结束 YYYY-MM-DD
    - total_amount (必填) - 结算金额（元，≥0）
    - discount_amount (可选) - 减免金额（元，默认 0）
    - invoice_no (可选) - 结算单号，缺省自动生成

    导入的结算单统一为 draft（草稿）状态，不进入确认/付款流程。
    """
    import random
    import string

    import pandas as pd
    from sqlalchemy import select

    from ...models.billing import Invoice
    from ...models.customers import Customer

    files = request.files
    if "file" not in files:  # pyright: ignore[reportOperatorIssue]
        return json({"code": ErrorCodes.BAD_REQUEST, "message": "请上传 Excel 文件"}, status=400)

    excel_file = files["file"][0]  # pyright: ignore[reportOptionalSubscript]
    if not excel_file.name.endswith(".xlsx"):
        return json(
            {"code": ErrorCodes.INVALID_FORMAT, "message": "请上传 .xlsx 格式的文件"}, status=400
        )

    # 服务端体积上限兜底：前端虽限 20MB，但可被绕过；.xlsx 是 zip 容器，
    # 高压缩比/超大工作簿会在整体读入内存解析时造成内存耗尽（DoS）。在解析前
    # 拦截，上限与前端 ImportModal 的 20MB 口径一致（settings.max_file_size）。
    if len(excel_file.body) > settings.max_file_size:
        return json(
            {
                "code": ErrorCodes.BAD_REQUEST,
                "message": f"文件大小超过限制（最大 {settings.max_file_size // (1024 * 1024)}MB）",
            },
            status=400,
        )

    db: AsyncSession = request.ctx.db_session

    try:
        # 读取 Excel 文件（自动丢弃模板第 2 行的中文说明行）。
        # pd.read_excel 是 CPU+I/O 密集的同步调用，10MB xlsx 可阻塞事件循环数百毫秒至数秒，
        # 与 packages/pricing/imports 三处导入端点保持一致的 to_thread 处理。
        try:
            df = await asyncio.to_thread(read_import_dataframe, excel_file.body, "company_id")
        except Exception as e:
            # 客户端可控输入：损坏/伪 xlsx（BadZipFile 等）应返回可读的 400，而非 500
            logger.warning("结算单导入文件解析失败: %s", e)
            return json(
                {
                    "code": ErrorCodes.INVALID_FILE,
                    "message": "文件无法解析，请确认是有效的 .xlsx 文件（未加密、未损坏）",
                },
                status=400,
            )

        # 兼容「结算单导出」文件直接回灌：导出是中文展示列（周期开始/周期结束/
        # 总金额/减免金额），导入期待英文存储列（period_start/period_end/
        # total_amount/discount_amount）。统一别名后导出文件无需改写即可按同一
        # 校验路径处理（company_id 自 2026-10-25 起由导出端直接输出英文列名，
        # 此处仍映射中文列以兼容历史导出文件）。
        # 无法对齐的展示列（客户名称/最终金额/状态/创建时间）不参与导入：
        # status 固定 draft、invoice_no 缺省自动生成，属受控字段。
        df.rename(
            columns={
                "客户编号": "company_id",
                "周期开始": "period_start",
                "周期结束": "period_end",
                "总金额": "total_amount",
                "减免金额": "discount_amount",
                "结算单号": "invoice_no",
            },
            inplace=True,
        )

        # 必填列检查
        # company_id 允许缺列：旧版导出文件（2026-10-25 前）只有「客户名称」，
        # 用户手里已有的文件必须仍能回灌（行级回退按名称解析）。
        # 但客户标识必须至少有一个，否则无法确定结算单归属。
        required_columns = ["period_start", "period_end", "total_amount"]
        missing_columns = [col for col in required_columns if col not in df.columns]
        has_customer_key = "company_id" in df.columns or "客户名称" in df.columns
        if not has_customer_key:
            missing_columns = ["company_id"] + missing_columns
        if missing_columns:
            return json(
                {
                    "code": ErrorCodes.INVALID_FILE,
                    "message": f"Excel 缺少必填列：{', '.join(missing_columns)}",
                },
                status=400,
            )

        # 丢弃导出文件的统计行（`_build_invoices_excel` 追加的「共 N 条记录」行：
        # 结算单号列填统计文案、其余列为 NaN/统计金额）。回灌时它会被当作数据行，
        # 产生一条「客户名称为空」的虚假行级错误，干扰用户判断。
        # 判定：客户标识列（company_id/客户名称）为空且首列含「共 … 条记录」。
        _key_col = "company_id" if "company_id" in df.columns else "客户名称"
        if _key_col in df.columns and not df.empty:
            _first_col = df.columns[0]

            def _is_summary_row(r: Any) -> bool:
                return bool(pd.isna(r.get(_key_col)) and "条记录" in str(r.get(_first_col, "")))

            df = df[~df.apply(_is_summary_row, axis=1)]

        # 空文件检查：仅有表头（无数据行）时直接拒绝，避免虚假的导入成功反馈
        if df.empty:
            return json(
                {"code": ErrorCodes.INVALID_FILE, "message": "文件中没有可导入的数据"},
                status=400,
            )

        # 行数限制
        if len(df) > 1000:
            return json(
                {"code": ErrorCodes.MISSING_PARAMETER, "message": "单次最多导入 1000 条记录"},
                status=400,
            )

        # 预检查（dry_run=true）：完整行级校验但不落库、不写审计/缓存，返回可入库
        # 条数与错误明细（含行号），供前端二次确认后才真正导入（与计费规则/套餐/
        # 余额/客户导入预检查同模式）。
        dry_run = request.args.get("dry_run", "").lower() in ("1", "true", "yes", "on")

        # 预加载客户 company_id -> customer_id 映射（排除软删除客户：
        # 列表 get_invoices 与导出 export_invoices 均通过 join 过滤了软删除客户，
        # 导入若仍可命中会为其创建结算单，但这些结算单在列表/导出中不可见，形成
        # 不可见的脏数据；与 pricing.py 导入侧的处理保持一致）
        # 数据可见性（服务端强制）：无 customers:view_all 时仅可导入自己负责客户的结算单
        scope_user_id = await customer_scope_user_id(request)
        company_stmt = select(Customer.id, Customer.company_id).where(Customer.deleted_at.is_(None))
        if scope_user_id is not None:
            company_stmt = company_stmt.where(
                or_(
                    Customer.manager_id == scope_user_id,
                    Customer.sales_manager_id == scope_user_id,
                )
            )
        result = await db.execute(company_stmt)
        company_to_customer = {row[1]: row[0] for row in result.all()}

        # 旧版导出文件（2026-10-25 前）没有 company_id 列，只有「客户名称」——
        # 用户手里已有的导出文件必须仍能回灌。按名称解析 customer.id，
        # 重名（圣鉴（山东）智能科技有限公司 / 德阳齐家天下 等）按行级错误拒绝，
        # 不静默挂到任意同名人名下。新导出文件有 company_id，优先走编号。
        name_stmt = select(Customer.name, Customer.id).where(Customer.deleted_at.is_(None))
        if scope_user_id is not None:
            name_stmt = name_stmt.where(
                or_(
                    Customer.manager_id == scope_user_id,
                    Customer.sales_manager_id == scope_user_id,
                )
            )
        name_result = await db.execute(name_stmt)
        _name_to_customers: dict[str, list[int]] = {}
        for cname, cid in name_result.all():
            if cname:
                _name_to_customers.setdefault(cname, []).append(cid)
        # 仅保留唯一名称，重名的一律不参与自动映射（报行级错误）
        name_to_customer = {
            name: ids[0] for name, ids in _name_to_customers.items() if len(ids) == 1
        }
        ambiguous_names = {name for name, ids in _name_to_customers.items() if len(ids) > 1}

        # 全量映射：区分「客户不存在」与「无权操作该客户」（无 view_all 时）
        all_company_stmt = select(Customer.id, Customer.company_id).where(
            Customer.deleted_at.is_(None)
        )
        all_result = await db.execute(all_company_stmt)
        all_company_ids = {row[1] for row in all_result.all()}

        # 预加载已存在的 invoice_no（避免随机码碰撞 / 用户指定单号重号）。
        # 范围收敛为「本日自动生成前缀」+「本次 Excel 显式指定的单号」：原实现
        # select(Invoice.invoice_no) 会把该列全表加载，随表增长内存与耗时无限膨胀。
        # 日期前缀按 CST 业务日：datetime.now() 在 UTC 16:00 后会生成次日日期，
        # 使 today_prefix 与实际生成日不匹配 → 同日单号可能重复
        today_prefix = f"INV-{cst_today().strftime('%Y%m%d')}-"
        existing_invoice_nos = set(
            (
                await db.execute(
                    select(Invoice.invoice_no).where(Invoice.invoice_no.like(f"{today_prefix}%"))
                )
            )
            .scalars()
            .all()
        )
        # 用户显式指定的单号需与全表判重，但只查本次出现的取值（行数上限 1000）
        supplied_nos = {
            str(v).strip()
            for v in (df["invoice_no"].tolist() if "invoice_no" in df.columns else [])
            if v is not None and not bool(pd.isna(v)) and str(v).strip()
        }
        if supplied_nos:
            taken_result = await db.execute(
                select(Invoice.invoice_no).where(Invoice.invoice_no.in_(supplied_nos))
            )
            existing_invoice_nos |= set(taken_result.scalars().all())

        current_user = get_current_user(request)
        operator_id = current_user.get("user_id") if current_user else 1

        errors = []
        success_count = 0
        for idx, row in df.iterrows():
            # pandas-stubs 将 Series.get 的返回值推断为 Dtype，导致 pd.isna(...)
            # 误报 reportCallIssue/reportArgumentType；运行时是真实单元格值。
            # 标注 Any 消除误报，不改变语义。
            row: Any = row
            row_num = int(str(idx)) + 2  # Excel 行号（含表头）
            try:
                # company_id（旧版导出文件无该列时，回退按「客户名称」解析）
                company_id = row.get("company_id")
                customer_pk: int | None = None
                if company_id is not None and not bool(pd.isna(company_id)):
                    try:
                        # pandas 会把带小数的数字单元格读成 float（如 100001.9），
                        # int() 会静默截断为 100001，把结算单挂到错误客户名下；
                        # 先判定是否为整数值，非整数一律按行级错误拒绝。
                        if isinstance(company_id, float) and not company_id.is_integer():
                            raise ValueError
                        company_id = int(company_id)
                    except (ValueError, TypeError):
                        errors.append(f"第 {row_num} 行：客户编号 '{company_id}' 不是有效整数")
                        continue
                    if company_id not in company_to_customer:
                        if company_id in all_company_ids:
                            errors.append(
                                f"第 {row_num} 行：无权操作客户编号 {company_id}，"
                                "仅可为自己负责的客户导入结算单"
                            )
                        else:
                            errors.append(f"第 {row_num} 行：客户编号 {company_id} 不存在")
                        continue
                    customer_pk = company_to_customer[company_id]
                else:
                    customer_name = row.get("客户名称")
                    if customer_name is None or bool(pd.isna(customer_name)):
                        errors.append(f"第 {row_num} 行：客户编号为空")
                        continue
                    customer_name = str(customer_name).strip()
                    if customer_name in ambiguous_names:
                        errors.append(
                            f"第 {row_num} 行：客户名称 '{customer_name}' 对应多个客户，"
                            "请改用 company_id（客户编号）列"
                        )
                        continue
                    customer_pk = name_to_customer.get(customer_name)
                    if customer_pk is None:
                        errors.append(f"第 {row_num} 行：客户名称 '{customer_name}' 不存在")
                        continue
                    # 无权访问的客户（无 view_all 时不在 company_to_customer 值集中）
                    if customer_pk not in set(company_to_customer.values()):
                        errors.append(
                            f"第 {row_num} 行：无权操作客户 '{customer_name}'，"
                            "仅可为自己负责的客户导入结算单"
                        )
                        continue

                # 账期
                period_start_raw = row.get("period_start")
                period_end_raw = row.get("period_end")
                try:
                    # 先做可读的格式校验，再统一转 UTC 入库
                    period_start_str = str(period_start_raw)[:10]
                    period_end_str = str(period_end_raw)[:10]
                    datetime.strptime(period_start_str, "%Y-%m-%d")
                    datetime.strptime(period_end_str, "%Y-%m-%d")
                except (ValueError, TypeError):
                    errors.append(f"第 {row_num} 行：账期格式错误（应为 YYYY-MM-DD）")
                    continue
                if period_end_str < period_start_str:
                    errors.append(f"第 {row_num} 行：账期结束不能早于开始")
                    continue
                # 与 calculate_invoice_items / generate_invoice 一致，账期须转 UTC 后入库
                period_start, period_end = local_date_range_to_utc(period_start_str, period_end_str)

                # 金额
                total_amount_raw = row.get("total_amount")
                if bool(pd.isna(total_amount_raw)) or total_amount_raw is None:
                    errors.append(f"第 {row_num} 行：结算金额为空")
                    continue
                try:
                    total_amount = Decimal(str(total_amount_raw))
                    # NaN 会抛 InvalidOperation，Infinity 则会绕过 <0 比较，须显式拒绝非有限值
                    if not total_amount.is_finite():
                        errors.append(f"第 {row_num} 行：结算金额格式错误")
                        continue
                    if total_amount < 0:
                        errors.append(f"第 {row_num} 行：结算金额不能为负数")
                        continue
                except (InvalidOperation, ValueError, TypeError):
                    errors.append(f"第 {row_num} 行：结算金额格式错误")
                    continue

                discount_amount = Decimal("0")
                discount_raw = row.get("discount_amount")
                if discount_raw is not None and not bool(pd.isna(discount_raw)):
                    try:
                        discount_amount = Decimal(str(discount_raw))
                        if not discount_amount.is_finite():
                            errors.append(f"第 {row_num} 行：减免金额格式错误")
                            continue
                        # 减免金额允许为负值（加价），与 apply_discount 的业务语义一致：
                        # 正数从总额扣除、负数加价。仅拦截 > total_amount 的上限越界。
                    except (InvalidOperation, ValueError, TypeError):
                        errors.append(f"第 {row_num} 行：减免金额格式错误")
                        continue
                if discount_amount > total_amount:
                    errors.append(f"第 {row_num} 行：减免金额不能大于结算金额")
                    continue

                # invoice_no（可选，缺省自动生成）
                invoice_no = None
                invoice_no_raw = row.get("invoice_no")
                if (
                    invoice_no_raw is not None
                    and not bool(pd.isna(invoice_no_raw))
                    and str(invoice_no_raw).strip()
                ):
                    invoice_no = str(invoice_no_raw).strip()
                    if invoice_no in existing_invoice_nos:
                        errors.append(f"第 {row_num} 行：结算单号 {invoice_no} 已存在")
                        continue
                else:
                    # 自动生成单号用 customer.id（与 services/billing.py 一致）
                    customer_key = customer_pk
                    while True:
                        # 与 services/billing.py 的既有单号规则一致：4 位随机码取自
                        # 大写字母+数字（36^4 命名空间）。原先仅用数字（10^4）会使同
                        # 客户同日的碰撞概率高出 168 倍，且单日超 1 万条时会无限循环。
                        # 日期按 CST 业务日，与 today_prefix 一致
                        code = "".join(random.choices(string.ascii_uppercase + string.digits, k=4))
                        invoice_no = f"INV-{cst_today().strftime('%Y%m%d')}-{customer_key}-{code}"
                        if invoice_no not in existing_invoice_nos:
                            break

                invoice = Invoice(
                    invoice_no=invoice_no,
                    customer_id=customer_pk,
                    period_start=period_start,
                    period_end=period_end,
                    total_amount=total_amount,
                    discount_amount=discount_amount,
                    status="draft",
                    is_auto_generated=False,
                    created_by=operator_id,
                )
                # SAVEPOINT 行级隔离：单行 flush 触发 DB 错误（唯一约束冲突、字段超长等）
                # 时只回滚该行。原实现仅记录异常而不回滚，会话会进入 PendingRollback
                # 状态，导致后续所有行的 flush 与最终 commit 全部失败 —— 整批（含已成功
                # 的行）一并落空，行级错误隔离形同虚设。
                # 预检查模式：校验完成即计成功，不落库
                if not dry_run:
                    async with db.begin_nested():
                        db.add(invoice)
                        await db.flush()
                # 预检查也维护已见单号集合，保证与真实导入的单号判重结果一致
                existing_invoice_nos.add(invoice_no)
                success_count += 1
            except Exception as e:  # 兜底，避免单行异常中断整个导入
                logger.warning("结算单导入第 %d 行失败: %s", row_num, e)
                errors.append(f"第 {row_num} 行：{str(e)}")

        # 预检查：返回校验结果，不落库、不写审计、不动缓存。
        # 必须先于 commit/缓存失效/审计：dry_run 请求不应产生任何副作用。
        if dry_run:
            return json(
                {
                    "code": 0,
                    "message": "预检查完成",
                    "data": {
                        "dry_run": True,
                        "success_count": success_count,
                        "error_count": len(errors),
                        "errors": errors[:50],
                    },
                }
            )

        await db.commit()

        # 导入成功后清除结算相关缓存
        await cache_service.invalidate_billing_cache()

        # 记录审计日志。审计写入失败不应影响导入结果：结算单已持久化，
        # 若抛异常导致 500，客户端重试会产生重复导入，故将失败解耦处理。
        from ...utils.audit_helpers import build_batch_audit_summary

        summary = build_batch_audit_summary(
            operation="invoice_import",
            total_count=len(df),
            success_count=success_count,
            failed_count=len(errors),
            details=errors[:10],
        )
        try:
            await create_audit_entry(
                db_session=db,
                user_id=operator_id,
                action="batch_create",
                module="billing",
                record_id=None,
                record_type="invoice",
                changes={"after": {"count": success_count}},
                operation_type="batch",
                extra_metadata=summary,
                ip_address=request.headers.get(
                    "x-real-ip", request.headers.get("x-forwarded-for", request.ip)
                ),
                auto_commit=True,
            )
        except Exception:
            logger.exception("结算单导入审计日志写入失败")

        return json(
            {
                "code": 0,
                "message": "导入完成",
                "data": {
                    "success_count": success_count,
                    "error_count": len(errors),
                    "errors": errors[:10],
                },
            }
        )
    except Exception:
        # 外层失败（如最终 commit 抛错）也需回滚，避免把中毒会话归还连接池
        await db.rollback()
        # 不把原始异常信息返回客户端，避免泄露 SQL/驱动层细节；完整堆栈记入服务端日志
        logger.exception("结算单导入失败")
        return json(
            {"code": ErrorCodes.SERVICE_ERROR, "message": "导入失败，请稍后重试"}, status=500
        )


@billing_bp.get("/invoices/import-template")
@auth_required
@require_permission("billing:invoice_import")
async def download_invoice_import_template(request: Request):
    """下载结算单导入 Excel 模板"""
    import io

    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    assert ws is not None  # 新建 Workbook 必有活动工作表
    ws.title = "结算单导入模板"

    headers = [
        "company_id",
        "period_start",
        "period_end",
        "total_amount",
        "discount_amount",
        "invoice_no",
    ]
    ws.append(headers)  # pyright: ignore[reportOptionalMemberAccess]

    notes = [
        "必填：客户编号（整数）",
        "必填：账期开始 YYYY-MM-DD",
        "必填：账期结束 YYYY-MM-DD",
        "必填：结算金额（元）",
        "可选：减免金额（元），负值为加价",
        "可选：结算单号，缺省自动生成",
    ]
    ws.append(notes)  # pyright: ignore[reportOptionalMemberAccess]

    for col_num in range(1, len(headers) + 1):
        ws.column_dimensions[get_column_letter(col_num)].width = 24

    # 不写入示例数据行：示例行会被当作真实数据导入（公司 100001 的 draft 结算单）。
    # 表头行（第 1 行）与中文说明行（第 2 行）契约由模板下载测试断言，保持不变。

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    return raw(
        output.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": _content_disposition("结算单导入模板.xlsx")},
    )


# ==================== 结算单明细文件 ====================


@billing_bp.get("/invoices/<invoice_id:int>/download-detail")
@auth_required
@require_permission("billing:view")
async def download_invoice_detail(request: Request, invoice_id: int):
    """下载结算单明细 Excel 文件"""
    db: AsyncSession = request.ctx.db_session
    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    invoice = await invoice_service.get_invoice_by_id(invoice_id)
    if not invoice:
        return json({"code": 40401, "message": "结算单不存在"}, status=404)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可下载自己负责客户的结算单明细
    scope_user_id = await customer_scope_user_id(request)
    if scope_user_id is not None and not (
        invoice.customer
        and (
            invoice.customer.manager_id == scope_user_id
            or invoice.customer.sales_manager_id == scope_user_id
        )
    ):
        return json({"code": ErrorCodes.FORBIDDEN, "message": "无权访问该结算单"}, status=403)

    if invoice.detail_file_status != "completed" or not invoice.detail_file_path:  # pyright: ignore[reportGeneralTypeIssues]
        return json({"code": 40001, "message": "明细文件尚未生成完成"}, status=400)

    # 构建完整文件路径
    base_dir = getattr(settings, "file_storage_path", "./uploads")
    file_path = os.path.join(base_dir, invoice.detail_file_path)  # pyright: ignore[reportGeneralTypeIssues]

    if not os.path.exists(file_path):
        return json({"code": 40401, "message": "明细文件不存在"}, status=404)

    filename = f"{invoice.invoice_no}.xlsx"

    return await response_file(
        file_path,
        headers={
            "Content-Disposition": _content_disposition(filename),
            "Cache-Control": "no-cache, no-store, must-revalidate",
        },
    )


@billing_bp.post("/invoices/batch-submit")
@auth_required
@require_permission("billing:invoice_submit")
async def batch_submit_invoices(request: Request):
    """批量提交结算单（draft → 按经理配置进入对应确认阶段）"""
    db: AsyncSession = request.ctx.db_session
    data = request.json or {}
    invoice_ids = [int(i) for i in data.get("ids", [])]
    if not invoice_ids:
        return json({"code": 40004, "message": "请选择要提交的结算单"}, status=400)

    user = get_current_user(request)
    user_id = user.get("user_id") if user else None
    if not user_id:
        return json({"code": ErrorCodes.UNAUTHORIZED, "message": "未登录"}, status=401)

    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))
    scope_user_id = await customer_scope_user_id(request)
    result = await invoice_service.batch_submit(invoice_ids, user_id, scope_user_id)

    await cache_service.invalidate_billing_cache()
    await create_audit_entry(
        db_session=db,
        user_id=user_id,
        action="batch_submit",
        module="billing",
        record_id=0,
        record_type="invoice",
        changes={
            "after": {
                "success_count": result["success_count"],
                "skipped_count": len(result["skipped"]),
            }
        },
        operation_type="batch",
        ip_address=request.headers.get(
            "x-real-ip", request.headers.get("x-forwarded-for", request.ip)
        ),
        auto_commit=True,
    )

    return json(
        {
            "code": 0,
            "message": f"批量提交完成：成功 {result['success_count']} 个，跳过 {len(result['skipped'])} 个",
            "data": {
                "success": True,
                "total": len(invoice_ids),
                "success_count": result["success_count"],
                "skipped": result["skipped"],
            },
        }
    )


@billing_bp.post("/invoices/batch-cancel")
@auth_required
@require_permission("billing:invoice_submit")
async def batch_cancel_invoices(request: Request):
    """批量取消结算单（draft/pending_* → cancelled）"""
    db: AsyncSession = request.ctx.db_session
    data = request.json or {}
    invoice_ids = [int(i) for i in data.get("ids", [])]
    if not invoice_ids:
        return json({"code": 40004, "message": "请选择要取消的结算单"}, status=400)

    user = get_current_user(request)
    user_id = user.get("user_id") if user else None
    if not user_id:
        return json({"code": ErrorCodes.UNAUTHORIZED, "message": "未登录"}, status=401)

    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))
    scope_user_id = await customer_scope_user_id(request)
    result = await invoice_service.batch_cancel(invoice_ids, user_id, scope_user_id)

    await cache_service.invalidate_billing_cache()
    await create_audit_entry(
        db_session=db,
        user_id=user_id,
        action="batch_cancel",
        module="billing",
        record_id=0,
        record_type="invoice",
        changes={
            "after": {
                "success_count": result["success_count"],
                "skipped_count": len(result["skipped"]),
            }
        },
        operation_type="batch",
        ip_address=request.headers.get(
            "x-real-ip", request.headers.get("x-forwarded-for", request.ip)
        ),
        auto_commit=True,
    )

    return json(
        {
            "code": 0,
            "message": f"批量取消完成：成功 {result['success_count']} 个，跳过 {len(result['skipped'])} 个",
            "data": {
                "success": True,
                "total": len(invoice_ids),
                "success_count": result["success_count"],
                "skipped": result["skipped"],
            },
        }
    )


@billing_bp.post("/invoices/batch-delete")
@auth_required
@require_permission("billing:delete")
async def batch_delete_invoices(request: Request):
    """批量删除结算单（软删除）"""
    db: AsyncSession = request.ctx.db_session
    data = request.json or {}
    invoice_ids = [int(i) for i in data.get("ids", [])]
    if not invoice_ids:
        return json({"code": 40004, "message": "请选择要删除的结算单"}, status=400)

    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))
    scope_user_id = await customer_scope_user_id(request)
    result = await invoice_service.batch_delete(invoice_ids, scope_user_id)

    await cache_service.invalidate_billing_cache()
    await create_audit_entry(
        db_session=db,
        user_id=None,
        action="batch_delete",
        module="billing",
        record_id=0,
        record_type="invoice",
        changes={
            "after": {
                "success_count": result["success_count"],
                "skipped_count": len(result["skipped"]),
            }
        },
        operation_type="batch",
        ip_address=request.headers.get(
            "x-real-ip", request.headers.get("x-forwarded-for", request.ip)
        ),
        auto_commit=True,
    )

    return json(
        {
            "code": 0,
            "message": f"批量删除完成：成功 {result['success_count']} 个，跳过 {len(result['skipped'])} 个",
            "data": {
                "success": True,
                "total": len(invoice_ids),
                "success_count": result["success_count"],
                "skipped": result["skipped"],
            },
        }
    )


@billing_bp.post("/invoices/regenerate-detail-batch")
@auth_required
@require_permission("billing:detail_regenerate")
async def regenerate_invoice_detail_batch(request: Request):
    """批量重新生成结算单明细 Excel 文件"""
    db: AsyncSession = request.ctx.db_session
    data = request.json or {}
    invoice_ids = [int(i) for i in data.get("ids", [])]
    if not invoice_ids:
        return json({"code": 40004, "message": "请选择要重新生成的结算单"}, status=400)

    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    triggered = 0
    failed: List[Dict[str, Any]] = []
    for invoice_id in invoice_ids:
        try:
            invoice = await invoice_service.get_invoice_by_id(invoice_id)
            if not invoice:
                failed.append({"id": invoice_id, "reason": "结算单不存在"})
                continue
            # 数据可见性（服务端强制）：无 customers:view_all 时仅可操作自己负责客户的结算单
            denied = await _ensure_invoice_scope(request, invoice)
            if denied is not None:
                failed.append({"id": invoice_id, "reason": "无权访问该结算单"})
                continue
            # 重置状态为 pending 并触发异步生成。commit 先于 add_job：保证 job
            # 运行时已持久化 pending（job 用独立 session 查 DB 做 claim）；
            # 单条异常 rollback 后继续下一条，避免 DB 抖动中断整批。
            invoice.detail_file_status = "pending"  # pyright: ignore[reportAttributeAccessIssue]
            await db.commit()
            await _trigger_detail_generation(request, invoice_id)
            triggered += 1
        except Exception as e:
            await db.rollback()
            logger.warning(f"结算单 {invoice_id} 明细重新生成触发失败: {e}")
            failed.append({"id": invoice_id, "reason": "触发失败"})

    return json(
        {
            "code": 0,
            "message": f"已触发 {triggered} 个明细文件重新生成",
            "data": {"triggered": triggered, "failed": failed},
        }
    )


@billing_bp.post("/invoices/<invoice_id:int>/regenerate-detail")
@auth_required
@require_permission("billing:detail_regenerate")
async def regenerate_invoice_detail(request: Request, invoice_id: int):
    """重新生成结算单明细 Excel 文件"""
    db: AsyncSession = request.ctx.db_session
    invoice_service = InvoiceService(InvoiceRepository(db), PricingRepository(db))

    invoice = await invoice_service.get_invoice_by_id(invoice_id)
    if not invoice:
        return json({"code": 40401, "message": "结算单不存在"}, status=404)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可操作自己负责客户的结算单
    denied = await _ensure_invoice_scope(request, invoice)
    if denied is not None:
        return denied

    # 重置状态为 pending 并触发异步生成（commit 先于 add_job，理由见批量端点）；
    # 触发失败回滚 pending，避免单永久卡 pending 且无入口可重试
    try:
        invoice.detail_file_status = "pending"  # pyright: ignore[reportAttributeAccessIssue]
        await db.commit()
        await _trigger_detail_generation(request, invoice_id)
    except Exception as e:
        await db.rollback()
        logger.warning(f"结算单 {invoice_id} 明细重新生成触发失败: {e}")
        return json({"code": 50000, "message": "触发失败，请重试"}, status=500)

    return json({"code": 0, "message": "明细文件重新生成中"})


@billing_bp.get("/invoices/detail-logs")
@auth_required
@require_permission("billing:detail_status_view")
async def get_invoice_detail_logs(request: Request):
    """结算单明细文件生成日志列表"""
    db: AsyncSession = request.ctx.db_session
    from sqlalchemy import func, select
    from sqlalchemy.orm import selectinload

    from ...models.billing import Invoice

    # 筛选参数
    status_filter = request.args.get("status")
    customer_id = request.args.get("customer_id")
    page = int(request.args.get("page", 1))
    page_size = int(request.args.get("page_size", 20))

    from ...models.customers import Customer

    # 预加载 customer：序列化时读取 inv.customer.name，而 Invoice.customer 未配置
    # lazy="selectin"，异步会话下懒加载会抛 MissingGreenlet 导致 500。
    # 默认过滤：待处理/生成中/失败（completed 需 status_filter 显式查看）；
    # 显式指定 status 时以 status_filter 为准，不再叠加默认过滤。
    base_where = [] if status_filter else [Invoice.detail_file_status != "completed"]
    stmt = select(Invoice).options(selectinload(Invoice.customer)).where(*base_where)
    count_stmt = select(func.count()).select_from(Invoice).where(*base_where)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅返回当前用户负责客户的日志
    scope_user_id = await customer_scope_user_id(request)
    if scope_user_id is not None:
        stmt = stmt.join(Customer, Customer.id == Invoice.customer_id).where(
            or_(
                Customer.manager_id == scope_user_id,
                Customer.sales_manager_id == scope_user_id,
            )
        )
        count_stmt = count_stmt.join(Customer, Customer.id == Invoice.customer_id).where(
            or_(
                Customer.manager_id == scope_user_id,
                Customer.sales_manager_id == scope_user_id,
            )
        )

    if status_filter:
        stmt = stmt.where(Invoice.detail_file_status == status_filter)
        count_stmt = count_stmt.where(Invoice.detail_file_status == status_filter)

    if customer_id:
        stmt = stmt.where(Invoice.customer_id == int(customer_id))
        count_stmt = count_stmt.where(Invoice.customer_id == int(customer_id))

    # 各状态计数（对当前 scope 全量统计，不受分页/status_filter 影响）
    counts_stmt = select(Invoice.detail_file_status, func.count()).group_by(
        Invoice.detail_file_status
    )
    if scope_user_id is not None:
        counts_stmt = counts_stmt.join(Customer, Customer.id == Invoice.customer_id).where(
            or_(
                Customer.manager_id == scope_user_id,
                Customer.sales_manager_id == scope_user_id,
            )
        )
    counts_result = await db.execute(counts_stmt)
    counts = {"pending": 0, "generating": 0, "completed": 0, "failed": 0}
    for status_value, cnt in counts_result.all():
        counts[status_value or "pending"] = cnt

    # 排序：最近变更在前
    stmt = stmt.order_by(Invoice.updated_at.desc()).offset((page - 1) * page_size).limit(page_size)

    result = await db.execute(stmt)
    invoices = result.scalars().all()

    count_result = await db.execute(count_stmt)
    total = count_result.scalar() or 0

    return json(
        {
            "code": 0,
            "message": "success",
            "data": {
                "list": [
                    {
                        "id": inv.id,
                        "invoice_no": inv.invoice_no,
                        "customer_id": inv.customer_id,
                        "customer_name": inv.customer.name if inv.customer else None,
                        "period_start": inv.period_start.isoformat() if inv.period_start else None,  # pyright: ignore[reportGeneralTypeIssues]
                        "period_end": inv.period_end.isoformat() if inv.period_end else None,  # pyright: ignore[reportGeneralTypeIssues]
                        "detail_file_status": inv.detail_file_status or "pending",  # pyright: ignore[reportGeneralTypeIssues]
                        "detail_file_path": inv.detail_file_path,  # pyright: ignore[reportGeneralTypeIssues]
                        "total_amount": float(inv.total_amount),  # pyright: ignore[reportArgumentType]
                        "created_at": inv.created_at.isoformat() if inv.created_at else None,  # pyright: ignore[reportGeneralTypeIssues]
                        "updated_at": inv.updated_at.isoformat() if inv.updated_at else None,  # pyright: ignore[reportGeneralTypeIssues]
                    }
                    for inv in invoices
                ],
                "total": total,
                "page": page,
                "page_size": page_size,
                "counts": counts,
            },
        }
    )


# ==================== 余额趋势 ====================


@billing_bp.get("/invoices/file-status")
@auth_required
@require_permission("billing:view")
async def get_invoice_file_status(request: Request):
    """轻量查询结算单明细文件状态（用于前端轮询）

    支持 ids 参数（逗号分隔的 ID 列表），返回每条结算单的文件状态。
    """
    from sqlalchemy import select as sa_select

    from ...models.billing import Invoice

    db: AsyncSession = request.ctx.db_session
    ids_param = request.args.get("ids", "")
    if not ids_param:
        return json({"code": 0, "message": "success", "data": {"list": []}})

    try:
        ids = [int(x) for x in ids_param.split(",") if x.strip()]
    except ValueError:
        from ...constants.error_codes import ErrorCodes

        return json(
            {"code": ErrorCodes.BAD_REQUEST, "message": "ids 参数格式错误"},
            status=400,
        )

    if not ids:
        return json({"code": 0, "message": "success", "data": {"list": []}})

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可查询自己负责客户的结算单状态
    scope_user_id = await customer_scope_user_id(request)
    stmt = sa_select(Invoice.id, Invoice.detail_file_status, Invoice.detail_file_path).where(
        Invoice.id.in_(ids), Invoice.deleted_at.is_(None)
    )
    if scope_user_id is not None:
        from ...models.customers import Customer

        stmt = stmt.join(Customer, Customer.id == Invoice.customer_id).where(
            or_(
                Customer.manager_id == scope_user_id,
                Customer.sales_manager_id == scope_user_id,
            )
        )
    result = await db.execute(stmt)
    rows = result.all()

    return json(
        {
            "code": 0,
            "message": "success",
            "data": {
                "list": [
                    {
                        "id": row.id,
                        "detail_file_status": row.detail_file_status or "pending",
                        "detail_file_path": row.detail_file_path,
                    }
                    for row in rows
                ]
            },
        }
    )


@billing_bp.post("/invoices/batch-download-detail")
@auth_required
@require_permission("billing:view")
async def batch_download_detail_meta(request: Request):
    """批量下载明细文件元数据：返回选中结算单的命名与状态信息，供前端预检与命名。

    实际文件下载复用 GET /invoices/<id>/download-detail（逐个 blob 请求），
    本接口只提供「哪些可下载、哪些未完成、文件叫什么」。
    """
    from sqlalchemy import select as sa_select

    from ...models.billing import Invoice
    from ...models.customers import Customer

    db: AsyncSession = request.ctx.db_session
    data = request.json or {}
    invoice_ids = [int(i) for i in data.get("ids", [])]
    if not invoice_ids:
        return json({"code": 40004, "message": "请选择要下载的结算单"}, status=400)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可下载自己负责客户的结算单
    scope_user_id = await customer_scope_user_id(request)
    stmt = (
        sa_select(
            Invoice.id,
            Invoice.invoice_no,
            Invoice.customer_id,
            Customer.name.label("customer_name"),
            Invoice.detail_file_status,
        )
        .outerjoin(Customer, Customer.id == Invoice.customer_id)
        .where(Invoice.id.in_(invoice_ids), Invoice.deleted_at.is_(None))
    )
    if scope_user_id is not None:
        stmt = stmt.where(
            or_(
                Customer.manager_id == scope_user_id,
                Customer.sales_manager_id == scope_user_id,
            )
        )
    result = await db.execute(stmt)
    rows = result.all()

    return json(
        {
            "code": 0,
            "message": "success",
            "data": {
                "list": [
                    {
                        "id": row.id,
                        "invoice_no": row.invoice_no,
                        "customer_id": row.customer_id,
                        "customer_name": row.customer_name,
                        "detail_file_status": row.detail_file_status or "pending",
                    }
                    for row in rows
                ]
            },
        }
    )
