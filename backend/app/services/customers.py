"""客户管理服务"""

import logging
import math
import re
from datetime import date, datetime
from typing import Any, List, Optional, Tuple, Union

from sqlalchemy import String, and_, case, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, selectinload

from ..cache.base import cache_service
from ..models.billing import CustomerBalance
from ..models.customers import Customer, CustomerProfile
from ..models.industry_type import IndustryType
from ..repository import CustomerRepositoryProtocol
from ..utils.audit_helpers import build_batch_audit_summary, create_audit_entry

logger = logging.getLogger(__name__)

# 允许排序的字段白名单
# Customer 表原生字段
ALLOWED_SORT_FIELDS = {
    "id",
    "company_id",
    "name",
    "account_type",
    "created_at",
    "updated_at",
    "settlement_type",
    "manager_id",
    "sales_manager_id",
    "is_key_customer",
    # CustomerProfile 表字段（需 JOIN）
    "industry_type_id",
    "industry",
    "scale_level",
    "consume_level",
    # CustomerBalance 表字段（需 JOIN）
    "balance",
    # 占位字段（无实际 DB 列，排序时退化为按 id 排序）
    "usage_30d",
    "health",
}
VALID_SORT_ORDERS = {"asc", "desc"}

# customers.name 列类型 VARCHAR(200)。超长若不前置拦截，会由 DB 抛 DataError，
# 路由层 except Exception 把原始英文 SQL 错误透给用户（E2E 实测 CI 日志出现该错误）。
CUSTOMER_NAME_MAX_LENGTH = 200


def validate_customer_name(name: Any) -> None:
    """客户名称长度校验（与 customers.name 列定长保持一致）。"""
    if isinstance(name, str) and len(name) > CUSTOMER_NAME_MAX_LENGTH:
        raise ValueError(f"客户名称不能超过 {CUSTOMER_NAME_MAX_LENGTH} 个字符")


# 账号类型映射：Excel 值 → 数据库存储值
ACCOUNT_TYPE_MAP = {
    "正式": "正式账号",
    "客户测试账号": "客户测试账号",
    "众趣内部": "内部账号",
}


def convert_account_type(value: Optional[str]) -> Optional[str]:
    """将 Excel 中的账号类型转换为数据库存储值"""
    if not value:
        return None
    return ACCOUNT_TYPE_MAP.get(str(value).strip(), str(value).strip())


def convert_bool_field(value: Optional[Union[str, bool, int]]) -> Optional[bool]:
    """将 Excel 中的是/否转换为布尔值"""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    val = str(value).strip().lower()
    if val in ("是", "true", "1", "yes"):
        return True
    if val in ("否", "false", "0", "no"):
        return False
    return None


