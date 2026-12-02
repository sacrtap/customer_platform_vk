"""客户管理路由"""

import asyncio
import hashlib
import io
import logging
import math
import re
from datetime import date, datetime, timedelta

import pandas as pd
from sanic import Blueprint
from sanic.request import Request
from sanic.response import json, raw
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..cache.base import cache_service
from ..constants import ErrorCodes
from ..constants.balance import BALANCE_CRITICAL_THRESHOLD, BALANCE_WARNING_THRESHOLD
from ..middleware.auth import (
    auth_required,
    customer_scope_user_id,
    get_current_user,
    require_permission,
)
from ..models.customers import Customer, CustomerProfile
from ..services.customers import (
    CustomerService,
    convert_price_policy_to_display,
    convert_settlement_cycle_to_display,
    convert_settlement_type_to_display,
)
from ..services.package_balance import resolve_effective_balance
from ..utils.audit_helpers import build_batch_audit_summary, create_audit_entry
from ..utils.excel_import import read_import_dataframe

customers_bp = Blueprint("customers", url_prefix="/api/v1/customers")

logger = logging.getLogger(__name__)


def _customer_effective_balance(customer, package_info_map: dict) -> float:
    """客户「有效余额」——包年客户按套餐剩余额度，其余按 CustomerBalance

    直接复用共享模块 `resolve_effective_balance`，避免在此重复维护一套口径
    （包年客户年费不进 `CustomerBalance`，若直接读 `total_amount` 会得到 0
    并误判为「高风险」）。
    """
    balance_obj = getattr(customer, "balance", None)
    balance_total = (
        float(balance_obj.total_amount)
        if balance_obj is not None and balance_obj.total_amount
        else None
    )
    effective_balance, _is_package = resolve_effective_balance(
        balance_total, package_info_map.get(customer.id)
    )
    return effective_balance


def _classify_customer_health(customer, package_info_map: dict, usage_30d: int) -> str:
    """客户列表「简易健康度」分类（high_risk/attention/inactive/healthy）

    判定顺序（2026-10-28 优化：先用量后余额，后付费不参与余额判定）：
      1. 近 30 天无消耗 → inactive（不活跃），无论余额高低。
         余额充足但零消耗的客户业务上更应标「不活跃」，而非「健康」。
      2. 有消耗时按结算方式分流：
         - 后付费(postpaid)：按周期结算，无「预付余额」概念，余额不参与判定 → healthy。
           （后付费欠款属应收款范畴，余额为 0 不代表风险，旧逻辑会误判 high_risk。）
         - 预付费/未设置：按有效余额阈值判定
           (< CRITICAL → high_risk, < WARNING → attention, 否则 healthy)。

    阈值与 tasks/balance_check.py 同源（app/constants/balance.py），避免口径漂移。
    注：这是列表轻量估算，与详情页「健康度评分」(用量50%+余额30%+回款20%) 是两套口径，
    前端已标注差异，不强行统一。
    """
    # 1. 先判用量：近 30 天无消耗 → 不活跃
    if usage_30d == 0:
        return "inactive"
    # 2. 后付费不参与余额判定
    if customer.settlement_type == "postpaid":
        return "healthy"
    # 3. 预付费/未设置：按余额阈值判定
    effective_balance = _customer_effective_balance(customer, package_info_map)
    if effective_balance < BALANCE_CRITICAL_THRESHOLD:
        return "high_risk"
    if effective_balance < BALANCE_WARNING_THRESHOLD:
        return "attention"
    return "healthy"


@customers_bp.get("")
@auth_required
@require_permission("customers:view")
async def list_customers(request: Request):
    """
    获取客户列表（支持筛选和排序）

    Query:
    - page: 页码 (默认 1)
    - page_size: 每页数量 (默认 20)
    - keyword: 关键词（公司名称/公司 ID）
    - account_type: 账号类型
    - industry: 行业类型
    - scale_level: 规模等级
    - consume_level: 消费等级
    - manager_id: 运营经理 ID
    - sales_manager_id: 商务经理 ID
    - settlement_type: 结算方式
    - is_key_customer: 是否重点客户 (true/false)
    - is_real_estate: 是否房产客户 (true/false)
    - require_reconciliation: 是否对账 (true/false)，历史 NULL 视为「否」
    - incomplete_profile: 待完善画像 (true/false)，筛选缺少规模等级或消费等级的客户
    - mine: 我的客户 (true/false)，筛选运营经理或销售经理为当前用户的客户
    - sort_by: 排序字段 (id, company_id, name, created_at, updated_at，默认 id)
    - sort_order: 排序方向 (asc 或 desc，默认 asc)
    """
    page = int(request.args.get("page", 1))
    page_size = int(request.args.get("page_size", 20))
    page_size = min(page_size, 100)

    # 排序参数
    sort_by = request.args.get("sort_by", "company_id")
    sort_order = request.args.get("sort_order", "asc")

    # 构建筛选条件
    filters = {
        "keyword": request.args.get("keyword"),
        "account_type": request.args.get("account_type"),
        "industry": request.args.get("industry"),
        "scale_level": request.args.get("scale_level"),
        "consume_level": request.args.get("consume_level"),
        "manager_id": (
            int(request.args.get("manager_id", 0)) if request.args.get("manager_id") else None
        ),
        "sales_manager_id": (
            int(request.args.get("sales_manager_id", 0))
            if request.args.get("sales_manager_id")
            else None
        ),
        "settlement_type": request.args.get("settlement_type"),
        "erp_system": request.args.get("erp_system"),
        "cooperation_status": request.args.get("cooperation_status"),
    }

    # 处理布尔值
    is_key = request.args.get("is_key_customer")
    if is_key is not None:
        filters["is_key_customer"] = is_key.lower() == "true"

    is_real_estate = request.args.get("is_real_estate")
    if is_real_estate is not None:
        filters["is_real_estate"] = is_real_estate.lower() == "true"

    # 是否结算
    is_settlement_enabled = request.args.get("is_settlement_enabled")
    if is_settlement_enabled is not None:
        filters["is_settlement_enabled"] = is_settlement_enabled.lower() == "true"

    # 是否停用
    is_disabled = request.args.get("is_disabled")
    if is_disabled is not None:
        filters["is_disabled"] = is_disabled.lower() == "true"

    # 是否对账（NULL 视为否，由 service 层统一兼容）
    require_reconciliation = request.args.get("require_reconciliation")
    if require_reconciliation is not None:
        filters["require_reconciliation"] = require_reconciliation.lower() == "true"

    # 待完善画像：筛选缺少规模等级或消费等级的客户
    incomplete = request.args.get("incomplete_profile")
    if incomplete is not None and incomplete.lower() == "true":
        filters["incomplete_profile"] = True

    # 我的客户：筛选运营经理或销售经理为当前用户的客户
    # 数据可见性（服务端强制）：无 customers:view_all 时始终只返回用户负责的客户。
    # 用户显式传 mine=true 时同样生效（仅返回自己的客户）。有 view_all 权限则不受限。
    mine = request.args.get("mine")
    scope_user_id = await customer_scope_user_id(request)
    if mine is not None and mine.lower() == "true":
        current_user = get_current_user(request)
        if current_user and current_user.get("user_id"):
            filters["mine_user_id"] = current_user["user_id"]
    # 服务端强制：无「查看全部客户」权限 → 无条件只返回当前用户负责的客户
    if scope_user_id is not None:
        filters["mine_user_id"] = scope_user_id

    # 移除 None 值
    filters = {k: v for k, v in filters.items() if v is not None}

    # 构建缓存键
    filters_hash = hashlib.md5(
        str(sorted(filters.items())).encode(), usedforsecurity=False
    ).hexdigest()[:8]
    cache_key = f"p{page}_ps{page_size}_sb{sort_by}_so{sort_order}_{filters_hash}"

    # 检查是否强制刷新（跳过缓存）
    force_refresh = request.args.get("force_refresh", "").lower() == "true"

    # 尝试从缓存获取
    if not force_refresh:
        cached = await cache_service.get("customer_list", cache_key)
        if cached is not None:
            return json(cached)

    db_session: AsyncSession = request.ctx.db_session
    service = CustomerService(db_session)

    try:
        customers, total = await service.get_all_customers(
            page=page, page_size=page_size, filters=filters, sort_by=sort_by, sort_order=sort_order
        )
    except ValueError as e:
        return json({"code": 40001, "message": str(e)}, status=400)

    # 批量查询当前页客户的包年套餐信息（余额口径与余额管理页一致：
    # 包年客户余额 = 套餐剩余额度，而非 CustomerBalance.total_amount）
    from ..services.package_balance import batch_query_package_info

    package_info_map: dict[int, dict] = {}
    if customers:
        package_info_map = await batch_query_package_info(db_session, [c.id for c in customers])

    # 批量查询当前页客户的近30天消耗数据（使用独立缓存，TTL 5 分钟）
    usage_map: dict[int, dict] = {}
    if customers:
        customer_ids = [c.id for c in customers]
        # 检查缓存
        usage_cache_key = f"usage30d_{','.join(str(i) for i in sorted(customer_ids))}"
        cached_usage = await cache_service.get("customer_usage_30d", usage_cache_key)
        if cached_usage is not None:
            # Redis 经 json.dumps/json.loads 序列化后 dict 顶层 key 由 int 变 str，
            # 而下方 usage_map.get(c.id, ...) 用 int 查询会失配 → usage_30d 退化为 0。
            # 归一化顶层 key 回 int，保持与 c.id 类型一致（value 内层 key 本就是 str，不受影响）。
            usage_map = {int(k): v for k, v in cached_usage.items()}
        else:
            # 30 天窗口按 CST 业务日：date.today() 在 UTC 环境下会偏移一天
            from ..utils.timezone import cst_today

            thirty_days_ago = cst_today() - timedelta(days=30)
            from sqlalchemy import func as sa_func

            from ..models.daily_consumption import DailyConsumption

            usage_stmt = (
                select(
                    DailyConsumption.customer_id,
                    sa_func.coalesce(sa_func.sum(DailyConsumption.order_count), 0).label(
                        "order_count"
                    ),
                    sa_func.coalesce(sa_func.sum(DailyConsumption.total_cost), 0).label(
                        "total_cost"
                    ),
                )
                .where(
                    DailyConsumption.customer_id.in_(customer_ids),
                    DailyConsumption.consumption_date >= thirty_days_ago,
                )
                .group_by(DailyConsumption.customer_id)
            )
            usage_result = await db_session.execute(usage_stmt)
            for row in usage_result.all():
                usage_map[row.customer_id] = {
                    "order_count": int(row.order_count),
                    "total_cost": float(row.total_cost),
                }
            # 写入缓存（TTL 5 分钟）
            await cache_service.set("customer_usage_30d", usage_map, usage_cache_key, ttl=300)

    result = {
        "code": 0,
        "message": "success",
        "data": {
            "list": [
                {
                    "id": c.id,
                    "company_id": c.company_id,
                    "name": c.name,
                    "account_type": c.account_type,
                    "industry": (
                        c.profile.industry_type.name
                        if (c.profile and c.profile.industry_type)
                        else None
                    ),
                    "industry_type_id": c.profile.industry_type_id if c.profile else None,
                    "price_policy": convert_price_policy_to_display(c.price_policy),  # pyright: ignore[reportArgumentType]
                    "manager_id": c.manager_id,
                    "sales_manager_id": c.sales_manager_id,
                    "settlement_cycle": c.settlement_cycle,
                    "settlement_type": c.settlement_type,
                    "is_key_customer": c.is_key_customer,
                    "is_real_estate": c.is_real_estate,
                    "is_settlement_enabled": c.is_settlement_enabled,
                    "require_reconciliation": c.require_reconciliation,
                    "email": c.email,
                    "created_at": c.created_at.isoformat() if c.created_at else None,  # pyright: ignore[reportGeneralTypeIssues]
                    # === 客户列表页新增字段 ===
                    "scale_level": c.profile.scale_level if c.profile else None,
                    "consume_level": c.profile.consume_level if c.profile else None,
                    # 余额口径与余额管理页一致：包年客户取套餐剩余额度（无余额行也不为 0）
                    "balance": (
                        float(package_info_map[c.id]["remaining_amount"])
                        if c.id in package_info_map
                        else (float(c.balance.total_amount) if c.balance else 0.0)
                    ),
                    # 是否包年（前端据此把「余额」文案标注为「套餐剩余额度」）
                    "is_package": c.id in package_info_map,
                    "package_expired": (
                        bool(package_info_map[c.id].get("is_expired"))
                        if c.id in package_info_map
                        else False
                    ),
                    # 近30天消耗（来自 DailyConsumption 表）
                    "usage_30d": usage_map.get(c.id, {}).get("order_count", 0),  # pyright: ignore[reportArgumentType, reportCallIssue]
                    "usage_30d_amount": usage_map.get(c.id, {}).get("total_cost", 0.0),  # pyright: ignore[reportArgumentType, reportCallIssue]
                    # 简易健康度估算（列表轻量口径；判定顺序/后付费豁免见
                    # _classify_customer_health，与余额预警任务同源阈值）
                    "health": _classify_customer_health(
                        c,
                        package_info_map,
                        usage_map.get(c.id, {}).get("order_count", 0),  # pyright: ignore[reportArgumentType, reportCallIssue]
                    ),
                }
                for c in customers
            ],
            "total": total,
            "page": page,
            "page_size": page_size,
        },
    }

    # 写入缓存（仅缓存非空结果：空列表多为瞬态——数据迁移/清理/权限调整窗口，
    # 一旦缓存会在 TTL 内持续返回"假空"，前端与 E2E 都会读到错误的空列表）
    if total > 0:
        await cache_service.set("customer_list", result, cache_key)

    return json(result)


@customers_bp.get("/search")
@auth_required
@require_permission("customers:view")
async def search_customers(request: Request):
    """
    全局搜索客户（轻量）

    Query:
    - keyword: 客户名称 / 公司 ID（空串直接返回空列表）
    - limit: 返回条数，默认 8，最大 20

    仅返回 id/name/company_id，避免列表接口的健康度、套餐、近 30 天消耗聚合。
    数据范围由 customer_scope_user_id 强制：无 customers:view_all 时只返回本人负责客户。
    """
    keyword = (request.args.get("keyword") or "").strip()
    if not keyword:
        return json({"code": 0, "message": "success", "data": {"list": []}})

    try:
        limit = int(request.args.get("limit", 8))
    except (TypeError, ValueError):
        limit = 8
    limit = max(1, min(limit, 20))

    scope_user_id = await customer_scope_user_id(request)
    db_session: AsyncSession = request.ctx.db_session
    service = CustomerService(db_session)
    rows = await service.search_customers_light(keyword, limit, scope_user_id)

    return json(
        {
            "code": 0,
            "message": "success",
            "data": {
                "list": [{"id": row[0], "name": row[1], "company_id": row[2]} for row in rows]
            },
        }
    )


@customers_bp.get("/kpi-stats")
@auth_required
@require_permission("customers:view")
async def get_kpi_stats(request: Request):
    """
    聚合统计 KPI 数据（单次请求返回全部计数）

    Query:
    - account_type: 账号类型（默认正式账号）
    - industry: 行业类型
    """
    # 构建筛选条件
    filters = {
        "account_type": request.args.get("account_type", "正式账号"),
        "industry": request.args.get("industry"),
    }
    filters = {k: v for k, v in filters.items() if v is not None}

    # 我的客户需要当前用户 ID
    # 数据可见性（服务端强制）：无 customers:view_all 时 KPI 仅统计当前用户负责的客户，
    # 顶部卡片数字与列表可见范围保持一致。
    # mine=true 是前端「我的客户」卡片的显式请求（计入 my_customers）；三个全量卡片
    # （total/key_customers/incomplete_profile）的可见性由 scope_user_id 单独强制，
    # 避免 admin（有 view_all）传了 mine=true 后全量卡片被误过滤。
    mine = request.args.get("mine")
    mine_user_id = None
    if mine and mine.lower() == "true":
        current_user = get_current_user(request)
        if current_user and current_user.get("user_id"):
            mine_user_id = current_user["user_id"]
    scope_user_id = await customer_scope_user_id(request)
    if scope_user_id is not None:
        mine_user_id = scope_user_id

    # 检查缓存
    cache_input = str(
        sorted({**filters, "mine": mine_user_id, "visibility": scope_user_id}.items())
    )
    cache_key = f"kpi_{hashlib.md5(cache_input.encode(), usedforsecurity=False).hexdigest()[:8]}"
    force_refresh = request.args.get("force_refresh", "").lower() == "true"
    if not force_refresh:
        cached = await cache_service.get("customer_kpi", cache_key)
        if cached is not None:
            return json(cached)

    db_session: AsyncSession = request.ctx.db_session
    service = CustomerService(db_session)

    try:
        stats = await service.get_kpi_stats(
            filters=filters, mine_user_id=mine_user_id, visibility_user_id=scope_user_id
        )
    except Exception as e:
        return json({"code": 50000, "message": str(e)}, status=500)

    # 计算本月新增客户数
    # 月份起点按 CST 业务月：Customer.created_at 是 DB 墙钟时间（生产 PG 为
    # CST），用 date.today() 在 UTC 环境下会取到 CST 的次月，把上月客户
    # 算进本月
    from ..utils.timezone import cst_today

    now = cst_today()
    month_start = date(now.year, now.month, 1)
    new_this_month_stmt = select(func.count(Customer.id)).where(
        Customer.deleted_at.is_(None),
        Customer.created_at >= month_start,
    )
    if filters.get("industry"):
        from ..models.industry_type import IndustryType

        new_this_month_stmt = new_this_month_stmt.outerjoin(
            CustomerProfile, Customer.id == CustomerProfile.customer_id
        ).outerjoin(IndustryType, CustomerProfile.industry_type_id == IndustryType.id)
        industry_list = [i.strip() for i in filters["industry"].split(",") if i.strip()]
        if len(industry_list) == 1:
            new_this_month_stmt = new_this_month_stmt.where(IndustryType.name == industry_list[0])
        else:
            new_this_month_stmt = new_this_month_stmt.where(IndustryType.name.in_(industry_list))
    if filters.get("account_type"):
        new_this_month_stmt = new_this_month_stmt.where(
            Customer.account_type == filters["account_type"]
        )

    # 可见性约束：无 customers:view_all 时本月新增仅统计当前用户负责的客户
    # （用 scope_user_id 而非 mine_user_id：admin 传 mine=true 时仍显示全量）
    if scope_user_id:
        new_this_month_stmt = new_this_month_stmt.where(
            or_(
                Customer.manager_id == scope_user_id,
                Customer.sales_manager_id == scope_user_id,
            )
        )

    new_this_month = (await db_session.execute(new_this_month_stmt)).scalar() or 0

    result = {
        "code": 0,
        "message": "success",
        "data": {
            "total": stats["total"],
            "new_this_month": new_this_month,
            "key_customers": stats["key_customers"],
            "incomplete_profile": stats["incomplete_profile"],
            "my_customers": stats["my_customers"],
        },
    }

    # 写入缓存（TTL 60s）
    await cache_service.set("customer_kpi", result, cache_key, ttl=60)

    return json(result)