def convert_date_field(value: Optional[Any]) -> Optional[str]:
    """将 Excel 日期值转换为 YYYY-MM-DD 字符串"""
    if value is None:
        return None
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d")
    val = str(value).strip()
    if not val or val in ("#N/A", "None"):
        return None

    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%Y%m%d"):
        try:
            return datetime.strptime(val, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def parse_date_to_object(value: Optional[Any]) -> Optional[date]:
    """将前端日期字符串转换为 datetime.date 对象"""
    if value is None:
        return None
    # datetime 是 date 的子类，但 DATE 列需要纯 date 对象：
    # pd.read_excel 会把 Excel 日期型单元格解析为 datetime/Timestamp，
    # 这里统一归一化为 date，避免把带时间分量的对象交给日期列。
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    val = str(value).strip()
    if not val or val in ("#N/A", "None"):
        return None
    # 兼容历史导入的多种日期格式（YYYY-MM-DD / YYYY/MM/DD / MM/DD/YYYY / YYYYMMDD），
    # 解析失败返回 None（由调用方行级校验兜底，不在此处抛错中断整批导入）。
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%Y%m%d"):
        try:
            return datetime.strptime(val, fmt).date()
        except ValueError:
            continue
    return None


def convert_settlement_type_to_storage(value: Optional[str]) -> Optional[str]:
    """将前端/导入的中文值转换为数据库存储的英文标识符

    中文「预付费/后付费」→ 英文 `prepaid/postpaid`；已是英文存储值则原样返回；
    未知值返回 None（由调用方报行级错误兜底）。
    """
    if not value:
        return None
    if value in SETTLEMENT_TYPE_MAP:
        return SETTLEMENT_TYPE_MAP[value]
    if value in SETTLEMENT_TYPE_REVERSE_MAP:
        return value
    return None


# 计费模式转换
PRICE_POLICY_MAP = {"定价": "pricing", "阶梯": "tiered", "包年": "yearly"}
PRICE_POLICY_REVERSE_MAP = {v: k for k, v in PRICE_POLICY_MAP.items()}

# 结算方式转换
SETTLEMENT_TYPE_MAP = {"预付费": "prepaid", "后付费": "postpaid"}
SETTLEMENT_TYPE_REVERSE_MAP = {v: k for k, v in SETTLEMENT_TYPE_MAP.items()}

# 结算周期转换
SETTLEMENT_CYCLE_MAP = {
    "日结": "daily",
    "周结": "weekly",
    "月结": "monthly",
    "季结": "quarterly",
    "年结": "yearly",
}
SETTLEMENT_CYCLE_REVERSE_MAP = {v: k for k, v in SETTLEMENT_CYCLE_MAP.items()}


def convert_price_policy_to_storage(value: str) -> Optional[str]:
    """将导入的中文计费模式转换为数据库存储的英文标识符

    中文「定价/阶梯/包年」→ 英文 `pricing/tiered/yearly`；已是英文存储值则
    原样返回；未知值返回 None，由调用方报行级错误（禁止静默透传脏值落库）。
    """
    if not value:
        return None
    if value in PRICE_POLICY_MAP:
        return PRICE_POLICY_MAP[value]
    if value in PRICE_POLICY_REVERSE_MAP:
        return value
    return None


def convert_price_policy_to_display(value: str) -> str:
    return PRICE_POLICY_REVERSE_MAP.get(value, value)


def convert_settlement_type_to_display(value: str) -> str:
    return SETTLEMENT_TYPE_REVERSE_MAP.get(value, value)


def convert_settlement_cycle_to_storage(value: Optional[str]) -> Optional[str]:
    """将导入的中文结算周期转换为数据库存储的英文标识符

    中文「日结/周结/月结/季结/年结」→ 英文 `daily/weekly/monthly/quarterly/yearly`；
    已是英文存储值则原样返回；未知值返回 None，由调用方报行级错误（禁止静默透传）。
    """
    if not value:
        return None
    if value in SETTLEMENT_CYCLE_MAP:
        return SETTLEMENT_CYCLE_MAP[value]
    if value in SETTLEMENT_CYCLE_REVERSE_MAP:
        return value
    return None


def convert_settlement_cycle_to_display(value: str) -> str:
    """将数据库存储的英文结算周期转换为前端显示的中文"""
    return SETTLEMENT_CYCLE_REVERSE_MAP.get(value, value)


class CustomerService:
    """客户服务类

    支持同步和异步 Session
    """

    def __init__(
        self,
        db_session: Union[AsyncSession, Session],
        customer_repo: Optional[CustomerRepositoryProtocol] = None,
    ):
        self.db = db_session
        self._is_async = isinstance(db_session, AsyncSession)
        # 向后兼容：如果没有传入 repo，则使用 db_session 创建默认 repo
        if customer_repo is not None:
            self.customer_repo = customer_repo
        else:
            from ..repository import CustomerRepository

            self.customer_repo = CustomerRepository(db_session)  # pyright: ignore[reportArgumentType]

    async def get_customer_by_id(self, customer_id: int) -> Optional[Customer]:
        """根据 ID 获取客户"""
        return await self.customer_repo.find_by_id(
            customer_id,
            options=[
                selectinload(Customer.profile).selectinload(CustomerProfile.industry_type),
                selectinload(Customer.balance),
                selectinload(Customer.settlement_account),
            ],
        )

    async def search_customers_light(
        self, keyword: str, limit: int, scope_user_id: int | None = None
    ) -> List[Tuple[int, str, int]]:
        """全局搜索轻量查询：仅返回 (id, name, company_id)。

        与列表接口（get_all_customers）分离，避免为联想搜索触发健康度、
        套餐余额、近 30 天消耗等聚合查询。
        """
        escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        prefix_pattern = f"{escaped.lower()}%"

        stmt = (
            select(Customer.id, Customer.name, Customer.company_id)
            .where(
                Customer.deleted_at.is_(None),
                or_(
                    Customer.name.ilike(pattern, escape="\\"),
                    cast(Customer.company_id, String).ilike(pattern, escape="\\"),
                ),
            )
            .order_by(
                # 名称完全匹配 > 名称前缀匹配 > 其余（含公司 ID 命中）
                case(
                    (func.lower(Customer.name) == keyword.lower(), 0),
                    (func.lower(Customer.name).like(prefix_pattern, escape="\\"), 1),
                    else_=2,
                ),
                Customer.name.asc(),
                Customer.id.asc(),
            )
            .limit(limit)
        )

        # 服务端强制数据范围：无 customers:view_all 只允许本人负责的客户
        if scope_user_id is not None:
            stmt = stmt.where(
                or_(
                    Customer.manager_id == scope_user_id,
                    Customer.sales_manager_id == scope_user_id,
                )
            )

        if self._is_async:
            result = await self.db.execute(stmt)  # pyright: ignore[reportGeneralTypeIssues]
        else:
            result = self.db.execute(stmt)
        return [(row[0], row[1], row[2]) for row in result.all()]  # pyright: ignore[reportAttributeAccessIssue]

    async def get_all_customers(
        self,
        page: int = 1,
        page_size: int = 20,
        filters: Optional[dict] = None,
        sort_by: str = "id",
        sort_order: str = "asc",
    ) -> Tuple[List[Customer], int]:
        """
        获取客户列表（支持筛选和分页）

        Args:
            page: 页码
            page_size: 每页数量
            filters: 筛选条件字典
                - keyword: 公司名称/公司 ID 关键词
                - account_type: 账号类型
                - industry: 行业类型（筛选 customer_profiles.industry）
                - manager_id: 运营经理 ID
                - settlement_type: 结算方式
                - is_key_customer: 是否重点客户
                - require_reconciliation: 是否对账（NULL 视为否）
            sort_by: 排序字段，可选值：id, company_id, name, created_at, updated_at（默认 id）
            sort_order: 排序方向，asc 或 desc（默认 asc）

        Returns:
            (customers, total)
        """
        filters = filters or {}

        # 构建基础查询
        stmt = select(Customer).where(Customer.deleted_at.is_(None))

        # 跟踪是否已 JOIN CustomerProfile（避免重复 JOIN）
        joined_profile = False

        # 应用筛选条件
        conditions = []

        # 关键词筛选（公司名称或公司 ID）
        if keyword := filters.get("keyword"):
            conditions.append(
                or_(
                    Customer.name.ilike(f"%{keyword}%"),
                    cast(Customer.company_id, String).ilike(f"%{keyword}%"),
                )
            )

        # 账号类型筛选
        if account_type := filters.get("account_type"):
            conditions.append(Customer.account_type == account_type)

        # 行业筛选（使用 profile.industry_type_id，JOIN IndustryType 表匹配名称）
        if industry := filters.get("industry"):
            stmt = stmt.outerjoin(CustomerProfile, Customer.id == CustomerProfile.customer_id)
            stmt = stmt.outerjoin(IndustryType, CustomerProfile.industry_type_id == IndustryType.id)
            joined_profile = True
            industry_list = [i.strip() for i in industry.split(",") if i.strip()]
            if len(industry_list) == 1:
                conditions.append(IndustryType.name == industry_list[0])
            else:
                conditions.append(IndustryType.name.in_(industry_list))

        # 规模等级筛选
        if scale_level := filters.get("scale_level"):
            if not joined_profile:
                stmt = stmt.outerjoin(CustomerProfile, Customer.id == CustomerProfile.customer_id)
                joined_profile = True
            conditions.append(CustomerProfile.scale_level == scale_level)

        # 消费等级筛选
        if consume_level := filters.get("consume_level"):
            if not joined_profile:
                stmt = stmt.outerjoin(CustomerProfile, Customer.id == CustomerProfile.customer_id)
                joined_profile = True
            conditions.append(CustomerProfile.consume_level == consume_level)

        # 运营经理筛选
        if manager_id := filters.get("manager_id"):
            conditions.append(Customer.manager_id == manager_id)

        # 商务经理筛选
        if sales_manager_id := filters.get("sales_manager_id"):
            conditions.append(Customer.sales_manager_id == sales_manager_id)

        # 结算方式筛选
        if settlement_type := filters.get("settlement_type"):
            conditions.append(Customer.settlement_type == settlement_type)

        # ERP 系统筛选
        if erp_system := filters.get("erp_system"):
            conditions.append(Customer.erp_system == erp_system)

        # 合作状态筛选
        if cooperation_status := filters.get("cooperation_status"):
            conditions.append(Customer.cooperation_status == cooperation_status)

        # 重点客户筛选
        if (is_key_customer := filters.get("is_key_customer")) is not None:
            conditions.append(Customer.is_key_customer == is_key_customer)

        # 房产客户筛选
        if (is_real_estate := filters.get("is_real_estate")) is not None:
            conditions.append(Customer.is_real_estate == is_real_estate)

        # 是否结算筛选：is_settlement_enabled 存在历史 NULL，NULL 视为结算中，筛选"是"需兼容 NULL
        if (is_settlement_enabled := filters.get("is_settlement_enabled")) is not None:
            if is_settlement_enabled:
                conditions.append(
                    or_(
                        Customer.is_settlement_enabled.is_(True),
                        Customer.is_settlement_enabled.is_(None),
                    )
                )
            else:
                conditions.append(Customer.is_settlement_enabled.is_(False))

        # 是否停用筛选：is_disabled 字段存在历史 NULL 值，False 需兼容 NULL（视为未停用）
        if (is_disabled := filters.get("is_disabled")) is not None:
            if is_disabled:
                conditions.append(Customer.is_disabled.is_(True))
            else:
                conditions.append(
                    or_(
                        Customer.is_disabled.is_(False),
                        Customer.is_disabled.is_(None),
                    )
                )

        # 是否对账筛选：require_reconciliation 存在历史 NULL 值，NULL 视为「否」
        # （与 billing.submit 分流口径一致），故筛选「否」必须兼容 NULL
        if (require_reconciliation := filters.get("require_reconciliation")) is not None:
            if require_reconciliation:
                conditions.append(Customer.require_reconciliation.is_(True))
            else:
                conditions.append(
                    or_(
                        Customer.require_reconciliation.is_(False),
                        Customer.require_reconciliation.is_(None),
                    )
                )

        # 待完善画像：缺少规模等级或消费等级的客户
        if filters.get("incomplete_profile"):
            if not joined_profile:
                stmt = stmt.outerjoin(CustomerProfile, Customer.id == CustomerProfile.customer_id)
                joined_profile = True
            conditions.append(
                or_(
                    CustomerProfile.scale_level.is_(None),
                    CustomerProfile.scale_level == "",
                    CustomerProfile.consume_level.is_(None),
                    CustomerProfile.consume_level == "",
                )
            )

        # 我的客户：运营经理或销售经理为当前用户
        if mine_user_id := filters.get("mine_user_id"):
            conditions.append(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )

        if conditions:
            stmt = stmt.where(and_(*conditions))

        # 获取总数
        count_stmt = select(func.count()).select_from(stmt.subquery())
        if self._is_async:
            total = (await self.db.execute(count_stmt)).scalar()  # pyright: ignore[reportGeneralTypeIssues]
        else:
            total = self.db.execute(count_stmt).scalar()  # pyright: ignore[reportAttributeAccessIssue]

        # 验证排序参数
        if sort_by not in ALLOWED_SORT_FIELDS:
            raise ValueError(f"Invalid sort field: {sort_by}")
        if sort_order not in VALID_SORT_ORDERS:
            raise ValueError(f"Invalid sort order: {sort_order}")

        # 动态排序：根据字段名决定 JOIN 和排序列

        if sort_by in ("industry_type_id", "industry"):
            if not joined_profile:
                stmt = stmt.outerjoin(CustomerProfile, Customer.id == CustomerProfile.customer_id)
                joined_profile = True
            sort_column = CustomerProfile.industry_type_id
        elif sort_by == "scale_level":
            if not joined_profile:
                stmt = stmt.outerjoin(CustomerProfile, Customer.id == CustomerProfile.customer_id)
                joined_profile = True
            sort_column = CustomerProfile.scale_level
        elif sort_by == "consume_level":
            if not joined_profile:
                stmt = stmt.outerjoin(CustomerProfile, Customer.id == CustomerProfile.customer_id)
                joined_profile = True
            sort_column = CustomerProfile.consume_level
        elif sort_by == "balance":
            from ..models.billing import CustomerBalance
            from .package_balance import build_package_remaining_cte

            # 包年客户余额以「套餐剩余额度」为准，非包年退化为 CustomerBalance 原值。
            # 与余额管理页 / 客户列表展示口径保持一致（COALESCE 保证 NULL/无余额行客户不丢）。
            package_cte = build_package_remaining_cte()
            stmt = stmt.outerjoin(CustomerBalance, Customer.id == CustomerBalance.customer_id)
            stmt = stmt.outerjoin(package_cte, Customer.id == package_cte.c.cid)
            sort_column = func.coalesce(package_cte.c.remaining, CustomerBalance.total_amount, 0)
        elif sort_by == "usage_30d":
            # 按近30天订单数排序：JOIN DailyConsumption 聚合子查询
            from datetime import timedelta

            from ..models.daily_consumption import DailyConsumption
            from ..utils.timezone import local_today_utc_start

            thirty_days_ago = local_today_utc_start() - timedelta(days=30)
            usage_subquery = (
                select(
                    DailyConsumption.customer_id,
                    func.coalesce(func.sum(DailyConsumption.order_count), 0).label("usage_30d_sum"),
                )
                .where(DailyConsumption.consumption_date >= thirty_days_ago)
                .group_by(DailyConsumption.customer_id)
                .subquery()
            )
            stmt = stmt.outerjoin(usage_subquery, Customer.id == usage_subquery.c.customer_id)
            sort_column = func.coalesce(usage_subquery.c.usage_30d_sum, 0)
        elif sort_by == "health":
            # 占位字段：无实际 DB 列，退化为按 id 排序
            sort_column = Customer.id
        else:
            sort_column = getattr(Customer, sort_by)

        if sort_order == "desc":
            stmt = stmt.order_by(sort_column.desc())
        else:
            stmt = stmt.order_by(sort_column.asc())
        stmt = stmt.offset((page - 1) * page_size).limit(page_size)

        # 加载关联数据
        stmt = stmt.options(
            selectinload(Customer.profile).selectinload(CustomerProfile.industry_type),
            selectinload(Customer.balance),
        )

        if self._is_async:
            result = await self.db.execute(stmt)  # pyright: ignore[reportGeneralTypeIssues]
        else:
            result = self.db.execute(stmt)
        customers = result.scalars().all()  # pyright: ignore[reportAttributeAccessIssue]

        return list(customers), total  # pyright: ignore[reportReturnType]

    async def get_kpi_stats(
        self,
        filters: Optional[dict] = None,
        mine_user_id: Optional[int] = None,
        visibility_user_id: Optional[int] = None,
    ) -> dict:
        """
        聚合统计 KPI 数据（单次查询返回全部计数）

        Args:
            filters: 基础筛选条件（与 get_all_customers 相同的 filters 字典）
            mine_user_id: 当前用户 ID（「我的客户」卡片计数；由前端 mine=true
                显式请求，或受限用户被 route 强制传入）
            visibility_user_id: 服务端强制可见性 user_id（无 customers:view_all
                时为当前用户 ID，否则为 None）。**只约束 total/key_customers/
                incomplete_profile 三个全量卡片**——即使前端对 admin 传了
                mine=true，三个卡片也必须显示全量，与列表可见范围一致。

        Returns:
            dict: { total, key_customers, incomplete_profile, my_customers }
        """
        filters = filters or {}

        # 构建基础条件（复用 get_all_customers 的筛选逻辑）
        base_conditions: list = []

        # 账号类型
        if account_type := filters.get("account_type"):
            base_conditions.append(Customer.account_type == account_type)

        # 行业筛选
        industry_join_needed = False
        if industry := filters.get("industry"):
            industry_list = [i.strip() for i in industry.split(",") if i.strip()]
            industry_join_needed = True
            if len(industry_list) == 1:
                base_conditions.append(IndustryType.name == industry_list[0])
            else:
                base_conditions.append(IndustryType.name.in_(industry_list))

        if base_conditions:
            base_where = and_(*base_conditions)
        else:
            base_where = None  # type: ignore[assignment]

        # 构建各类 KPI 的条件
        # 1. 总客户数
        total_stmt = select(func.count(Customer.id)).where(
            Customer.deleted_at.is_(None),
        )
        if industry_join_needed:
            total_stmt = total_stmt.outerjoin(
                CustomerProfile, Customer.id == CustomerProfile.customer_id
            ).outerjoin(IndustryType, CustomerProfile.industry_type_id == IndustryType.id)
        if base_where is not None:
            total_stmt = total_stmt.where(base_where)
        # 数据可见性（服务端强制）：无 customers:view_all 时三个全量卡片仅统计
        # 当前用户负责的客户（visibility_user_id 由 route 传入 scope_user_id；
        # 有 view_all 时为 None → 统计全量，不受前端 mine=true 影响）
        if visibility_user_id:
            total_stmt = total_stmt.where(
                or_(
                    Customer.manager_id == visibility_user_id,
                    Customer.sales_manager_id == visibility_user_id,
                )
            )

        # 2. 重点客户数
        key_stmt = select(func.count(Customer.id)).where(
            Customer.deleted_at.is_(None),
            Customer.is_key_customer.is_(True),
        )
        if industry_join_needed:
            key_stmt = key_stmt.outerjoin(
                CustomerProfile, Customer.id == CustomerProfile.customer_id
            ).outerjoin(IndustryType, CustomerProfile.industry_type_id == IndustryType.id)
        if base_where is not None:
            key_stmt = key_stmt.where(base_where)
        # 数据可见性（服务端强制）：无 customers:view_all 时仅统计当前用户负责的客户
        if visibility_user_id:
            key_stmt = key_stmt.where(
                or_(
                    Customer.manager_id == visibility_user_id,
                    Customer.sales_manager_id == visibility_user_id,
                )
            )

        # 3. 待完善画像数
        incomplete_stmt = select(func.count(Customer.id)).where(
            Customer.deleted_at.is_(None),
        )
        if not industry_join_needed:
            incomplete_stmt = incomplete_stmt.outerjoin(
                CustomerProfile, Customer.id == CustomerProfile.customer_id
            )
        if industry_join_needed:
            incomplete_stmt = incomplete_stmt.outerjoin(
                CustomerProfile, Customer.id == CustomerProfile.customer_id
            ).outerjoin(IndustryType, CustomerProfile.industry_type_id == IndustryType.id)
        incomplete_where = or_(
            CustomerProfile.scale_level.is_(None),
            CustomerProfile.scale_level == "",
            CustomerProfile.consume_level.is_(None),
            CustomerProfile.consume_level == "",
        )
        if base_where is not None:
            incomplete_stmt = incomplete_stmt.where(and_(base_where, incomplete_where))
        else:
            incomplete_stmt = incomplete_stmt.where(incomplete_where)
        # 数据可见性（服务端强制）：无 customers:view_all 时仅统计当前用户负责的客户
        if visibility_user_id:
            incomplete_stmt = incomplete_stmt.where(
                or_(
                    Customer.manager_id == visibility_user_id,
                    Customer.sales_manager_id == visibility_user_id,
                )
            )

        # 4. 我的客户数
        mine_stmt = select(func.count(Customer.id)).where(
            Customer.deleted_at.is_(None),
        )
        if industry_join_needed:
            mine_stmt = mine_stmt.outerjoin(
                CustomerProfile, Customer.id == CustomerProfile.customer_id
            ).outerjoin(IndustryType, CustomerProfile.industry_type_id == IndustryType.id)
        if base_where is not None:
            mine_stmt = mine_stmt.where(base_where)
        if mine_user_id:
            mine_stmt = mine_stmt.where(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )
        else:
            # mine_user_id 为空时返回 0 条（使用不可能为真的条件）
            mine_stmt = mine_stmt.where(Customer.id < 0)

        # 顺序执行所有计数查询（AsyncSession 不支持并发 execute）
        # 注：self.db 可为 AsyncSession 或 Session（同步/异步双栈），须按分支 cast，
        # 类型检查才能正确区分 await 与否。
        if self._is_async:
            assert isinstance(self.db, AsyncSession)  # 异步模式下由调用方注入 AsyncSession
            total = (await self.db.execute(total_stmt)).scalar()
            key_customers = (await self.db.execute(key_stmt)).scalar()
            incomplete_profile = (await self.db.execute(incomplete_stmt)).scalar()
            my_customers = (await self.db.execute(mine_stmt)).scalar()
        else:
            assert isinstance(self.db, Session)  # 同步模式下由调用方注入 Session
            total = self.db.execute(total_stmt).scalar()
            key_customers = self.db.execute(key_stmt).scalar()
            incomplete_profile = self.db.execute(incomplete_stmt).scalar()
            my_customers = self.db.execute(mine_stmt).scalar()

        return {
            "total": total or 0,
            "key_customers": key_customers or 0,
            "incomplete_profile": incomplete_profile or 0,
            "my_customers": my_customers or 0,
        }

    async def create_customer(self, data: dict) -> Customer:
        """创建客户"""
        validate_customer_name(data.get("name"))

        # company_id 唯一性校验（与 update_customer 保持一致）
        company_id = data["company_id"]
        existing = await self.db.execute(  # pyright: ignore[reportGeneralTypeIssues]
            select(Customer.id).where(
                Customer.company_id == company_id,
                Customer.deleted_at.is_(None),
            )
        )
        if existing.scalar_one_or_none() is not None:
            raise ValueError(f"公司 ID '{company_id}' 已存在")

        if data.get("require_reconciliation") is True:
            if not data.get("manager_id"):
                raise ValueError("开启对账后必须指定运营经理")
            if not data.get("sales_manager_id"):
                raise ValueError("开启对账后必须指定商务经理")

        customer = Customer(
            company_id=company_id,
            name=data["name"],
            account_type=data.get("account_type"),
            price_policy=data.get("price_policy"),
            manager_id=data.get("manager_id"),
            sales_manager_id=data.get("sales_manager_id"),
            settlement_cycle=data.get("settlement_cycle"),
            settlement_type=data.get("settlement_type"),
            is_key_customer=data.get("is_key_customer", False),
            is_real_estate=data.get("is_real_estate"),
            email=data.get("email"),
            # 扩展字段（与 update_customer 的 updatable_fields 保持一致）
            erp_system=data.get("erp_system"),
            first_payment_date=data.get("first_payment_date"),
            onboarding_date=data.get("onboarding_date"),
            cooperation_status=data.get("cooperation_status", "active"),
            is_settlement_enabled=data.get("is_settlement_enabled", True),
            require_reconciliation=data.get("require_reconciliation", False),
            is_disabled=data.get("is_disabled", False),
            notes=data.get("notes"),
            settlement_account_id=data.get("settlement_account_id"),
        )

        self.db.add(customer)
        await self.db.flush()  # pyright: ignore[reportGeneralTypeIssues]

        # 按需创建余额记录（防御性：若客户已有余额记录则不覆盖，避免历史数据丢失）
        existing_balance = await self.db.execute(  # pyright: ignore[reportGeneralTypeIssues]
            select(CustomerBalance.id).where(
                CustomerBalance.customer_id == customer.id,
                CustomerBalance.deleted_at.is_(None),
            )
        )
        if existing_balance.scalar_one_or_none() is None:
            balance = CustomerBalance(customer_id=customer.id)
            self.db.add(balance)

        # 如果提供了 industry_type_id，创建 profile 记录
        if data.get("industry_type_id"):
            profile = CustomerProfile(
                customer_id=customer.id,
                industry_type_id=data["industry_type_id"],
            )
            self.db.add(profile)

        await self.db.commit()  # pyright: ignore[reportGeneralTypeIssues]
        await self.db.refresh(customer)  # pyright: ignore[reportGeneralTypeIssues]

        # 方案 2: 数据变更时主动清除画像分析缓存
        await clear_analytics_cache()

        return customer

    async def update_customer(self, customer_id: int, data: dict) -> Optional[Customer]:
        """更新客户信息"""
        customer = await self.get_customer_by_id(customer_id)
        if not customer:
            return None

        # 名称长度前置校验：避免超长值在 commit 时触发 DB DataError（原始 SQL 错误透传）
        if "name" in data:
            validate_customer_name(data["name"])

        # company_id 唯一性校验（如果修改了 company_id）
        new_company_id = data.get("company_id")
        if new_company_id and new_company_id != customer.company_id:
            existing = await self.db.execute(  # pyright: ignore[reportGeneralTypeIssues]
                select(Customer.id).where(
                    Customer.company_id == new_company_id,
                    Customer.deleted_at.is_(None),
                )
            )
            if existing.scalar_one_or_none() is not None:
                raise ValueError(f"公司 ID '{new_company_id}' 已被其他客户使用")

        # 可更新字段
        updatable_fields = [
            "company_id",
            "name",
            "account_type",
            "price_policy",
            "manager_id",
            "settlement_cycle",
            "settlement_type",
            "is_key_customer",
            "is_real_estate",
            "email",
            # 新增字段
            "erp_system",
            "first_payment_date",
            "onboarding_date",
            "sales_manager_id",
            "cooperation_status",
            "is_settlement_enabled",
            "require_reconciliation",
            "is_disabled",
            "notes",
            "settlement_account_id",
        ]

        # 结算账户校验：禁止自引用；非空时目标客户必须存在且未删除
        # 兼容 Arco allow-clear emit 的空字符串 "" / 其他 falsy → 归一为 None（用自身余额）
        if "settlement_account_id" in data:
            account_id = data.get("settlement_account_id")
            if not isinstance(account_id, int) or account_id <= 0:
                account_id = None
                data["settlement_account_id"] = None
            if account_id is not None:
                if account_id == customer_id:
                    raise ValueError("结算账户不能为客户自身")
                exists = await self.db.execute(  # pyright: ignore[reportGeneralTypeIssues]
                    select(Customer.id).where(
                        Customer.id == account_id,
                        Customer.deleted_at.is_(None),
                    )
                )
                if exists.scalar_one_or_none() is None:
                    raise ValueError("结算账户客户不存在")

        # 日期字段转换：前端传 YYYY-MM-DD 字符串，需转换为 date 对象
        date_fields = ["first_payment_date", "onboarding_date"]
        for field in date_fields:
            if field in data and data[field]:
                data[field] = parse_date_to_object(data[field])

        # 经理外键字段归一化：Arco a-select allow-clear 实测 emit 空字符串 ""，
        # 前端虽已用 || null 归一，但后端须对任意客户端（批量/导入/直调）兜底——
        # 把非正整数（"" / None / 0 / 字符串）统一为 None，否则 setattr(int 列, "")→ 500。
        # settlement_account_id / industry_type_id 各有专属校验块，单独处理。
        for field in ("manager_id", "sales_manager_id"):
            if field in data:
                v = data[field]
                data[field] = v if (isinstance(v, int) and v > 0) else None
        # 开启对账后强制运营/商务经理非空（综合本次传入值与客户现有值判断；
        # manager_id/sales_manager_id 显式传 None 清空同样视为未指定）。
        # 必须先于字段赋值：赋值后抛错会使脏对象留在 session 中，被后续请求 flush 落库。
        final_recon = (
            data["require_reconciliation"]
            if "require_reconciliation" in data
            else customer.require_reconciliation
        )
        if final_recon is True:
            final_manager = data["manager_id"] if "manager_id" in data else customer.manager_id
            final_sales = (
                data["sales_manager_id"]
                if "sales_manager_id" in data
                else customer.sales_manager_id
            )
            if not final_manager:
                raise ValueError("开启对账后必须指定运营经理")
            if not final_sales:
                raise ValueError("开启对账后必须指定商务经理")

        for field in updatable_fields:
            if field in data:
                setattr(customer, field, data[field])

        # 如果提供了 profile 字段（scale_level, consume_level），一并更新
        profile_fields = ["scale_level", "consume_level"]
        if any(f in data for f in profile_fields):
            profile = await self.get_customer_profile(customer.id)  # pyright: ignore[reportArgumentType]
            if profile:
                for f in profile_fields:
                    if f in data:
                        setattr(profile, f, data[f])
            else:
                profile = CustomerProfile(
                    customer_id=customer.id,
                    **{f: data[f] for f in profile_fields if f in data},
                )
                self.db.add(profile)

        # 如果提供了 industry_type_id，更新 profile
        if "industry_type_id" in data:
            profile = await self.get_customer_profile(customer.id)  # pyright: ignore[reportArgumentType]
            if profile:
                profile.industry_type_id = data["industry_type_id"]
            else:
                profile = CustomerProfile(
                    customer_id=customer.id, industry_type_id=data["industry_type_id"]
                )
                self.db.add(profile)

        await self.db.commit()  # pyright: ignore[reportGeneralTypeIssues]
        await self.db.refresh(customer)  # pyright: ignore[reportGeneralTypeIssues]

        # 方案 2: 数据变更时主动清除画像分析缓存
        await clear_analytics_cache()

        return customer

    async def batch_update_customers(
        self, customer_ids: list[int], fields: dict, current_user: dict
    ) -> dict:
        """批量更新客户信息

        Args:
            customer_ids: 客户 ID 列表
            fields: 字段更新数据（键为字段名，值为新值）
            current_user: 当前用户信息（含 user_id）

        Returns:
            批量更新结果字典
        """
        # 参数校验
        if not customer_ids:
            raise ValueError("customer_ids 不能为空")
        if not fields:
            raise ValueError("fields 不能为空")

        # 可更新字段白名单
        updatable_fields = {
            "company_id",
            "name",
            "account_type",
            "price_policy",
            "manager_id",
            "settlement_cycle",
            "settlement_type",
            "is_key_customer",
            "is_real_estate",
            "email",
            "erp_system",
            "first_payment_date",
            "onboarding_date",
            "sales_manager_id",
            "cooperation_status",
            "is_settlement_enabled",
            "require_reconciliation",
            "is_disabled",
            "notes",
            "industry_type_id",
            "scale_level",
            "consume_level",
        }

        # 校验字段白名单
        invalid_fields = [f for f in fields if f not in updatable_fields]
        if invalid_fields:
            raise ValueError(f"包含不在白名单内的字段: {', '.join(invalid_fields)}")

        # 名称长度：fields 对整批客户生效，超长直接拒绝整批（与批量创建的行级报错区分）
        if "name" in fields:
            validate_customer_name(fields["name"])

        # 上限校验
        if len(customer_ids) > 100:
            raise ValueError("批量更新上限为 100 个客户")

        success_list: list[int] = []
        failed_list: list[dict[str, Any]] = []

        for cid in customer_ids:
            try:
                customer = await self.get_customer_by_id(cid)
                if not customer:
                    failed_list.append({"customer_id": cid, "reason": "客户不存在"})
                    continue

                # email 格式校验
                if "email" in fields and fields["email"]:
                    if not re.match(
                        r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$",
                        str(fields["email"]),
                    ):
                        failed_list.append({"customer_id": cid, "reason": "邮箱格式错误"})
                        continue

                # industry_type_id 存在性校验
                if "industry_type_id" in fields and fields["industry_type_id"] is not None:
                    ind_result = await self.db.execute(  # pyright: ignore[reportGeneralTypeIssues]
                        select(IndustryType).where(IndustryType.id == fields["industry_type_id"])
                    )
                    if not ind_result.scalar_one_or_none():
                        failed_list.append({"customer_id": cid, "reason": "行业类型不存在"})
                        continue

                # company_id 唯一性校验
                new_company_id = fields.get("company_id")
                if new_company_id and new_company_id != customer.company_id:
                    existing = await self.db.execute(  # pyright: ignore[reportGeneralTypeIssues]
                        select(Customer.id).where(
                            Customer.company_id == new_company_id,
                            Customer.deleted_at.is_(None),
                        )
                    )
                    if existing.scalar_one_or_none() is not None:
                        failed_list.append(
                            {"customer_id": cid, "reason": "公司 ID 已被其他客户使用"}
                        )
                        continue

                # 日期字段转换
                date_fields = {"first_payment_date", "onboarding_date"}
                fields_to_apply = fields.copy()
                for field in date_fields:
                    if field in fields_to_apply and fields_to_apply[field] is not None:
                        fields_to_apply[field] = parse_date_to_object(fields_to_apply[field])

                # 整数外键归一化（同 update_customer）：非正整数 → None，防 setattr(int 列, "")→ 500
                for fk in ("manager_id", "sales_manager_id", "settlement_account_id"):
                    if fk in fields_to_apply:
                        fv = fields_to_apply[fk]
                        fields_to_apply[fk] = fv if (isinstance(fv, int) and fv > 0) else None

                # 执行更新
                for field, value in fields_to_apply.items():
                    if field not in ("industry_type_id", "scale_level", "consume_level"):
                        setattr(customer, field, value)

                # Profile 更新
                profile_fields = {"industry_type_id", "scale_level", "consume_level"}
                if any(f in fields_to_apply for f in profile_fields):
                    profile = await self.get_customer_profile(customer.id)  # pyright: ignore[reportArgumentType]
                    if profile:
                        for pf in profile_fields:
                            if pf in fields_to_apply:
                                setattr(profile, pf, fields_to_apply[pf])
                    else:
                        profile_data: dict[str, Any] = {}
                        for pf in profile_fields:
                            if pf in fields_to_apply:
                                profile_data[pf] = fields_to_apply[pf]
                        profile_data["customer_id"] = customer.id
                        profile = CustomerProfile(**profile_data)
                        self.db.add(profile)

                await self.db.commit()  # pyright: ignore[reportGeneralTypeIssues]
                await self.db.refresh(customer)  # pyright: ignore[reportGeneralTypeIssues]
                success_list.append(cid)

            except Exception as e:  # pragma: no cover
                failed_list.append({"customer_id": cid, "reason": str(e)})

        # 审计日志
        if success_list or failed_list:
            summary = build_batch_audit_summary(
                operation="batch_update",
                total_count=len(customer_ids),
                success_count=len(success_list),
                failed_count=len(failed_list),
                details=failed_list[:10],
            )
            await create_audit_entry(
                db_session=self.db,  # pyright: ignore[reportArgumentType]
                user_id=current_user.get("user_id"),
                action="batch_update",
                module="customers",
                record_id=None,
                record_type="customer",
                changes={"fields": fields},
                operation_type="batch",
                extra_metadata=summary,
                auto_commit=False,
            )

        # 清理客户列表缓存
        await cache_service.invalidate_customer_cache(None)

        return {
            "total": len(customer_ids),
            "success_count": len(success_list),
            "failed_count": len(failed_list),
            "failed_list": failed_list,
        }

    async def delete_customer(self, customer_id: int) -> bool:
        """删除客户（软删除），同时级联软删除关联数据"""
        customer = await self.get_customer_by_id(customer_id)
        if not customer:
            return False

        from sqlalchemy import update as sa_update

        from ..models.balance_whitelist import BalanceWhitelist
        from ..models.billing import CustomerBalance, Invoice
        from ..models.daily_consumption import DailyConsumption
        from ..models.daily_order import DailyOrder
        from ..models.tags import CustomerTag, ProfileTag

        customer.deleted_at = func.now()  # pyright: ignore[reportAttributeAccessIssue]

        # 级联软删除余额记录
        await self.db.execute(  # pyright: ignore[reportGeneralTypeIssues]
            sa_update(CustomerBalance)
            .where(
                CustomerBalance.customer_id == customer_id,
                CustomerBalance.deleted_at.is_(None),
            )
            .values(deleted_at=func.now())
        )

        # 级联软删除画像记录
        await self.db.execute(  # pyright: ignore[reportGeneralTypeIssues]
            sa_update(CustomerProfile)
            .where(
                CustomerProfile.customer_id == customer_id,
                CustomerProfile.deleted_at.is_(None),
            )
            .values(deleted_at=func.now())
        )

        # 级联软删除结算单
        await self.db.execute(  # pyright: ignore[reportGeneralTypeIssues]
            sa_update(Invoice)
            .where(
                Invoice.customer_id == customer_id,
                Invoice.deleted_at.is_(None),
            )
            .values(deleted_at=func.now())
        )

        # 级联软删除日消耗记录
        await self.db.execute(  # pyright: ignore[reportGeneralTypeIssues]
            sa_update(DailyConsumption)
            .where(DailyConsumption.customer_id == customer_id)
            .values(deleted_at=func.now())
        )

        # 级联软删除余额白名单记录
        await self.db.execute(  # pyright: ignore[reportGeneralTypeIssues]
            sa_update(BalanceWhitelist)
            .where(
                BalanceWhitelist.customer_id == customer_id,
                BalanceWhitelist.deleted_at.is_(None),
            )
            .values(deleted_at=func.now())
        )

        # 级联软删除每日订单原始数据
        await self.db.execute(  # pyright: ignore[reportGeneralTypeIssues]
            sa_update(DailyOrder)
            .where(
                DailyOrder.customer_id == customer_id,
                DailyOrder.deleted_at.is_(None),
            )
            .values(deleted_at=func.now())
        )

        # 级联软删除客户标签关联
        await self.db.execute(  # pyright: ignore[reportGeneralTypeIssues]
            sa_update(CustomerTag)
            .where(
                CustomerTag.customer_id == customer_id,
                CustomerTag.deleted_at.is_(None),
            )
            .values(deleted_at=func.now())
        )

        # 级联软删除画像标签关联（经 profile_id，画像软删后标签关联一并隐藏）
        profile = customer.profile
        if profile is not None:
            await self.db.execute(  # pyright: ignore[reportGeneralTypeIssues]
                sa_update(ProfileTag)
                .where(
                    ProfileTag.profile_id == profile.id,
                    ProfileTag.deleted_at.is_(None),
                )
                .values(deleted_at=func.now())
            )

        await self.db.commit()  # pyright: ignore[reportGeneralTypeIssues]

        return True

    async def get_customer_profile(self, customer_id: int) -> Optional[CustomerProfile]:
        """获取客户画像"""
        result = await self.db.execute(  # pyright: ignore[reportGeneralTypeIssues]
            select(CustomerProfile).where(
                CustomerProfile.customer_id == customer_id,
                CustomerProfile.deleted_at.is_(None),
            )
        )
        return result.scalar_one_or_none()

    async def create_or_update_profile(self, customer_id: int, data: dict) -> CustomerProfile:
        """创建或更新客户画像"""
        profile = await self.get_customer_profile(customer_id)

        # 处理 industry 字段：将行业类型名称转换为 industry_type_id
        industry_name = data.get("industry")
        industry_type = None
        if industry_name is not None:
            result = await self.db.execute(  # pyright: ignore[reportGeneralTypeIssues]
                select(IndustryType).where(IndustryType.name == industry_name)
            )
            industry_type = result.scalar_one_or_none()
            if industry_type:
                # 设置 industry_type_id
                data["industry_type_id"] = industry_type.id
                # 设置 industry_type 关联，避免懒加载问题
                if profile:
                    profile.industry_type = industry_type
                else:
                    # 如果 profile 不存在，创建新画像时设置 industry_type 关联
                    pass
            # 如果行业类型不存在，不设置 industry_type_id（保持为 None）

        if profile:
            # 更新现有画像
            updatable_fields = [
                "scale_level",
                "consume_level",
                "industry_type_id",
                "description",
                # 新增字段
                "monthly_avg_shots",
                "monthly_avg_shots_estimated",
                "estimated_annual_spend",
                "actual_annual_spend_2025",
            ]
            for field in updatable_fields:
                if field in data:
                    setattr(profile, field, data[field])
        else:
            # 创建新画像
            profile = CustomerProfile(
                customer_id=customer_id,
                scale_level=data.get("scale_level"),
                consume_level=data.get("consume_level"),
                industry_type_id=data.get("industry_type_id"),
                description=data.get("description"),
                monthly_avg_shots=data.get("monthly_avg_shots"),
                monthly_avg_shots_estimated=data.get("monthly_avg_shots_estimated"),
                estimated_annual_spend=data.get("estimated_annual_spend"),
                actual_annual_spend_2025=data.get("actual_annual_spend_2025"),
            )
            # 如果有 industry_type，设置关联（避免懒加载问题）
            if industry_name is not None and industry_type:
                profile.industry_type = industry_type
            self.db.add(profile)
        await self.db.commit()  # pyright: ignore[reportGeneralTypeIssues]
        await self.db.refresh(profile, ["industry_type"])  # pyright: ignore[reportGeneralTypeIssues]

        return profile

    async def batch_create_customers(
        self,
        customers_data: list[dict],
        dry_run: bool = False,
    ) -> tuple[int, list[str]]:
        """
        批量创建客户（优化版：批量检查重复，减少 N+1 查询）

        Args:
            customers_data: 客户数据列表
            dry_run: True 时仅执行完整行级校验（含行业/枚举/经理姓名映射等），
                不落库、不写审计；success_count 表示「通过校验、将入库的行数」。

        Returns:
            (success_count, errors)
        """
        # 批量获取已存在的 company_id，避免 N+1 查询
        existing_stmt = select(Customer.company_id)
        existing_result = await self.db.execute(existing_stmt)  # pyright: ignore[reportGeneralTypeIssues]
        existing_company_ids = {row[0] for row in existing_result.all()}

        # 合作状态字典实时取自 cooperation_statuses 表（过滤软删，与「合作状态」
        # 管理页面同源）：预检查/入库校验与页面新增/编辑的枚举保持一致，
        # 避免硬编码枚举与页面新增值脱节（如页面新增 bding/拓展中后导入仍报无效）。
        from ..models.cooperation_status import CooperationStatus

        status_result = await self.db.execute(  # pyright: ignore[reportGeneralTypeIssues]
            select(CooperationStatus).where(CooperationStatus.deleted_at.is_(None))
        )
        _cooperation_statuses = status_result.scalars().all()
        valid_status_values = {cs.value for cs in _cooperation_statuses}
        status_name_to_value = {cs.name: cs.value for cs in _cooperation_statuses}
        status_allowed_hint = ", ".join(f"{cs.value}/{cs.name}" for cs in _cooperation_statuses)

        pending_profiles: list[dict] = []
        # 结算账户引用同批次客户的行：路由层已保留 company_id 语义并打标记，
        # flush 后按 company_id → customer.id 映射回填（见下方解析块）
        pending_settlement: list[tuple[Customer, int]] = []
        new_customers: list[Customer] = []
        success_count = 0
        errors = []

        for i, data in enumerate(customers_data):
            # 行号优先取路由写入的 Excel 行号（_row_num），
            # 直接调用（测试/其它路径）未携带时退化为列表序号 + 1。
            row_num = data.get("_row_num", i + 1)
            try:
                company_id = data.get("company_id")
                name = data.get("name")

                # Convert NaN to None (pandas uses NaN for missing values)
                if isinstance(company_id, float) and math.isnan(company_id):
                    company_id = None
                if isinstance(name, float) and math.isnan(name):
                    name = None

                # Convert NaN to None for all optional fields
                optional_fields = [
                    "account_type",
                    "industry_type_id",
                    "price_policy",
                    "settlement_cycle",
                    "settlement_type",
                    "email",
                    "erp_system",
                    "is_real_estate",
                    "notes",
                    # 结算账户（路由已把 company_id 解析为 customer.id）
                    "settlement_account_id",
                    # 新增字段
                    "cooperation_status",
                    "is_settlement_enabled",
                    "require_reconciliation",
                    "is_disabled",
                    "first_payment_date",
                    "onboarding_date",
                    "scale_level",
                    "consume_level",
                    "monthly_avg_shots",
                    "monthly_avg_shots_estimated",
                    "estimated_annual_spend",
                    "actual_annual_spend_2025",
                    # 经理映射（路由已完成中文姓名 → user_id；这里统一 NaN/#N/A 清洗）
                    "manager_id",
                    "sales_manager_id",
                ]
                for field in optional_fields:
                    val = data.get(field)
                    if isinstance(val, float) and math.isnan(val):
                        data[field] = None
                    # 额外清洗 #N/A 和 #VALUE! 字符串
                    if isinstance(val, str) and val.strip() in ("#N/A", "#VALUE!"):
                        data[field] = None

                # consume_level: 0 不是有效值，转为 None
                if data.get("consume_level") in (0, "0"):
                    data["consume_level"] = None

                # Convert string company_id to int if needed (for import compatibility)
                if isinstance(company_id, str):
                    try:
                        company_id = int(company_id)
                    except (ValueError, TypeError):
                        errors.append(f"行{row_num}: company_id '{company_id}' 不是有效的整数")
                        continue

                if not company_id:
                    errors.append(f"行{row_num}: 缺少 company_id")
                    continue

                if not name:
                    errors.append(f"行{row_num}: 缺少 name")
                    continue

                # 名称长度：与 customers.name 列定长一致，避免 DB DataError 落到整批
                if isinstance(name, str) and len(name) > CUSTOMER_NAME_MAX_LENGTH:
                    errors.append(
                        f"行{row_num}: 客户名称不能超过 {CUSTOMER_NAME_MAX_LENGTH} 个字符"
                    )
                    continue

                email = data.get("email")
                if email and not re.match(
                    r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$", str(email)
                ):
                    errors.append(f"行{row_num}: 邮箱格式错误")
                    continue

                price_policy = data.get("price_policy")
                if isinstance(price_policy, str):
                    price_policy = price_policy.strip() or None
                if price_policy:
                    # 转换为存储值（中文→英文）
                    storage_value = convert_price_policy_to_storage(price_policy)
                    if storage_value is None:
                        errors.append(
                            f"行{row_num}: 无效的计费模式: {price_policy} (可选值：定价/阶梯/包年)"
                        )
                        continue
                else:
                    storage_value = None

                # 转换账号类型
                account_type = data.get("account_type")
                data["account_type"] = convert_account_type(account_type)

                # 转换布尔字段
                data["is_settlement_enabled"] = convert_bool_field(
                    data.get("is_settlement_enabled")
                )
                data["is_disabled"] = convert_bool_field(data.get("is_disabled"))
                data["is_real_estate"] = convert_bool_field(data.get("is_real_estate"))

                # 转换 cooperation_status：实时与 cooperation_statuses 表对齐
                # （value 直接匹配；name 中文映射），不再硬编码枚举值
                cooperation_status = data.get("cooperation_status")
                if cooperation_status:
                    if cooperation_status not in valid_status_values:
                        # 尝试中文名称映射（如 合作中 → active）
                        mapped = status_name_to_value.get(cooperation_status)
                        if mapped is None:
                            errors.append(
                                f"行{row_num}: 无效的合作状态: {cooperation_status} "
                                f"(可选值：{status_allowed_hint})"
                            )
                            continue
                        data["cooperation_status"] = mapped

                # 转换日期字段（DATE 列需要 date 对象，字符串会在 flush 时报错）
                data["first_payment_date"] = parse_date_to_object(data.get("first_payment_date"))
                data["onboarding_date"] = parse_date_to_object(data.get("onboarding_date"))

                # 转换结算周期：中文→英文；未知值报行级错误（禁止静默透传脏值落库）
                settlement_cycle = data.get("settlement_cycle")
                if isinstance(settlement_cycle, str):
                    settlement_cycle = settlement_cycle.strip() or None
                if settlement_cycle:
                    storage_cycle = convert_settlement_cycle_to_storage(
                        str(settlement_cycle).strip()
                    )
                    if storage_cycle is None:
                        errors.append(
                            f"行{row_num}: 无效的结算周期: {settlement_cycle} "
                            "(可选值：日结/周结/月结/季结/年结)"
                        )
                        continue
                    data["settlement_cycle"] = storage_cycle

                # 转换结算方式：导出/模板填中文「预付费/后付费」，须转英文存储值；
                # 纯空白字符串视为未填写（走 prepaid 默认值，而非报无效值）
                settlement_type = data.get("settlement_type")
                if settlement_type is None or (
                    isinstance(settlement_type, str) and not settlement_type.strip()
                ):
                    data["settlement_type"] = "prepaid"
                else:
                    storage_settlement_type = convert_settlement_type_to_storage(
                        str(settlement_type).strip()
                    )
                    if storage_settlement_type is None:
                        errors.append(
                            f"行{row_num}: 无效的结算方式: {settlement_type} (可选值：预付费/后付费)"
                        )
                        continue
                    data["settlement_type"] = storage_settlement_type

                # 转换 require_reconciliation（导出/模板为「是/否」或 true/false）
                data["require_reconciliation"] = convert_bool_field(
                    data.get("require_reconciliation")
                )

                # 数值字段清洗（月均拍摄量等）
                for num_field in [
                    "monthly_avg_shots",
                    "monthly_avg_shots_estimated",
                ]:
                    val = data.get(num_field)
                    if val is not None and val != 0:
                        try:
                            data[num_field] = int(float(str(val).strip()))
                        except (ValueError, TypeError):
                            data[num_field] = None
                    elif val == 0:
                        data[num_field] = None

                # 金额字段清洗
                for money_field in [
                    "estimated_annual_spend",
                    "actual_annual_spend_2025",
                ]:
                    val = data.get(money_field)
                    if val is not None and val != 0:
                        try:
                            data[money_field] = float(str(val).strip())
                        except (ValueError, TypeError):
                            data[money_field] = None
                    elif val == 0:
                        data[money_field] = None

                # 检查是否已存在
                if company_id in existing_company_ids:
                    errors.append(f"行{row_num}: 公司 ID {company_id} 已存在")
                    continue

                # 暂存 profile 数据（等待 flush 后设置 customer_id）
                profile_data = None
                profile_fields = {
                    "industry_type_id": data.get("industry_type_id"),
                    "scale_level": data.get("scale_level"),
                    "consume_level": data.get("consume_level"),
                    "monthly_avg_shots": data.get("monthly_avg_shots"),
                    "monthly_avg_shots_estimated": data.get("monthly_avg_shots_estimated"),
                    "estimated_annual_spend": data.get("estimated_annual_spend"),
                    "actual_annual_spend_2025": data.get("actual_annual_spend_2025"),
                }
                if any(v is not None for v in profile_fields.values()):
                    profile_data = profile_fields

                customer = Customer(
                    company_id=company_id,
                    name=name,
                    account_type=data.get("account_type"),
                    price_policy=storage_value,
                    manager_id=data.get("manager_id"),
                    sales_manager_id=data.get("sales_manager_id"),
                    settlement_cycle=data.get("settlement_cycle"),
                    settlement_type=data.get("settlement_type"),
                    is_key_customer=data.get("is_key_customer", False),
                    is_real_estate=data.get("is_real_estate"),
                    email=data.get("email"),
                    # 新增字段
                    erp_system=data.get("erp_system"),
                    first_payment_date=data.get("first_payment_date"),
                    onboarding_date=data.get("onboarding_date"),
                    cooperation_status=data.get("cooperation_status"),
                    is_settlement_enabled=data.get("is_settlement_enabled"),
                    require_reconciliation=data.get("require_reconciliation", False),
                    is_disabled=data.get("is_disabled"),
                    notes=data.get("notes"),
                    settlement_account_id=data.get("settlement_account_id"),
                )
                # dry_run 仅做校验，不构造 ORM 对象、不落库
                if not dry_run:
                    self.db.add(customer)
                    new_customers.append(customer)
                    # 暂存 profile 数据（等待 flush 后设置 customer_id）
                    if profile_data:
                        pending_profiles.append(
                            {
                                "data": profile_data,
                                "company_id": company_id,
                            }
                        )
                    # 同批次结算账户引用：目标 customer.id 要等 flush 后才有，
                    # 收集待解析（标记由路由层写入）
                    pending_account_cid = data.pop("_settlement_account_pending_company_id", None)
                    if pending_account_cid is not None:
                        pending_settlement.append((customer, pending_account_cid))
                existing_company_ids.add(company_id)  # 防止同批次重复

                success_count += 1
            except Exception as e:
                errors.append(f"行{row_num}: {str(e)}")

        # 批量创建余额记录和 profile（dry_run 跳过）
        if not dry_run and success_count > 0:
            # flush 后 customer.id 可用
            await self.db.flush()  # pyright: ignore[reportGeneralTypeIssues]

            # 同批次内 settlement_account_id 引用：路由层因目标尚未 flush 无法解析为
            # customer.id，此处新客户已 flush 有 id，按 company_id → id 映射回填。
            # 该映射同时供下方 profile 创建复用。
            company_id_to_id = {c.company_id: c.id for c in new_customers}
            if pending_settlement:
                for customer_obj, account_company_id in pending_settlement:
                    resolved_id = company_id_to_id.get(account_company_id)
                    if resolved_id is not None:
                        customer_obj.settlement_account_id = resolved_id
                    else:
                        # 理论上不应发生：路由层已校验目标在本批次内且未被剔除；
                        # 兜底记录警告，保持原值不阻塞正常批次
                        logger.warning(
                            "同批次结算账户引用解析失败：company_id=%s 未在本批次新客户中找到",
                            account_company_id,
                        )

            balances = [CustomerBalance(customer_id=c.id) for c in new_customers]
            self.db.add_all(balances)

            # 创建 profile 记录
            if pending_profiles:
                for p_info in pending_profiles:
                    customer_id = company_id_to_id.get(p_info["company_id"])
                    if customer_id:  # pyright: ignore[reportGeneralTypeIssues]
                        pd = p_info["data"]
                        profile = CustomerProfile(
                            customer_id=customer_id,
                            industry_type_id=pd.get("industry_type_id"),
                            scale_level=pd.get("scale_level"),
                            consume_level=pd.get("consume_level"),
                            monthly_avg_shots=pd.get("monthly_avg_shots"),
                            monthly_avg_shots_estimated=pd.get("monthly_avg_shots_estimated"),
                            estimated_annual_spend=pd.get("estimated_annual_spend"),
                            actual_annual_spend_2025=pd.get("actual_annual_spend_2025"),
                        )
                        self.db.add(profile)

        # dry_run 不提交
        if not dry_run:
            await self.db.commit()  # pyright: ignore[reportGeneralTypeIssues]
        return success_count, errors


async def clear_analytics_cache():
    """清除所有画像分析相关的缓存"""
    from ..cache.base import cache_service

    cache_keys = [
        ("analytics_profile", "industry"),
        ("analytics_profile", "scale"),
        ("analytics_profile", "consume_level"),
        ("analytics_profile", "real_estate"),
        ("analytics_profile", "real_estate_industry"),
    ]

    for key_ns, key_suffix in cache_keys:
        try:
            await cache_service.delete(key_ns, key_suffix)
        except Exception as e:
            print(f"[Cache Clear] 清除 {key_ns}:{key_suffix} 失败：{e}")