@customers_bp.get("/<customer_id:int>")
@auth_required
@require_permission("customers:view")
async def get_customer(request: Request, customer_id: int):
    """获取客户详情（包含画像和余额）"""
    # 数据可见性（服务端强制）：无 customers:view_all 时，仅允许查看自己负责的客户。
    scope_user_id = await customer_scope_user_id(request)

    # 尝试从缓存获取（仅权限不受限时可安全复用缓存；
    # 受限于经理可见性时，详情缓存不含归属维度，须走实时查询并做归属校验）
    if scope_user_id is None:
        cached = await cache_service.get("customer_detail", customer_id)
        if cached is not None:
            return json(cached)

    db_session: AsyncSession = request.ctx.db_session
    service = CustomerService(db_session)

    customer = await service.get_customer_by_id(customer_id)

    if not customer:
        return json({"code": 40401, "message": "客户不存在"}, status=404)

    # 归属校验：无「查看全部客户」权限且非本人负责 → 拒绝访问（不暴露客户存在性）
    if scope_user_id is not None and not (
        customer.manager_id == scope_user_id or customer.sales_manager_id == scope_user_id
    ):
        return json({"code": ErrorCodes.FORBIDDEN, "message": "无权访问该客户"}, status=403)

    # CRM 绑定只读信息（写入口仅 /crm-recharge/customers/<id>/binding）
    crm_customer = None
    if customer.crm_customer_id:
        from ..models.crm_recharge import CrmCustomer

        crm_customer = await db_session.scalar(
            select(CrmCustomer).where(CrmCustomer.id == customer.crm_customer_id)
        )

    data = {
        "id": customer.id,
        "company_id": customer.company_id,
        "name": customer.name,
        "account_type": customer.account_type,
        "industry": (
            customer.profile.industry_type.name
            if customer.profile and customer.profile.industry_type
            else None
        ),
        "price_policy": convert_price_policy_to_display(customer.price_policy),  # pyright: ignore[reportArgumentType]
        "manager_id": customer.manager_id,
        "settlement_cycle": customer.settlement_cycle,
        "settlement_type": customer.settlement_type,
        "is_key_customer": customer.is_key_customer,
        "email": customer.email,
        "created_at": customer.created_at.isoformat() if customer.created_at else None,  # pyright: ignore[reportGeneralTypeIssues]
        "erp_system": customer.erp_system,
        "first_payment_date": (
            customer.first_payment_date.isoformat() if customer.first_payment_date else None  # pyright: ignore[reportGeneralTypeIssues]
        ),
        "onboarding_date": (
            customer.onboarding_date.isoformat() if customer.onboarding_date else None  # pyright: ignore[reportGeneralTypeIssues]
        ),
        "sales_manager_id": customer.sales_manager_id,
        "cooperation_status": customer.cooperation_status,
        "is_settlement_enabled": customer.is_settlement_enabled,
        "require_reconciliation": customer.require_reconciliation,
        "is_disabled": customer.is_disabled,
        "is_real_estate": customer.is_real_estate,
        "notes": customer.notes,
        "settlement_account_id": customer.settlement_account_id,
        "settlement_account_name": (
            customer.settlement_account.name if customer.settlement_account else None
        ),
        "crm_customer_id": customer.crm_customer_id,
        "crm_customer_external_id": crm_customer.external_id if crm_customer else None,
        "crm_customer_name": crm_customer.name if crm_customer else None,
    }

    # 添加画像信息
    if customer.profile:
        data["profile"] = {
            "id": customer.profile.id,
            "scale_level": customer.profile.scale_level,
            "consume_level": customer.profile.consume_level,
            "industry_type_id": customer.profile.industry_type_id,
            "industry": (
                customer.profile.industry_type.name if customer.profile.industry_type else None
            ),
            "is_real_estate": customer.is_real_estate,
            "description": customer.profile.description,
            "monthly_avg_shots": customer.profile.monthly_avg_shots,
            "monthly_avg_shots_estimated": customer.profile.monthly_avg_shots_estimated,
            "estimated_annual_spend": (
                float(customer.profile.estimated_annual_spend)
                if customer.profile.estimated_annual_spend is not None
                else None
            ),
            "actual_annual_spend_2025": (
                float(customer.profile.actual_annual_spend_2025)
                if customer.profile.actual_annual_spend_2025 is not None
                else None
            ),
        }
    else:
        data["profile"] = None

    # 添加余额信息（口径与余额管理页一致：包年客户 = 套餐剩余额度，年费不进 CustomerBalance）
    from ..services.package_balance import batch_query_package_info

    package_info = (await batch_query_package_info(db_session, [customer_id])).get(customer_id)

    if customer.balance:
        data["balance"] = {
            "total_amount": (
                float(package_info["remaining_amount"])
                if package_info is not None
                else (float(customer.balance.total_amount) if customer.balance.total_amount else 0)
            ),
            "real_amount": (
                float(customer.balance.real_amount) if customer.balance.real_amount else 0
            ),
            "bonus_amount": (
                float(customer.balance.bonus_amount) if customer.balance.bonus_amount else 0
            ),
            "used_total": float(customer.balance.used_total) if customer.balance.used_total else 0,
            "used_real": float(customer.balance.used_real) if customer.balance.used_real else 0,
            "used_bonus": float(customer.balance.used_bonus) if customer.balance.used_bonus else 0,
        }
    elif package_info is not None:
        # 包年客户无 CustomerBalance 行：余额以套餐剩余额度呈现
        data["balance"] = {
            "total_amount": float(package_info["remaining_amount"]),
            "real_amount": 0,
            "bonus_amount": 0,
            "used_total": 0,
            "used_real": 0,
            "used_bonus": 0,
        }
    else:
        data["balance"] = None

    result = {"code": 0, "message": "success", "data": data}

    # 写入缓存
    await cache_service.set("customer_detail", result, customer_id)

    return json(result)


@customers_bp.post("")
@auth_required
@require_permission("customers:create")
async def create_customer(request: Request):
    """
    创建客户

    Body:
    {
        "company_id": "integer (required)",
        "name": "string (required)",
        "account_type": "string (optional)",
        "industry_type_id": "integer (optional)",
        "manager_id": "number (optional)",
        "sales_manager_id": "number (optional)",
        "settlement_cycle": "string (optional)",
        "settlement_type": "string (optional)",
        "is_key_customer": "boolean (optional)",
        "is_real_estate": "boolean (optional)",
        "email": "string (optional)",
        "settlement_account_id": "integer (optional, 结算账户客户ID, 空=用自身余额, 不能为自身)"
    }
    """
    data = request.json

    # 必填字段验证
    if not data.get("company_id") or not data.get("name"):
        return json({"code": 40001, "message": "公司 ID 和客户名称不能为空"}, status=400)

    # 邮箱格式验证
    email = data.get("email")
    if email:
        email_pattern = r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$"
        if not re.match(email_pattern, email):
            return json({"code": 40002, "message": "邮箱格式不正确"}, status=400)

    # industry_type_id 存在性验证
    industry_type_id = data.get("industry_type_id")
    if industry_type_id is not None:
        from ..models.industry_type import IndustryType

        db_session: AsyncSession = request.ctx.db_session
        result = await db_session.execute(
            select(IndustryType).where(IndustryType.id == industry_type_id)
        )
        if not result.scalar_one_or_none():
            return json({"code": 40004, "message": "行业类型不存在"}, status=400)

    db_session: AsyncSession = request.ctx.db_session
    service = CustomerService(db_session)

    try:
        customer = await service.create_customer(data)
    except ValueError as e:
        return json({"code": 40003, "message": str(e)}, status=400)
    except Exception as e:
        return json({"code": 40003, "message": str(e)}, status=400)

    # 清除缓存
    await cache_service.invalidate_customer_cache()

    return json(
        {
            "code": 0,
            "message": "创建成功",
            "data": {
                "id": customer.id,
                "company_id": customer.company_id,
                "name": customer.name,
            },
        },
        status=201,
    )


@customers_bp.put("/<customer_id:int>")
@auth_required
@require_permission("customers:edit")
async def update_customer(request: Request, customer_id: int):
    """
    更新客户信息

    Body:
    {
        "company_id": "integer (optional, 需唯一)",
        "name": "string (optional)",
        "account_type": "string (optional)",
        "industry": "string (optional)",
        "price_policy": "string (optional)",
        "manager_id": "number (optional)",
        "settlement_cycle": "string (optional)",
        "settlement_type": "string (optional)",
        "is_key_customer": "boolean (optional)",
        "is_real_estate": "boolean (optional)",
        "email": "string (optional)",
        "settlement_account_id": "integer (optional, 结算账户客户ID, null=用自身余额, 不能为自身)"
    }
    """
    data = request.json

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可更新自己负责的客户
    scope_user_id = await customer_scope_user_id(request)
    if scope_user_id is not None:
        db_session: AsyncSession = request.ctx.db_session
        cust = (
            await db_session.execute(
                select(Customer).where(
                    Customer.id == customer_id,
                    Customer.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if cust is None or not (
            cust.manager_id == scope_user_id or cust.sales_manager_id == scope_user_id
        ):
            return json({"code": ErrorCodes.FORBIDDEN, "message": "无权访问该客户"}, status=403)

    # 邮箱格式验证
    email = data.get("email")
    if email:
        email_pattern = r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$"
        if not re.match(email_pattern, email):
            return json({"code": 40002, "message": "邮箱格式不正确"}, status=400)

    # industry_type_id 存在性验证
    industry_type_id = data.get("industry_type_id")
    if industry_type_id is not None:
        from ..models.industry_type import IndustryType

        db_session: AsyncSession = request.ctx.db_session
        result = await db_session.execute(
            select(IndustryType).where(IndustryType.id == industry_type_id)
        )
        if not result.scalar_one_or_none():
            return json({"code": 40004, "message": "行业类型不存在"}, status=400)

    db_session: AsyncSession = request.ctx.db_session
    service = CustomerService(db_session)

    try:
        customer = await service.update_customer(customer_id, data)
    except ValueError as e:
        return json({"code": 40003, "message": str(e)}, status=400)
    except Exception as e:
        return json({"code": 50001, "message": f"更新失败: {str(e)}"}, status=500)

    if not customer:
        return json({"code": 40401, "message": "客户不存在"}, status=404)

    # 清除缓存
    await cache_service.invalidate_customer_cache(customer_id)

    return json(
        {
            "code": 0,
            "message": "更新成功",
            "data": {
                "id": customer.id,
                "company_id": customer.company_id,
                "name": customer.name,
            },
        }
    )


@customers_bp.post("/batch-update")
@auth_required
@require_permission("customers:edit")
async def batch_update_customers(request: Request):
    """
    批量更新客户信息

    Body:
    {
        "customer_ids": [1, 2, 3],  # list[int], 非空，上限 100
        "fields": {                  # dict, 非空，仅包含要更新的字段
            "is_key_customer": true,
            "settlement_cycle": "monthly"
        }
    }
    """
    data = request.json
    if not data:
        return json({"code": 40001, "message": "请求体不能为空"}, status=400)

    customer_ids = data.get("customer_ids")
    fields = data.get("fields")

    if not customer_ids or not isinstance(customer_ids, list) or len(customer_ids) == 0:
        return json({"code": 40002, "message": "customer_ids 不能为空"}, status=400)

    if not fields or not isinstance(fields, dict) or len(fields) == 0:
        return json({"code": 40003, "message": "fields 不能为空"}, status=400)

    db_session: AsyncSession = request.ctx.db_session
    service = CustomerService(db_session)
    current_user = get_current_user(request) or {}

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可批量更新自己负责的客户
    scope_user_id = await customer_scope_user_id(request)
    if scope_user_id is not None:
        # 仅「存在但不归属当前用户」的客户判定为越权；已删除/软删除/
        # 不存在的 id 不属于越权——服务层 batch_update_customers 会对
        # 不存在的 id 逐条记入 failed_list（「客户不存在」）并继续处理其余客户。
        scoped_ids = set(
            (
                await db_session.execute(
                    select(Customer.id).where(
                        Customer.id.in_(customer_ids),
                        Customer.deleted_at.is_(None),
                        or_(
                            Customer.manager_id == scope_user_id,
                            Customer.sales_manager_id == scope_user_id,
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
        existing_ids = set(
            (
                await db_session.execute(
                    select(Customer.id).where(
                        Customer.id.in_(customer_ids),
                        Customer.deleted_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        if existing_ids - scoped_ids:
            return json(
                {"code": ErrorCodes.FORBIDDEN, "message": "无权访问所选客户中的部分客户"},
                status=403,
            )

    try:
        result = await service.batch_update_customers(
            customer_ids=customer_ids,
            fields=fields,
            current_user=current_user,
        )
    except ValueError as e:
        return json({"code": 40004, "message": str(e)}, status=400)
    except Exception as e:
        return json({"code": 50001, "message": f"批量更新失败: {str(e)}"}, status=500)

    return json(
        {
            "code": 0,
            "message": "批量更新完成",
            "data": {
                "success": True,
                "total": result["total"],
                "success_count": result["success_count"],
                "failed_count": result["failed_count"],
                "failed_list": result["failed_list"],
            },
        }
    )


@customers_bp.delete("/<customer_id:int>")
@auth_required
@require_permission("customers:delete")
async def delete_customer(request: Request, customer_id: int):
    """删除客户（软删除）"""
    db_session: AsyncSession = request.ctx.db_session
    service = CustomerService(db_session)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可删除自己负责的客户
    scope_user_id = await customer_scope_user_id(request)
    if scope_user_id is not None:
        cust = (
            await db_session.execute(
                select(Customer).where(
                    Customer.id == customer_id,
                    Customer.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if cust is None or not (
            cust.manager_id == scope_user_id or cust.sales_manager_id == scope_user_id
        ):
            return json({"code": ErrorCodes.FORBIDDEN, "message": "无权访问该客户"}, status=403)

    success = await service.delete_customer(customer_id)

    if not success:
        return json({"code": 40401, "message": "客户不存在"}, status=404)

    # 清除缓存
    await cache_service.invalidate_customer_cache(customer_id)

    return json({"code": 0, "message": "删除成功"})


@customers_bp.get("/<customer_id:int>/profile")
@auth_required
@require_permission("customers:view")
async def get_profile(request: Request, customer_id: int):
    """获取客户画像"""
    db_session: AsyncSession = request.ctx.db_session
    service = CustomerService(db_session)

    # 先检查客户是否存在
    customer = await service.get_customer_by_id(customer_id)
    if not customer:
        return json({"code": 40401, "message": "客户不存在"}, status=404)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可查看自己负责的客户画像
    scope_user_id = await customer_scope_user_id(request)
    if scope_user_id is not None and not (
        customer.manager_id == scope_user_id or customer.sales_manager_id == scope_user_id
    ):
        return json({"code": ErrorCodes.FORBIDDEN, "message": "无权访问该客户"}, status=403)

    profile = await service.get_customer_profile(customer_id)

    if not profile:
        return json({"code": 0, "message": "success", "data": None})

    return json(
        {
            "code": 0,
            "message": "success",
            "data": {
                "id": profile.id,
                "scale_level": profile.scale_level,
                "consume_level": profile.consume_level,
                "industry_type_id": profile.industry_type_id,
                "industry": profile.industry_type.name if profile.industry_type else None,
                "is_real_estate": customer.is_real_estate,
                "description": profile.description,
                "monthly_avg_shots": profile.monthly_avg_shots,
                "monthly_avg_shots_estimated": profile.monthly_avg_shots_estimated,
                "estimated_annual_spend": (
                    float(profile.estimated_annual_spend)  # pyright: ignore[reportArgumentType]
                    if profile.estimated_annual_spend is not None
                    else None
                ),
                "actual_annual_spend_2025": (
                    float(profile.actual_annual_spend_2025)  # pyright: ignore[reportArgumentType]
                    if profile.actual_annual_spend_2025 is not None
                    else None
                ),
            },
        }
    )


@customers_bp.put("/<customer_id:int>/profile")
@auth_required
@require_permission("customers:edit")
async def update_profile(request: Request, customer_id: int):
    """
    创建或更新客户画像

    Body:
    {
        "scale_level": "string (optional)",
        "consume_level": "string (optional)",
        "industry": "string (optional)",
        "is_real_estate": "boolean (optional)",
        "description": "string (optional)"
    }
    """
    db_session: AsyncSession = request.ctx.db_session
    service = CustomerService(db_session)

    # 先检查客户是否存在
    customer = await service.get_customer_by_id(customer_id)
    if not customer:
        return json({"code": 40401, "message": "客户不存在"}, status=404)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可更新自己负责客户的画像
    scope_user_id = await customer_scope_user_id(request)
    if scope_user_id is not None and not (
        customer.manager_id == scope_user_id or customer.sales_manager_id == scope_user_id
    ):
        return json({"code": ErrorCodes.FORBIDDEN, "message": "无权访问该客户"}, status=403)

    profile = await service.create_or_update_profile(customer_id, request.json)

    return json(
        {
            "code": 0,
            "message": "更新成功",
            "data": {
                "id": profile.id,
                "scale_level": profile.scale_level,
                "consume_level": profile.consume_level,
                "industry_type_id": profile.industry_type_id,
                "industry": profile.industry_type.name if profile.industry_type else None,
                "is_real_estate": customer.is_real_estate,
                "description": profile.description,
                "monthly_avg_shots": profile.monthly_avg_shots,
                "monthly_avg_shots_estimated": profile.monthly_avg_shots_estimated,
                "estimated_annual_spend": (
                    float(profile.estimated_annual_spend)  # pyright: ignore[reportArgumentType]
                    if profile.estimated_annual_spend is not None
                    else None
                ),
                "actual_annual_spend_2025": (
                    float(profile.actual_annual_spend_2025)  # pyright: ignore[reportArgumentType]
                    if profile.actual_annual_spend_2025 is not None
                    else None
                ),
            },
        }
    )


@customers_bp.post("/import")
@auth_required
@require_permission("customers:import")
async def import_customers(request: Request):
    """
    Excel 批量导入客户

    Form:
    - file: Excel 文件 (.xlsx)

    Query:
    - dry_run: 可选，true/1/yes/on 时仅预检查（完整行级校验、不落库），
      返回可入库条数 + 错误列表（含行号），供前端二次确认

    Excel 列要求:
    - company_id (integer, required)
    - name (必填)
    - account_type (可选)
    - industry (可选)
    - price_policy (可选)
    - settlement_cycle (可选)
    - settlement_type (可选)
    - is_key_customer (可选，true/false)
    - email (可选)
    - manager (可选，运营经理中文姓名/用户名，入库转 user_id)
    - sales_manager (可选，销售经理中文姓名/用户名，入库转 user_id)
    """
    files = request.files
    if "file" not in files:  # pyright: ignore[reportOperatorIssue]
        return json({"code": 40001, "message": "请上传 Excel 文件"}, status=400)

    excel_file = files["file"][0]  # pyright: ignore[reportOptionalSubscript]
    if not excel_file.name.endswith(".xlsx"):
        return json({"code": 40002, "message": "请上传 .xlsx 格式的文件"}, status=400)

    try:
        # 读取 Excel 文件（自动丢弃模板第 2 行的中文说明行）。
        # pd.read_excel 是 CPU+I/O 密集的同步调用，10MB xlsx 可阻塞事件循环数百毫秒至数秒，
        # 与 packages/pricing/imports 三处导入端点保持一致的 to_thread 处理。
        df = await asyncio.to_thread(read_import_dataframe, excel_file.body, "company_id")

        # 必填列检查
        required_columns = ["company_id", "name"]
        missing_columns = [col for col in required_columns if col not in df.columns]
        if missing_columns:
            return json(
                {
                    "code": 40003,
                    "message": f"Excel 缺少必填列：{', '.join(missing_columns)}",
                },
                status=400,
            )

        # 转换数据为字典列表
        customers_data = df.to_dict(orient="records")
        # 保留与 Excel 对齐的原始行号：read_import_dataframe 刻意保留索引标签
        # （第 idx 行数据对应 Excel 行 idx+2），但 to_dict(orient="records") 丢弃了索引；
        # 这里把行号写入每条记录，供行业映射错误与 batch_create_customers 的行级错误
        # 定位到真实 Excel 行（行业剔除后的行不再使后续行号错位）。
        for idx, record in zip(df.index, customers_data):
            record["_row_num"] = int(idx) + 2  # Excel 行号（含表头）

        # 处理 industry 列：将行业类型名称转换为 industry_type_id

        from ..models.industry_type import IndustryType

        db_session: AsyncSession = request.ctx.db_session
        industry_result = await db_session.execute(select(IndustryType))
        industry_map = {it.name: it.id for it in industry_result.scalars().all()}

        industry_errors: list[str] = []
        valid_rows: list[dict] = []
        for row in customers_data:
            industry_name = row.get("industry")
            # pandas 空单元格为 NaN，bool(NaN) 为 True，须先归一化为 None 避免虚假行级错误
            if isinstance(industry_name, float) and math.isnan(industry_name):
                industry_name = None
            if industry_name:
                if industry_name not in industry_map:
                    industry_errors.append(
                        f"行{row['_row_num']}: 行业类型 '{industry_name}' 不存在"
                    )
                    continue
                row["industry_type_id"] = industry_map[industry_name]
                del row["industry"]
            valid_rows.append(row)

        # 处理运营经理/销售经理列：中文姓名 → 用户 ID（与 users/options 一致，
        # 仅匹配启用用户；姓名展示为 real_name，username 兜底）。找不到的行级报错，
        # 不阻导入整体。
        from ..models.users import User

        manager_result = await db_session.execute(
            select(User.id, User.real_name, User.username).where(User.is_active.is_(True))
        )
        # real_name 无唯一约束（仅 username unique），重名用户存在时按姓名
        # 静默绑定会错配到任意同名人；此处收集同名全部候选，解析时要求唯一
        manager_by_real_name: dict[str, list[int]] = {}
        manager_by_username: dict[str, int] = {}
        for uid, real_name, username in manager_result.all():
            if real_name:
                manager_by_real_name.setdefault(real_name, []).append(uid)
            if username:
                manager_by_username[username] = uid

        manager_errors: list[str] = []

        def _resolve_manager_id(
            row: dict, column: str, label: str
        ) -> tuple[int | None, str | None]:
            """按中文姓名/用户名解析经理 user_id。

            返回 (user_id, error)：解析失败时 user_id=None 且 error 为行级错误文案；
            列未填/空值 → (None, None)。
            """
            value = row.get(column)
            # pandas 空单元格为 NaN
            if isinstance(value, float) and math.isnan(value):
                return None, None
            if value is None:
                return None, None
            if not isinstance(value, str):
                value = str(value)
            value = value.strip()
            if not value:
                return None, None
            name_ids = manager_by_real_name.get(value)
            if name_ids is not None:
                if len(name_ids) > 1:
                    return None, (
                        f"行{row['_row_num']}: {label} '{value}' 对应多个启用用户，请改用用户名填写"
                    )
                return name_ids[0], None
            user_id = manager_by_username.get(value)
            if user_id is None:
                return None, (f"行{row['_row_num']}: {label} '{value}' 不存在或已停用")
            return user_id, None

        # 经理姓名校验失败的行整行剔除（与行业映射错误同语义：填了但无法解析
        # 则不入库，而非静默留空——用户以为自己设了经理，实际数据不完整）。
        filtered_rows: list[dict] = []
        for row in valid_rows:
            manager_id, manager_err = _resolve_manager_id(row, "manager", "运营经理")
            sales_manager_id, sales_err = _resolve_manager_id(row, "sales_manager", "销售经理")
            if manager_err or sales_err:
                if manager_err:
                    manager_errors.append(manager_err)
                if sales_err:
                    manager_errors.append(sales_err)
                continue
            if manager_id is not None:
                row["manager_id"] = manager_id
            if sales_manager_id is not None:
                row["sales_manager_id"] = sales_manager_id
            # 原始中文列不再传给服务层（避免未知列被忽略/污染）
            row.pop("manager", None)
            row.pop("sales_manager", None)
            filtered_rows.append(row)
        valid_rows = filtered_rows

        # 处理 settlement_account_id 列：结算账户客户编号（company_id）→ customer.id。
        # 导出侧输出的是 company_id（用户可读主键，与 company_id 列同一命名空间），
        # 因此两侧互逆；DB 内部主键 id 不出现在 Excel 语境中。
        # 校验语义与 CustomerService.update_customer 一致：自引用拒绝、目标必须存在
        # 且未软删；填了但无法解析的行整行剔除（不静默留空——用户以为设了结算账户，
        # 实际数据不完整，扣款会走错余额）。
        # 存在性判定为「DB 已有 或 本批次导入数据中」：全量回灌场景下结算账户客户
        # 可能就在本次 Excel 里、尚未 flush，DB 查不到但引用合法。
        if any("settlement_account_id" in row for row in valid_rows):
            from ..models.customers import Customer as _Customer

            account_result = await db_session.execute(
                select(_Customer.id, _Customer.company_id).where(_Customer.deleted_at.is_(None))
            )
            account_by_company_id = {row[1]: row[0] for row in account_result.all()}

            # 本批次正在导入的 company_id 集合。必须在 settlement 校验循环之前收集，
            # 且覆盖全部行（含前向引用：目标行可出现在引用行之后）。
            batch_company_ids: set[int] = set()
            for row in valid_rows:
                raw_cid = row.get("company_id")
                if raw_cid is None:
                    continue
                if isinstance(raw_cid, float):
                    # pandas 空单元格为 NaN；company_id 列混入空单元格会提升为 float64
                    if math.isnan(raw_cid):
                        continue
                    batch_company_ids.add(int(raw_cid))
                elif isinstance(raw_cid, int):
                    batch_company_ids.add(raw_cid)
                else:
                    try:
                        batch_company_ids.add(int(str(raw_cid).strip()))
                    except ValueError:
                        continue

            account_rows: list[dict] = []
            for row in valid_rows:
                if "settlement_account_id" not in row:
                    account_rows.append(row)
                    continue
                raw_account = row.get("settlement_account_id")
                # pandas 空单元格为 NaN；bool(NaN)=True，必须先归一化
                if isinstance(raw_account, float) and math.isnan(raw_account):
                    raw_account = None
                if raw_account is None or (
                    isinstance(raw_account, str) and not raw_account.strip()
                ):
                    row["settlement_account_id"] = None
                    account_rows.append(row)
                    continue
                try:
                    if isinstance(raw_account, float):
                        # pandas 读 Excel 时，整数列混入空单元格会整列提升为 float64
                        # （547 → 547.0），int(str(547.0)) 会 ValueError，必须直接 int(float)
                        if not raw_account.is_integer():
                            raise ValueError
                        account_company_id = int(raw_account)
                    elif isinstance(raw_account, int):
                        account_company_id = int(raw_account)
                    else:
                        # 字符串：strip 后 int，兼容用户手填 "547"
                        account_company_id = int(str(raw_account).strip())
                except (ValueError, TypeError):
                    manager_errors.append(
                        f"行{row['_row_num']}: 结算账户客户编号 '{raw_account}' 不是有效整数"
                    )
                    continue
                if account_company_id == row.get("company_id"):
                    manager_errors.append(f"行{row['_row_num']}: 结算账户不能为客户自身")
                    continue
                if account_company_id in account_by_company_id:
                    # DB 已有客户：直接解析为 customer.id
                    row["settlement_account_id"] = account_by_company_id[account_company_id]
                elif account_company_id in batch_company_ids:
                    # 目标在本批次导入数据中但尚未 flush（无 customer.id）：保留
                    # company_id 语义并打标记，由 service 层 flush 后解析为 customer.id
                    row["settlement_account_id"] = account_company_id
                    row["_settlement_account_pending_company_id"] = account_company_id
                else:
                    manager_errors.append(
                        f"行{row['_row_num']}: 结算账户客户编号 {account_company_id} 不存在"
                    )
                    continue
                account_rows.append(row)
            valid_rows = account_rows

        # 处理 is_key_customer 列
        for row in customers_data:
            if "is_key_customer" in row:
                val = row["is_key_customer"]
                if isinstance(val, bool):
                    row["is_key_customer"] = val
                elif isinstance(val, str):
                    row["is_key_customer"] = val.lower() in ["true", "是", "1"]
                elif isinstance(val, float) and math.isnan(val):
                    # pandas 空单元格为 NaN，bool(NaN) = True，需特殊处理
                    row["is_key_customer"] = False
                else:
                    row["is_key_customer"] = bool(val) if val is not None else False

        db_session: AsyncSession = request.ctx.db_session
        service = CustomerService(db_session)

        # 预检查（dry_run=true）：完整行级校验但不落库，返回可入库条数与全部错误（含行号）；
        # 前端据此展示「将入库 N 条 / 错误 M 条」并二次确认后才真正入库。
        dry_run = request.args.get("dry_run", "").lower() in ("1", "true", "yes", "on")
        success_count, service_errors = await service.batch_create_customers(
            valid_rows, dry_run=dry_run
        )
        # 行业映射阶段的行级错误必须保留：原实现直接赋值覆盖 errors，
        # 使「行业类型不存在」等校验结果被静默丢弃，用户误以为全部导入成功。
        errors = industry_errors + manager_errors + service_errors

        if dry_run:
            return json(
                {
                    "code": 0,
                    "message": "预检查完成",
                    "data": {
                        "dry_run": True,
                        "success_count": success_count,
                        "error_count": len(errors),
                        "errors": errors[:50],  # 预检阶段展示更多错误便于确认
                    },
                }
            )

        # 清除客户列表缓存
        await cache_service.invalidate_customer_cache()

        # 记录批量导入审计日志
        summary = build_batch_audit_summary(
            operation="customer_import",
            total_count=len(customers_data),
            success_count=success_count,
            failed_count=len(errors),
            details=errors[:10],
        )

        current_user = get_current_user(request)

        await create_audit_entry(
            db_session=db_session,
            user_id=current_user.get("user_id") if current_user else None,
            action="batch_create",
            module="customers",
            record_id=None,  # 批量操作
            record_type="customer",
            changes={"after": {"count": success_count}},
            operation_type="batch",
            extra_metadata=summary,
            ip_address=request.headers.get(
                "x-real-ip", request.headers.get("x-forwarded-for", request.ip)
            ),
            auto_commit=False,
        )

        return json(
            {
                "code": 0,
                "message": "导入完成",
                "data": {
                    "success_count": success_count,
                    "error_count": len(errors),
                    "errors": errors[:10],  # 最多返回 10 条错误信息
                },
            }
        )

    except Exception:
        # 不把 str(e) 原样回传前端：可能泄露数据库约束名/驱动报错等内部实现细节
        # （与 pricing.py / invoices.py 导入端点同一处理方式）。
        logger.exception("客户导入失败")
        return json({"code": 50001, "message": "导入失败，请稍后重试"}, status=500)


@customers_bp.get("/import-template")
@auth_required
@require_permission("customers:import")
async def download_import_template(request: Request):
    """下载 Excel 导入模板"""
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter

    # 创建 Excel 工作簿
    wb = Workbook()
    ws = wb.active
    assert ws is not None  # 新建 Workbook 必有活动工作表
    ws.title = "客户导入模板"

    # 设置表头（纯英文列名，与 pd.read_excel 解析的列名一致）
    # 第二行添加中文说明作为提示
    headers = [
        "company_id",
        "name",
        "manager",
        "sales_manager",
        "account_type",
        "industry",
        "price_policy",
        "settlement_type",
        "settlement_cycle",
        "is_key_customer",
        "is_real_estate",
        "email",
        "erp_system",
        "first_payment_date",
        "onboarding_date",
        "cooperation_status",
        "is_settlement_enabled",
        "require_reconciliation",
        "is_disabled",
        "notes",
        "settlement_account_id",
        "scale_level",
        "consume_level",
        "monthly_avg_shots",
        "monthly_avg_shots_estimated",
        "estimated_annual_spend",
        "actual_annual_spend_2025",
    ]
    ws.append(headers)  # pyright: ignore[reportOptionalMemberAccess]

    # 添加中文说明行（不作为数据行，仅提示用户）
    # 合作状态提示实时取自 cooperation_statuses 表（与「合作状态」页面可配置值
    # 保持一致，避免模板提示与页面新增/编辑的枚举脱节）
    from ..models.cooperation_status import CooperationStatus

    db_session: AsyncSession = request.ctx.db_session
    status_result = await db_session.execute(
        select(CooperationStatus).where(CooperationStatus.deleted_at.is_(None))
    )
    cooperation_status_hint = ", ".join(
        f"{cs.value}={cs.name}" for cs in status_result.scalars().all()
    )
    notes = [
        "必填：唯一整数",
        "必填：客户名称",
        "可选：运营经理中文姓名或用户名",
        "可选：销售经理中文姓名或用户名",
        "可选：正式账号/客户测试账号/内部账号",
        "可选：行业类型",
        "可选：定价/阶梯/包年",
        "可选：prepaid=预付费, postpaid=后付费",
        "可选：daily=日结, weekly=周结, monthly=月结, quarterly=季结, yearly=年结",
        "可选：true/false",
        "可选：true/false（是否房产客户）",
        "可选：邮箱地址",
        "可选：所属 ERP 系统",
        "可选：YYYY-MM-DD 格式",
        "可选：YYYY-MM-DD 格式",
        f"可选：{cooperation_status_hint}",
        "可选：true/false",
        "可选：true/false",
        "可选：true/false",
        "可选：备注信息",
        "可选：结算账户客户编号（company_id），留空=用自身余额，不能为自身",
        "可选：S/A/B/C/D/E",
        "可选：C1/C2/C3/C4/C5/C6",
        "可选：整数",
        "可选：整数",
        "可选：金额",
        "可选：金额",
    ]
    ws.append(notes)  # pyright: ignore[reportOptionalMemberAccess]

    # 设置列宽
    for col_num in range(1, len(headers) + 1):
        ws.column_dimensions[get_column_letter(col_num)].width = 25

    # 不写示例数据行：read_import_dataframe 只丢弃第 2 行中文说明行，第 3 行
    # 示例数据会被当作真实客户导入（示例客户编号 100001 若已存在会整行报错，
    # 干扰用户判断）。示例值已并入第 2 行说明文字。

    # 生成文件
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    return raw(
        output.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="客户导入模板.xlsx"'},
    )


@customers_bp.get("/export")
@auth_required
@require_permission("customers:export")
async def export_customers(request: Request):
    """
    Excel 导出客户列表

    Query:
    - keyword: 关键词
    - account_type: 账号类型
    - industry: 行业类型
    - scale_level: 规模等级
    - consume_level: 消费等级
    - manager_id: 运营经理 ID
    - sales_manager_id: 商务经理 ID
    - settlement_type: 结算方式
    - is_key_customer: 是否重点客户
    - is_real_estate: 是否房产客户
    - is_settlement_enabled: 是否结算
    - is_disabled: 是否停用
    - require_reconciliation: 是否对账 (true/false)，历史 NULL 视为「否」
    - incomplete_profile: 待完善画像
    - mine: 我的客户
    """
    # 构建筛选条件
    filters = {
        "keyword": request.args.get("keyword"),
        "account_type": request.args.get("account_type"),
        "industry": request.args.get("industry"),
        "scale_level": request.args.get("scale_level"),
        "consume_level": request.args.get("consume_level"),
        "manager_id": (
            int(request.args.get("manager_id")) if request.args.get("manager_id") else None
        ),
        "sales_manager_id": (
            int(request.args.get("sales_manager_id"))
            if request.args.get("sales_manager_id")
            else None
        ),
        "settlement_type": request.args.get("settlement_type"),
    }

    is_key = request.args.get("is_key_customer")
    if is_key is not None:
        filters["is_key_customer"] = is_key.lower() == "true"

    is_real_estate = request.args.get("is_real_estate")
    if is_real_estate is not None:
        filters["is_real_estate"] = is_real_estate.lower() == "true"

    # 是否结算
    is_settlement_enabled = request.args.get("is_settlement_enabled")
    if is_settlement_enabled is not None:
        filters["is_settlement_enabled"] = is_settlement_enabled.lower() == "true"

    # 是否停用
    is_disabled = request.args.get("is_disabled")
    if is_disabled is not None:
        filters["is_disabled"] = is_disabled.lower() == "true"

    # 是否对账（NULL 视为否）：导出与列表同源，先筛选后导出的结果必须一致
    require_reconciliation = request.args.get("require_reconciliation")
    if require_reconciliation is not None:
        filters["require_reconciliation"] = require_reconciliation.lower() == "true"

    # 待完善画像
    incomplete = request.args.get("incomplete_profile")
    if incomplete is not None and incomplete.lower() == "true":
        filters["incomplete_profile"] = True

    # 我的客户
    mine = request.args.get("mine")
    if mine is not None and mine.lower() == "true":
        current_user = get_current_user(request)
        if current_user and current_user.get("user_id"):
            filters["mine_user_id"] = current_user["user_id"]

    # 数据可见性（服务端强制）：无 customers:view_all 时导出同样受限，
    # 只导出当前用户负责的客户，防止通过导出绕过可见性约束。
    scope_user_id = await customer_scope_user_id(request)
    if scope_user_id is not None:
        filters["mine_user_id"] = scope_user_id

    filters = {k: v for k, v in filters.items() if v is not None}

    db_session: AsyncSession = request.ctx.db_session
    service = CustomerService(db_session)

    # 获取所有匹配的客户（不分页，上限 50000 条）
    customers, total_count = await service.get_all_customers(
        page=1, page_size=50000, filters=filters
    )
    # 如果实际匹配数超过导出上限，在导出文件中记录
    _export_limit = 50000

    # 批量解析运营/销售经理 user_id → 中文姓名（real_name 优先，username 兜底，
    # 与导入侧 manager/sales_manager 列解析方向互逆，保证导出文件可回灌）
    from ..models.users import User

    manager_ids = {c.manager_id for c in customers if c.manager_id is not None} | {
        c.sales_manager_id for c in customers if c.sales_manager_id is not None
    }
    manager_name_map: dict[int, str] = {}
    if manager_ids:
        users_result = await db_session.execute(
            select(User.id, User.real_name, User.username).where(User.id.in_(manager_ids))
        )
        for uid, real_name, username in users_result.all():
            manager_name_map[uid] = real_name or username or str(uid)

    # 转换为 DataFrame
    data = []
    for c in customers:
        data.append(
            {
                # === 基础字段（11个） ===
                "company_id": c.company_id,
                "name": c.name,
                "manager": manager_name_map.get(c.manager_id) if c.manager_id else None,  # pyright: ignore[reportArgumentType]
                "sales_manager": manager_name_map.get(c.sales_manager_id)
                if c.sales_manager_id
                else None,  # pyright: ignore[reportArgumentType]
                "account_type": c.account_type,
                "industry": (
                    c.profile.industry_type.name
                    if (c.profile and c.profile.industry_type)
                    else None
                ),
                "price_policy": convert_price_policy_to_display(c.price_policy),  # pyright: ignore[reportArgumentType]
                "settlement_type": convert_settlement_type_to_display(c.settlement_type),  # pyright: ignore[reportArgumentType]
                "settlement_cycle": convert_settlement_cycle_to_display(c.settlement_cycle),  # pyright: ignore[reportArgumentType]
                "is_key_customer": "是" if c.is_key_customer else "否",  # pyright: ignore[reportGeneralTypeIssues]
                "is_real_estate": ("是" if c.is_real_estate else "否")  # pyright: ignore[reportGeneralTypeIssues]
                if c.is_real_estate is not None
                else None,
                "email": c.email,
                # === 扩展字段（13个） ===
                "erp_system": c.erp_system,
                "first_payment_date": (
                    c.first_payment_date.strftime("%Y-%m-%d") if c.first_payment_date else None  # pyright: ignore[reportGeneralTypeIssues]
                ),
                "onboarding_date": (
                    c.onboarding_date.strftime("%Y-%m-%d") if c.onboarding_date else None  # pyright: ignore[reportGeneralTypeIssues]
                ),
                "cooperation_status": c.cooperation_status,
                "is_settlement_enabled": ("是" if c.is_settlement_enabled else "否")  # pyright: ignore[reportGeneralTypeIssues]
                if c.is_settlement_enabled is not None
                else None,
                "require_reconciliation": ("是" if c.require_reconciliation else "否")  # pyright: ignore[reportGeneralTypeIssues]
                if c.require_reconciliation is not None
                else None,
                "is_disabled": ("是" if c.is_disabled else "否")  # pyright: ignore[reportGeneralTypeIssues]
                if c.is_disabled is not None
                else None,
                "notes": c.notes,
                # 结算账户（代扣余额）：输出 company_id（用户可读主键），导入端解析回
                # customer.id。导出此前完全缺该列，导致「结算账户」配置在文件链路
                # 中静默丢失（导出→回灌后所有客户退回「用自身余额」）。
                # Customer.settlement_account 已 lazy="selectin"，不触发懒加载。
                "settlement_account_id": (
                    c.settlement_account.company_id if c.settlement_account else None
                ),
                "scale_level": c.profile.scale_level if c.profile else None,
                "consume_level": c.profile.consume_level if c.profile else None,
                "monthly_avg_shots": c.profile.monthly_avg_shots if c.profile else None,
                "monthly_avg_shots_estimated": (
                    c.profile.monthly_avg_shots_estimated if c.profile else None
                ),
                "estimated_annual_spend": (
                    float(c.profile.estimated_annual_spend)
                    if (c.profile and c.profile.estimated_annual_spend)
                    else None
                ),
                "actual_annual_spend_2025": (
                    float(c.profile.actual_annual_spend_2025)
                    if (c.profile and c.profile.actual_annual_spend_2025)
                    else None
                ),
            }
        )

    df = pd.DataFrame(data)

    # 生成 Excel 文件
    output = io.BytesIO()
    df.to_excel(output, index=False, sheet_name="客户列表", engine="openpyxl")  # pyright: ignore[reportArgumentType]  # pandas-stubs 的 WriteExcelBuffer 未含 BytesIO（运行时支持）

    output.seek(0)

    # 生成文件名
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"customers_{timestamp}.xlsx"

    # 返回文件
    return raw(
        output.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ==================== 客户 360 摘要 ====================


@customers_bp.get("/<customer_id:int>/summary")
@auth_required
@require_permission("customers:view")
async def get_customer_summary(request: Request, customer_id: int):
    """获取客户 360 预览摘要数据"""

    db: AsyncSession = request.ctx.db_session

    # 既有缺陷修复：原代码调用不存在的 `service.get_customer_detail`（该端点对所有客户 500）。
    # 统一走 `get_customer_by_id`（已 selectinload profile/balance），再补可见性校验。
    service = CustomerService(db)
    customer = await service.get_customer_by_id(customer_id)
    if not customer:
        return json({"code": 404, "message": "Customer not found"}, status=404)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可查看自己负责客户
    scope_user_id = await customer_scope_user_id(request)
    if scope_user_id is not None and not (
        customer.manager_id == scope_user_id or customer.sales_manager_id == scope_user_id
    ):
        return json({"code": ErrorCodes.FORBIDDEN, "message": "无权访问该客户"}, status=403)

    # 格式化返回数据 — 通过 profile/balance 关系访问属性
    profile = customer.profile
    balance = customer.balance
    # 包年客户年费不进 CustomerBalance：余额文案以「套餐剩余额度」呈现
    from ..services.package_balance import batch_query_package_info

    package_info = (await batch_query_package_info(db, [customer_id])).get(customer_id)
    if package_info is not None:
        balance_display = f"¥{float(package_info['remaining_amount']):,.0f}"
    elif balance and balance.total_amount is not None:
        balance_display = f"¥{float(balance.total_amount):,.0f}"
    else:
        balance_display = "N/A"
    return json(
        {
            "code": 0,
            "data": {
                "name": customer.name,
                "industry": (
                    profile.industry_type.name if profile and profile.industry_type else None
                ),
                "scale_level": profile.scale_level if profile else None,
                "consume_level": profile.consume_level if profile else None,
                "balance": balance_display,
                "usage_30d": "N/A",
                "health": "—",
                "health_class": "",
                "forecast_days": "—",
                "recent_events": [],
            },
        }
    )


@customers_bp.get("/<customer_id:int>/related")
@auth_required
@require_permission("customers:view")
async def get_related_customers(request: Request, customer_id: int):
    """获取关联客户推荐（同行业同规模）"""

    db: AsyncSession = request.ctx.db_session

    customer = await db.get(Customer, customer_id)
    if not customer:
        return json({"code": 404, "message": "Customer not found"}, status=404)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可查看自己负责客户
    scope_user_id = await customer_scope_user_id(request)
    if scope_user_id is not None and not (
        customer.manager_id == scope_user_id or customer.sales_manager_id == scope_user_id
    ):
        return json({"code": ErrorCodes.FORBIDDEN, "message": "无权访问该客户"}, status=403)

    related_filters = [
        Customer.id != customer_id,
        Customer.industry_type == customer.industry_type,  # pyright: ignore[reportAttributeAccessIssue]
        Customer.scale_level == customer.scale_level,  # pyright: ignore[reportAttributeAccessIssue]
    ]
    # 数据可见性（服务端强制）：无 customers:view_all 时推荐列表仅限自己负责的客户。
    # 过滤并入 SQL WHERE 后再 limit，避免「先截断后过滤」导致欠返回
    # （同行业/同规模前 4 条候选若均非当前用户负责则结果为空）。
    if scope_user_id is not None:
        related_filters.append(
            or_(
                Customer.manager_id == scope_user_id,
                Customer.sales_manager_id == scope_user_id,
            )
        )
    result = await db.execute(select(Customer).where(*related_filters).limit(4))

    related = []
    for c in result.scalars():
        related.append(
            {
                "id": c.id,
                "name": c.name,
                "industry": c.industry_type,  # pyright: ignore[reportAttributeAccessIssue]
                "scale_level": c.scale_level,  # pyright: ignore[reportAttributeAccessIssue]
                "health": "—",
            }
        )

    return json({"code": 0, "data": related})


@customers_bp.get("/<customer_id:int>/balance-forecast")
@auth_required
@require_permission("customers:view")
async def get_balance_forecast(request: Request, customer_id: int):
    """余额耗尽预测"""

    db: AsyncSession = request.ctx.db_session

    customer = await db.get(Customer, customer_id)
    if not customer:
        return json({"code": 404, "message": "Customer not found"}, status=404)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可查看自己负责客户
    scope_user_id = await customer_scope_user_id(request)
    if scope_user_id is not None and not (
        customer.manager_id == scope_user_id or customer.sales_manager_id == scope_user_id
    ):
        return json({"code": ErrorCodes.FORBIDDEN, "message": "无权访问该客户"}, status=403)

    # 简单预测：如果有余额和消耗数据，计算预计天数
    # 注意：customer.balance 是关联的 ORM 对象，必须取其 total_amount 数值；
    # 包年客户年费不进 CustomerBalance，余额取「套餐剩余额度」（与其余页面一致）。
    from ..services.package_balance import batch_query_package_info

    package_info = (await batch_query_package_info(db, [customer_id])).get(customer_id)
    if package_info is not None:
        balance = float(package_info["remaining_amount"])
    else:
        balance_obj = getattr(customer, "balance", None)
        balance = (
            float(balance_obj.total_amount) if (balance_obj and balance_obj.total_amount) else 0
        )
    # 日均消耗暂时返回 0，需要消耗记录表来计算
    daily_avg = 0

    if daily_avg > 0:
        days_left = int(balance / daily_avg)
        status = "warning" if days_left <= 7 else "ok"
    else:
        days_left = None
        status = "safe"

    return json(
        {
            "code": 0,
            "data": {
                "days_left": days_left,
                "daily_avg": daily_avg,
                "balance": balance,
                "status": status,
            },
        }
    )


@customers_bp.post("/<customer_id:int>/follow-up")
@auth_required
@require_permission("customers:edit")
async def create_follow_up(request: Request, customer_id: int):
    """创建客户跟进记录"""

    db: AsyncSession = request.ctx.db_session

    customer = await db.get(Customer, customer_id)
    if not customer:
        return json({"code": 404, "message": "Customer not found"}, status=404)

    # 数据可见性（服务端强制）：无 customers:view_all 时仅可为自己负责的客户创建跟进记录
    scope_user_id = await customer_scope_user_id(request)
    if scope_user_id is not None and not (
        customer.manager_id == scope_user_id or customer.sales_manager_id == scope_user_id
    ):
        return json({"code": ErrorCodes.FORBIDDEN, "message": "无权访问该客户"}, status=403)

    data = request.json or {}
    follow_up_type = data.get("type", "general")
    note = data.get("note", "")

    # 记录审计日志
    operator_id = request.ctx.user["user_id"]
    await create_audit_entry(
        db,
        user_id=operator_id,
        action="customer_follow_up",
        module="customers",
        record_type="customer",
        record_id=customer_id,
        changes={"type": follow_up_type, "note": note},
    )

    # 审计条目已 add 到当前（隐式）事务，直接提交；不要再 begin()，
    # 否则抛 InvalidRequestError: A transaction is already begun
    await db.commit()

    return json(
        {
            "code": 0,
            "message": "跟进记录已创建",
            "data": {"customer_id": customer_id, "type": follow_up_type, "note": note},
        }
    )
