"""客户分析服务"""

import logging
from calendar import monthrange
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional

from sqlalchemy import and_, case, extract, func, or_, select
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.billing import (
    AuditLog,
    CustomerBalance,
    Invoice,
    InvoiceItem,
    PricingRule,
    RechargeRecord,
    SyncTaskLog,
)
from ..models.customers import Customer, CustomerProfile
from ..models.daily_consumption import DailyConsumption
from ..models.forecast_config import ForecastUnitPrice
from ..models.industry_type import IndustryType
from ..models.users import User
from ..models.vr_settlement import VrSettlement
from ..utils.tiers import TierFormatError, normalize_tiers
from ..utils.timezone import cst_now, cst_today

logger = logging.getLogger(__name__)

# 季节 profile 窗口内最少有用量月数：低于此均值噪声过大，不生成季节因子
MIN_SEASONAL_MONTHS = 6


class AnalyticsService:
    """客户分析服务"""

    def __init__(self, db: AsyncSession):
        self.db = db

    # ========== 消耗分析 ==========

    async def _get_package_over_limit_estimates(
        self,
        start_date: datetime,
        end_date: datetime,
        customer_id: Optional[int] = None,
        mine_user_id: Optional[int] = None,
    ) -> Dict[int, Dict[str, Any]]:
        """计算限量套餐客户的超量费用估算

        查询指定时间段内所有限量套餐客户的累计订单数，
        与 limit_count 对比计算超量费用。

        mine_user_id: 数据可见性约束（服务端强制）。透传后仅统计当前用户
        负责（manager_id/sales_manager_id）的客户的超量费用，防止无
        customers:view_all 用户间接算入其他负责人的超量费用。

        Returns:
            {customer_id: {"over_limit_cost": float, "total_order_count": int, "limit_count": int}}
        """
        from decimal import Decimal

        # 查询限量套餐规则
        rule_stmt = select(PricingRule).where(
            PricingRule.pricing_type == "package",
            PricingRule.deleted_at.is_(None),
            PricingRule.effective_date <= end_date,
            (PricingRule.expiry_date.is_(None)) | (PricingRule.expiry_date >= start_date),
        )
        if customer_id:
            rule_stmt = rule_stmt.where(PricingRule.customer_id == customer_id)
        if mine_user_id:
            # 可见性约束：仅统计当前用户负责的客户的套餐规则
            rule_stmt = rule_stmt.join(Customer, Customer.id == PricingRule.customer_id).where(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )

        rule_result = await self.db.execute(rule_stmt)
        rules = rule_result.scalars().all()

        # 筛选限量套餐
        limited_rules = []
        for r in rules:
            pl = r.package_limits or {}
            if not pl.get("is_unlimited", False):
                limited_rules.append(r)

        if not limited_rules:
            return {}

        estimates: Dict[int, Dict[str, Any]] = {}
        for rule in limited_rules:
            pl = rule.package_limits or {}
            limit_count = Decimal(str(pl.get("limit_count", 0) or 0))
            if limit_count <= 0:
                continue
            over_limit_unit_price = Decimal(str(pl.get("over_limit_unit_price", 0) or 0))

            # 查询该客户在时间段内的累计订单数
            usage_stmt = select(func.sum(DailyConsumption.order_count).label("total_orders")).where(
                DailyConsumption.customer_id == rule.customer_id,
                DailyConsumption.consumption_date >= start_date,
                DailyConsumption.consumption_date <= end_date,
                DailyConsumption.deleted_at.is_(None),
            )
            usage_result = await self.db.execute(usage_stmt)
            total_orders = Decimal(str(usage_result.scalar() or 0))

            # 计算超量
            over_limit_quantity = max(Decimal(0), total_orders - limit_count)
            over_limit_cost = float(
                (over_limit_quantity * over_limit_unit_price).quantize(Decimal("0.01"))
            )

            # 如果已存在该客户的估算，取较大的（多条规则时不叠加）
            existing = estimates.get(rule.customer_id)
            if existing is None or over_limit_cost > existing["over_limit_cost"]:
                estimates[rule.customer_id] = {
                    "over_limit_cost": over_limit_cost,
                    "total_order_count": int(total_orders),
                    "limit_count": int(limit_count),
                    "over_limit_quantity": int(over_limit_quantity),
                }

        return estimates

    async def get_consumption_trend(
        self,
        start_date: date | datetime,
        end_date: date | datetime,
        customer_id: Optional[int] = None,
        keyword: Optional[str] = None,
        mine_user_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """获取消耗趋势（月度）

        mine_user_id: 数据可见性约束（服务端强制），非空时仅统计该用户负责的客户。
        """
        # 按月份聚合消耗金额
        stmt = (
            select(
                extract("year", Invoice.period_start).label("year"),
                extract("month", Invoice.period_start).label("month"),
                func.sum(Invoice.total_amount).label("total_amount"),
            )
            .join(Customer, Invoice.customer_id == Customer.id)
            .where(
                and_(
                    Invoice.period_start >= start_date,
                    Invoice.period_end <= end_date,
                    Invoice.status != "cancelled",
                    Customer.deleted_at.is_(None),
                )
            )
        )

        if customer_id:
            stmt = stmt.where(Invoice.customer_id == customer_id)
        if keyword:
            stmt = stmt.where(Customer.name.ilike(f"%{keyword}%"))
        if mine_user_id is not None:
            stmt = stmt.where(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )

        stmt = stmt.group_by(
            extract("year", Invoice.period_start),
            extract("month", Invoice.period_start),
        ).order_by(
            extract("year", Invoice.period_start),
            extract("month", Invoice.period_start),
        )

        result = (await self.db.execute(stmt)).all()
        return [
            {
                "year": int(row.year),
                "month": int(row.month),
                "period": f"{int(row.year)}-{int(row.month):02d}",
                "total_amount": float(row.total_amount) if row.total_amount else 0.0,
            }
            for row in result
        ]

    async def get_consumption_trend_with_metric(
        self,
        start_date: datetime,
        end_date: datetime,
        metric: str = "cost",
        customer_id: Optional[int] = None,
        keyword: Optional[str] = None,
        account_type: Optional[str] = None,
        is_real_estate: Optional[bool] = None,
        industry: Optional[str] = None,
        scale_level: Optional[str] = None,
        consume_level: Optional[str] = None,
        erp_system: Optional[str] = None,
        manager_id: Optional[int] = None,
        sales_manager_id: Optional[int] = None,
        mine_user_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """获取消耗趋势（支持订单数量和结算费用切换，支持多维度筛选）

        mine_user_id: 数据可见性约束（服务端强制）。
        """
        from ..models.daily_consumption import DailyConsumption

        # 按日期聚合
        stmt = (
            select(
                DailyConsumption.consumption_date.label("date"),
                func.sum(DailyConsumption.order_count).label("order_count"),
                func.sum(DailyConsumption.total_cost).label("cost"),
            )
            .join(Customer, DailyConsumption.customer_id == Customer.id)
            .where(
                and_(
                    DailyConsumption.consumption_date >= start_date,
                    DailyConsumption.consumption_date <= end_date,
                    Customer.deleted_at.is_(None),
                )
            )
        )

        if customer_id:
            stmt = stmt.where(DailyConsumption.customer_id == customer_id)
        if keyword:
            stmt = stmt.where(Customer.name.ilike(f"%{keyword}%"))
        if account_type:
            stmt = stmt.where(Customer.account_type == account_type)
        if is_real_estate is not None:
            stmt = stmt.where(Customer.is_real_estate.is_(is_real_estate))
        if manager_id:
            stmt = stmt.where(Customer.manager_id == manager_id)
        if sales_manager_id:
            stmt = stmt.where(Customer.sales_manager_id == sales_manager_id)
        if mine_user_id:
            stmt = stmt.where(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )
        # 需要关联 CustomerProfile 的筛选条件
        if industry or scale_level or consume_level:
            stmt = stmt.outerjoin(CustomerProfile, Customer.id == CustomerProfile.customer_id)
            if scale_level:
                stmt = stmt.where(CustomerProfile.scale_level == scale_level)
        if consume_level:
            stmt = stmt.where(CustomerProfile.consume_level == consume_level)
        if erp_system:
            # ERP 系统筛选：Customer.erp_system 存 ErpSystem.value，精确匹配（Customer 已 join）
            stmt = stmt.where(Customer.erp_system == erp_system)
        if industry:
            industry_names = [n.strip() for n in industry.split(",") if n.strip()]
            if industry_names:
                stmt = stmt.outerjoin(
                    IndustryType, CustomerProfile.industry_type_id == IndustryType.id
                )
                stmt = stmt.where(IndustryType.name.in_(industry_names))

        stmt = stmt.group_by(DailyConsumption.consumption_date).order_by(
            DailyConsumption.consumption_date
        )

        # 消耗日期：consumption_date 存 UTC datetime（本地日期的 UTC 起点），
        # 转回 CST 本地日期（YYYY-MM-DD）返回，避免前端显示 ISO 串与日期偏移一天
        from ..utils.timezone import utc_to_cst_date_str

        result = (await self.db.execute(stmt)).all()
        trend_data = [
            {
                "date": utc_to_cst_date_str(row.date) if row.date else None,
                "order_count": int(row.order_count) if row.order_count else 0,
                "cost": float(row.cost) if row.cost else 0.0,
            }
            for row in result
        ]

        # 限量套餐超量费用估算：加到最后一天的费用中
        if trend_data and metric == "cost":
            over_limit_estimates = await self._get_package_over_limit_estimates(
                start_date, end_date, customer_id=customer_id, mine_user_id=mine_user_id
            )
            if over_limit_estimates:
                total_over_limit = sum(e["over_limit_cost"] for e in over_limit_estimates.values())
                if total_over_limit > 0:
                    trend_data[-1]["cost"] = round(trend_data[-1]["cost"] + total_over_limit, 2)
                    trend_data[-1]["over_limit_cost_estimate"] = round(total_over_limit, 2)

        return trend_data

    async def get_device_type_distribution_with_metric(
        self,
        start_date: datetime,
        end_date: datetime,
        metric: str = "cost",
        customer_id: Optional[int] = None,
        keyword: Optional[str] = None,
        account_type: Optional[str] = None,
        is_real_estate: Optional[bool] = None,
        industry: Optional[str] = None,
        scale_level: Optional[str] = None,
        consume_level: Optional[str] = None,
        erp_system: Optional[str] = None,
        manager_id: Optional[int] = None,
        sales_manager_id: Optional[int] = None,
        mine_user_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """获取设备类型分布（支持订单数量和结算费用切换，支持多维度筛选）

        mine_user_id: 数据可见性约束（服务端强制）。
        """
        from ..models.daily_consumption import DailyConsumption

        stmt = (
            select(
                DailyConsumption.device_type,
                func.sum(DailyConsumption.order_count).label("order_count"),
                func.sum(DailyConsumption.total_cost).label("cost"),
            )
            .join(Customer, DailyConsumption.customer_id == Customer.id)
            .where(
                and_(
                    DailyConsumption.consumption_date >= start_date,
                    DailyConsumption.consumption_date <= end_date,
                    Customer.deleted_at.is_(None),
                )
            )
        )

        if customer_id:
            stmt = stmt.where(DailyConsumption.customer_id == customer_id)
        if keyword:
            stmt = stmt.where(Customer.name.ilike(f"%{keyword}%"))
        if account_type:
            stmt = stmt.where(Customer.account_type == account_type)
        if is_real_estate is not None:
            stmt = stmt.where(Customer.is_real_estate.is_(is_real_estate))
        if manager_id:
            stmt = stmt.where(Customer.manager_id == manager_id)
        if sales_manager_id:
            stmt = stmt.where(Customer.sales_manager_id == sales_manager_id)
        if mine_user_id:
            stmt = stmt.where(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )
        # 需要关联 CustomerProfile 的筛选条件
        if industry or scale_level or consume_level:
            stmt = stmt.outerjoin(CustomerProfile, Customer.id == CustomerProfile.customer_id)
            if scale_level:
                stmt = stmt.where(CustomerProfile.scale_level == scale_level)
        if consume_level:
            stmt = stmt.where(CustomerProfile.consume_level == consume_level)
        if erp_system:
            # ERP 系统筛选：Customer.erp_system 存 ErpSystem.value，精确匹配（Customer 已 join）
            stmt = stmt.where(Customer.erp_system == erp_system)
        if industry:
            industry_names = [n.strip() for n in industry.split(",") if n.strip()]
            if industry_names:
                stmt = stmt.outerjoin(
                    IndustryType, CustomerProfile.industry_type_id == IndustryType.id
                )
                stmt = stmt.where(IndustryType.name.in_(industry_names))

        stmt = stmt.group_by(DailyConsumption.device_type)

        result = (await self.db.execute(stmt)).all()

        # 计算总数用于百分比
        total_order_count = sum(int(row.order_count) for row in result if row.order_count)
        total_cost = sum(float(row.cost) for row in result if row.cost)

        dist_data = [
            {
                "device_type": row.device_type,
                "order_count": int(row.order_count) if row.order_count else 0,
                "cost": float(row.cost) if row.cost else 0.0,
                "order_count_percentage": round(int(row.order_count) / total_order_count * 100, 2)
                if total_order_count > 0
                else 0,
                "cost_percentage": round(float(row.cost) / total_cost * 100, 2)
                if total_cost > 0
                else 0,
            }
            for row in result
        ]

        # 限量套餐超量费用估算：加到 "package" 设备类型上
        if dist_data and metric == "cost":
            over_limit_estimates = await self._get_package_over_limit_estimates(
                start_date, end_date, customer_id=customer_id, mine_user_id=mine_user_id
            )
            if over_limit_estimates:
                total_over_limit = sum(e["over_limit_cost"] for e in over_limit_estimates.values())
                if total_over_limit > 0:
                    # 找到 package 设备类型，加到其费用中
                    for d in dist_data:
                        if d["device_type"] == "package":
                            d["cost"] = round(d["cost"] + total_over_limit, 2)
                            d["over_limit_cost_estimate"] = round(total_over_limit, 2)
                            break
                    else:
                        # 如果没有 package 设备类型，新增一条
                        dist_data.append(
                            {
                                "device_type": "package",
                                "order_count": 0,
                                "cost": round(total_over_limit, 2),
                                "order_count_percentage": 0,
                                "cost_percentage": 0,
                                "over_limit_cost_estimate": round(total_over_limit, 2),
                            }
                        )
                    # 重新计算百分比
                    new_total_cost = sum(d["cost"] for d in dist_data)
                    for d in dist_data:
                        d["cost_percentage"] = (
                            round(d["cost"] / new_total_cost * 100, 2) if new_total_cost > 0 else 0
                        )

        return dist_data

    async def get_top_customers(
        self, start_date: datetime, end_date: datetime, limit: int = 10
    ) -> List[Dict[str, Any]]:
        """获取 Top 消耗客户"""
        stmt = (
            select(
                Customer.id,
                Customer.name,
                Customer.company_id,
                func.sum(Invoice.total_amount).label("total_amount"),
            )
            .join(Invoice, Customer.id == Invoice.customer_id)
            .where(
                and_(
                    Invoice.period_start >= start_date,
                    Invoice.period_end <= end_date,
                    Invoice.status != "cancelled",
                    Customer.deleted_at.is_(None),
                )
            )
            .group_by(Customer.id, Customer.name, Customer.company_id)
            .order_by(func.sum(Invoice.total_amount).desc())
            .limit(limit)
        )

        result = (await self.db.execute(stmt)).all()
        return [
            {
                "customer_id": row.id,
                "company_id": row.company_id,
                "customer_name": row.name,
                "total_amount": float(row.total_amount) if row.total_amount else 0.0,
            }
            for row in result
        ]

    @staticmethod
    def _apply_consumption_customer_filters(
        stmt: Any,
        *,
        keyword: Optional[str] = None,
        account_type: Optional[str] = None,
        is_real_estate: Optional[bool] = None,
        industry: Optional[str] = None,
        scale_level: Optional[str] = None,
        consume_level: Optional[str] = None,
        erp_system: Optional[str] = None,
        manager_id: Optional[int] = None,
        sales_manager_id: Optional[int] = None,
        mine_user_id: Optional[int] = None,
    ) -> Any:
        """叠加消耗分析页统一筛选条件（调用方查询需已包含 Customer 表）"""
        if keyword:
            stmt = stmt.where(Customer.name.ilike(f"%{keyword}%"))
        if account_type:
            stmt = stmt.where(Customer.account_type == account_type)
        if is_real_estate is not None:
            stmt = stmt.where(Customer.is_real_estate.is_(is_real_estate))
        if manager_id:
            stmt = stmt.where(Customer.manager_id == manager_id)
        if sales_manager_id:
            stmt = stmt.where(Customer.sales_manager_id == sales_manager_id)
        if mine_user_id:
            stmt = stmt.where(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )
        if industry or scale_level or consume_level:
            stmt = stmt.outerjoin(CustomerProfile, Customer.id == CustomerProfile.customer_id)
            if scale_level:
                stmt = stmt.where(CustomerProfile.scale_level == scale_level)
        if consume_level:
            stmt = stmt.where(CustomerProfile.consume_level == consume_level)
        if erp_system:
            stmt = stmt.where(Customer.erp_system == erp_system)
        if industry:
            industry_names = [n.strip() for n in industry.split(",") if n.strip()]
            if industry_names:
                stmt = stmt.outerjoin(
                    IndustryType, CustomerProfile.industry_type_id == IndustryType.id
                )
                stmt = stmt.where(IndustryType.name.in_(industry_names))
        return stmt

    async def get_consumption_customer_counts(
        self,
        start_date: datetime,
        end_date: datetime,
        keyword: Optional[str] = None,
        account_type: Optional[str] = None,
        is_real_estate: Optional[bool] = None,
        industry: Optional[str] = None,
        scale_level: Optional[str] = None,
        consume_level: Optional[str] = None,
        erp_system: Optional[str] = None,
        manager_id: Optional[int] = None,
        sales_manager_id: Optional[int] = None,
        mine_user_id: Optional[int] = None,
    ) -> Dict[str, int]:
        """消耗分析页客户数口径：周期内有消耗的活跃客户数 + 当前筛选下客户总数

        客户总数不受时间范围限制；与排行的筛选条件一致（页面默认账号类型为正式账号、
        仅房产客户，即「活跃客户数 / 当前筛选客户总数」）。mine_user_id: 数据可见性约束（服务端强制）。
        """
        filters: dict[str, Any] = dict(
            keyword=keyword,
            account_type=account_type,
            is_real_estate=is_real_estate,
            industry=industry,
            scale_level=scale_level,
            consume_level=consume_level,
            erp_system=erp_system,
            manager_id=manager_id,
            sales_manager_id=sales_manager_id,
            mine_user_id=mine_user_id,
        )
        active_stmt = (
            select(func.count(func.distinct(DailyConsumption.customer_id)))
            .join(Customer, DailyConsumption.customer_id == Customer.id)
            .where(
                and_(
                    DailyConsumption.consumption_date >= start_date,
                    DailyConsumption.consumption_date <= end_date,
                    Customer.deleted_at.is_(None),
                )
            )
        )
        active_stmt = self._apply_consumption_customer_filters(active_stmt, **filters)
        total_stmt = select(func.count(func.distinct(Customer.id))).where(
            Customer.deleted_at.is_(None)
        )
        total_stmt = self._apply_consumption_customer_filters(total_stmt, **filters)

        active = int((await self.db.execute(active_stmt)).scalar() or 0)
        total = int((await self.db.execute(total_stmt)).scalar() or 0)
        return {"active_customers": active, "total_customers": total}

    async def get_top_customers_with_metric(
        self,
        start_date: datetime,
        end_date: datetime,
        metric: str = "cost",
        limit: int = 10,
        keyword: Optional[str] = None,
        account_type: Optional[str] = None,
        is_real_estate: Optional[bool] = None,
        industry: Optional[str] = None,
        scale_level: Optional[str] = None,
        consume_level: Optional[str] = None,
        erp_system: Optional[str] = None,
        manager_id: Optional[int] = None,
        sales_manager_id: Optional[int] = None,
        mine_user_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """获取 Top 客户排行（支持多维度筛选）

        mine_user_id: 数据可见性约束（服务端强制）。
        """
        from ..models.daily_consumption import DailyConsumption

        stmt = (
            select(
                Customer.id,
                Customer.name,
                Customer.company_id,
                func.sum(DailyConsumption.order_count).label("order_count"),
                func.sum(DailyConsumption.total_cost).label("cost"),
            )
            .join(DailyConsumption, DailyConsumption.customer_id == Customer.id)
            .where(
                and_(
                    DailyConsumption.consumption_date >= start_date,
                    DailyConsumption.consumption_date <= end_date,
                    Customer.deleted_at.is_(None),
                )
            )
        )

        stmt = self._apply_consumption_customer_filters(
            stmt,
            keyword=keyword,
            account_type=account_type,
            is_real_estate=is_real_estate,
            industry=industry,
            scale_level=scale_level,
            consume_level=consume_level,
            erp_system=erp_system,
            manager_id=manager_id,
            sales_manager_id=sales_manager_id,
            mine_user_id=mine_user_id,
        )

        stmt = stmt.group_by(Customer.id, Customer.name, Customer.company_id)

        # 根据 metric 排序
        if metric == "order_count":
            stmt = stmt.order_by(func.sum(DailyConsumption.order_count).desc())
        else:
            stmt = stmt.order_by(func.sum(DailyConsumption.total_cost).desc())

        stmt = stmt.limit(limit)

        result = (await self.db.execute(stmt)).all()
        customers_data = [
            {
                "customer_id": row.id,
                "company_id": row.company_id,
                "customer_name": row.name,
                "order_count": int(row.order_count) if row.order_count else 0,
                "cost": float(row.cost) if row.cost else 0.0,
            }
            for row in result
        ]

        # 限量套餐超量费用估算：加到每个客户的总费用中
        if customers_data and metric == "cost":
            over_limit_estimates = await self._get_package_over_limit_estimates(
                start_date, end_date, mine_user_id=mine_user_id
            )
            for c in customers_data:
                est = over_limit_estimates.get(c["customer_id"])
                if est and est["over_limit_cost"] > 0:
                    c["cost"] = round(c["cost"] + est["over_limit_cost"], 2)
                    c["over_limit_cost_estimate"] = round(est["over_limit_cost"], 2)

        return customers_data

    async def get_device_type_distribution(
        self, start_date: datetime, end_date: datetime, customer_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """获取设备类型分布"""
        stmt = (
            select(
                InvoiceItem.device_type,
                func.sum(InvoiceItem.quantity).label("total_quantity"),
                func.sum(InvoiceItem.quantity * InvoiceItem.unit_price).label("total_amount"),
            )
            .join(Invoice, InvoiceItem.invoice_id == Invoice.id)
            .where(
                and_(
                    Invoice.period_start >= start_date,
                    Invoice.period_end <= end_date,
                    Invoice.status != "cancelled",
                )
            )
        )

        if customer_id:
            stmt = stmt.where(Invoice.customer_id == customer_id)

        stmt = stmt.group_by(InvoiceItem.device_type)

        result = (await self.db.execute(stmt)).all()
        return [
            {
                "device_type": row.device_type,
                "total_quantity": float(row.total_quantity) if row.total_quantity else 0.0,
                "total_amount": float(row.total_amount) if row.total_amount else 0.0,
            }
            for row in result
        ]

    async def get_daily_usage_trend(
        self, start_date: datetime, end_date: datetime, customer_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """获取每日用量趋势"""
        stmt = select(
            DailyConsumption.consumption_date.label("usage_date"),
            DailyConsumption.device_type,
            func.sum(DailyConsumption.order_count).label("total_quantity"),
        ).where(
            and_(
                DailyConsumption.consumption_date >= start_date,
                DailyConsumption.consumption_date <= end_date,
            )
        )

        if customer_id:
            stmt = stmt.where(DailyConsumption.customer_id == customer_id)

        stmt = stmt.group_by(
            DailyConsumption.consumption_date, DailyConsumption.device_type
        ).order_by(DailyConsumption.consumption_date)

        result = (await self.db.execute(stmt)).all()
        return [
            {
                "usage_date": row.usage_date.isoformat(),
                "device_type": row.device_type,
                "total_quantity": float(row.total_quantity) if row.total_quantity else 0.0,
            }
            for row in result
        ]

    # ========== 回款分析 ==========

    def _apply_customer_filters(
        self,
        stmt,
        *,
        customer_id: Optional[int] = None,
        keyword: Optional[str] = None,
        account_type: Optional[str] = None,
        industry: Optional[str] = None,
        scale_level: Optional[str] = None,
        consume_level: Optional[str] = None,
        manager_id: Optional[int] = None,
        sales_manager_id: Optional[int] = None,
        mine_user_id: Optional[int] = None,
    ):
        """对已 JOIN Customer 的查询追加多维度筛选条件，返回新 stmt

        mine_user_id: 数据可见性约束（服务端强制）。非 None 时仅返回该用户
        （作为运营经理或销售经理）负责客户的数据。
        """
        if customer_id:
            stmt = stmt.where(Invoice.customer_id == customer_id)
        if keyword:
            stmt = stmt.where(Customer.name.ilike(f"%{keyword}%"))
        if account_type:
            stmt = stmt.where(Customer.account_type == account_type)
        if scale_level:
            stmt = stmt.where(Customer.scale_level == scale_level)  # pyright: ignore[reportAttributeAccessIssue]
        if consume_level:
            stmt = stmt.where(Customer.consume_level == consume_level)  # pyright: ignore[reportAttributeAccessIssue]
        if manager_id:
            stmt = stmt.where(Customer.manager_id == manager_id)
        if sales_manager_id:
            stmt = stmt.where(Customer.sales_manager_id == sales_manager_id)
        if mine_user_id:
            stmt = stmt.where(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )
        if industry:
            industry_names = [n.strip() for n in industry.split(",") if n.strip()]
            if industry_names:
                stmt = stmt.outerjoin(
                    CustomerProfile, Customer.id == CustomerProfile.customer_id
                ).outerjoin(IndustryType, CustomerProfile.industry_type_id == IndustryType.id)
                stmt = stmt.where(IndustryType.name.in_(industry_names))
        return stmt

    async def get_payment_analysis(
        self,
        start_date: datetime,
        end_date: datetime,
        customer_id: Optional[int] = None,
        keyword: Optional[str] = None,
        account_type: Optional[str] = None,
        industry: Optional[str] = None,
        scale_level: Optional[str] = None,
        consume_level: Optional[str] = None,
        manager_id: Optional[int] = None,
        sales_manager_id: Optional[int] = None,
        mine_user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """获取回款分析数据

        应收总额：非草稿、非取消的结算单 total_amount 之和
        减免总额：同上范围的 discount_amount 之和
        已回款：状态为 paid/completed 的结算单 (total_amount - discount_amount) 之和
        回款率：已回款 / 应收净额 × 100
        待回款：应收净额 - 已回款

        mine_user_id: 数据可见性约束（服务端强制）。
        """
        # 排除草稿和已取消的结算单（草稿尚未发出，不计入应收）
        active_status_filter = and_(
            Invoice.status != "cancelled",
            Invoice.status != "draft",
        )

        filter_kwargs = dict(
            customer_id=customer_id,
            keyword=keyword,
            account_type=account_type,
            industry=industry,
            scale_level=scale_level,
            consume_level=consume_level,
            manager_id=manager_id,
            sales_manager_id=sales_manager_id,
            mine_user_id=mine_user_id,
        )

        # 应收金额（非草稿、非取消）
        invoice_stmt = (
            select(
                func.sum(Invoice.total_amount).label("total_invoiced"),
                func.sum(Invoice.discount_amount).label("total_discount"),
                func.sum(Invoice.total_amount - Invoice.discount_amount).label("total_final"),
            )
            .join(Customer, Invoice.customer_id == Customer.id)
            .where(
                and_(
                    Invoice.period_start >= start_date,
                    Invoice.period_end <= end_date,
                    active_status_filter,
                    Customer.deleted_at.is_(None),
                )
            )
        )
        invoice_stmt = self._apply_customer_filters(invoice_stmt, **filter_kwargs)  # pyright: ignore[reportArgumentType]

        # 已回款金额（状态为 paid/completed 的结算单净额）
        paid_stmt = (
            select(func.sum(Invoice.total_amount - Invoice.discount_amount).label("total_paid"))
            .join(Customer, Invoice.customer_id == Customer.id)
            .where(
                and_(
                    Invoice.period_start >= start_date,
                    Invoice.period_end <= end_date,
                    Invoice.status.in_(["completed"]),
                    Customer.deleted_at.is_(None),
                )
            )
        )
        paid_stmt = self._apply_customer_filters(paid_stmt, **filter_kwargs)  # pyright: ignore[reportArgumentType]

        invoice_result = (await self.db.execute(invoice_stmt)).first()
        paid_result = (await self.db.execute(paid_stmt)).first()

        total_invoiced = float(invoice_result.total_invoiced or 0)  # pyright: ignore[reportOptionalMemberAccess]
        total_final = float(invoice_result.total_final or 0)  # pyright: ignore[reportOptionalMemberAccess]
        total_paid = float(paid_result.total_paid or 0)  # pyright: ignore[reportOptionalMemberAccess]

        return {
            "total_invoiced": total_invoiced,
            "total_discount": float(invoice_result.total_discount or 0),  # pyright: ignore[reportOptionalMemberAccess]
            "total_final": total_final,
            "total_paid": total_paid,
            "completion_rate": round(total_paid / total_final * 100, 2) if total_final > 0 else 0,
            "difference": round(total_final - total_paid, 2),
        }

    async def get_invoice_status_stats(
        self,
        start_date: datetime,
        end_date: datetime,
        customer_id: Optional[int] = None,
        keyword: Optional[str] = None,
        account_type: Optional[str] = None,
        industry: Optional[str] = None,
        scale_level: Optional[str] = None,
        consume_level: Optional[str] = None,
        manager_id: Optional[int] = None,
        sales_manager_id: Optional[int] = None,
        mine_user_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """获取结算单状态统计

        返回字段包含 name（状态标识）、count（数量）、percentage（占比）、total_amount（金额）

        mine_user_id: 数据可见性约束（服务端强制）。
        """
        filter_kwargs = dict(
            customer_id=customer_id,
            keyword=keyword,
            account_type=account_type,
            industry=industry,
            scale_level=scale_level,
            consume_level=consume_level,
            manager_id=manager_id,
            sales_manager_id=sales_manager_id,
            mine_user_id=mine_user_id,
        )

        stmt = (
            select(
                Invoice.status,
                func.count(Invoice.id).label("count"),
                func.sum(Invoice.total_amount - Invoice.discount_amount).label("total_amount"),
            )
            .join(Customer, Invoice.customer_id == Customer.id)
            .where(
                and_(
                    Invoice.period_start >= start_date,
                    Invoice.period_end <= end_date,
                    Customer.deleted_at.is_(None),
                )
            )
        )
        stmt = self._apply_customer_filters(stmt, **filter_kwargs)  # pyright: ignore[reportArgumentType]
        stmt = stmt.group_by(Invoice.status)

        result = (await self.db.execute(stmt)).all()
        total_count = sum(row.count for row in result)  # pyright: ignore[reportArgumentType, reportCallIssue]

        return [
            {
                "name": row.status,
                "count": row.count,
                "percentage": round(row.count / total_count * 100, 1) if total_count > 0 else 0,
                "total_amount": float(row.total_amount) if row.total_amount else 0.0,
            }
            for row in result
        ]

    async def get_payment_trend(
        self,
        start_date: datetime,
        end_date: datetime,
        months: int = 6,
        customer_id: Optional[int] = None,
        keyword: Optional[str] = None,
        account_type: Optional[str] = None,
        industry: Optional[str] = None,
        scale_level: Optional[str] = None,
        consume_level: Optional[str] = None,
        manager_id: Optional[int] = None,
        sales_manager_id: Optional[int] = None,
        mine_user_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """获取月度回款趋势数据

        按月聚合应收和已回款金额，用于图表展示。
        mine_user_id: 数据可见性约束（服务端强制）。
        """
        from dateutil.relativedelta import relativedelta

        trend: List[Dict[str, Any]] = []
        now = datetime.utcnow().date()

        for i in range(months - 1, -1, -1):
            month_date = now - relativedelta(months=i)
            from datetime import datetime as dt

            from ..utils.timezone import CST, UTC

            month_start = dt(month_date.year, month_date.month, 1, 0, 0, 0, tzinfo=CST).astimezone(
                UTC
            )
            month_end = dt(
                month_date.year,
                month_date.month,
                monthrange(month_date.year, month_date.month)[1],
                23,
                59,
                59,
                tzinfo=CST,
            ).astimezone(UTC)

            data = await self.get_payment_analysis(
                month_start,
                month_end,
                customer_id=customer_id,
                keyword=keyword,
                account_type=account_type,
                industry=industry,
                scale_level=scale_level,
                consume_level=consume_level,
                manager_id=manager_id,
                sales_manager_id=sales_manager_id,
                mine_user_id=mine_user_id,
            )
            trend.append(
                {
                    "period": f"{month_date.year}-{month_date.month:02d}",
                    "invoiced": data["total_invoiced"],
                    "discount": data["total_discount"],
                    "paid": data["total_paid"],
                    "completion_rate": data["completion_rate"],
                }
            )

        return trend

    # ========== 健康度分析 ==========

    async def get_customer_health_stats(self, mine_user_id: Optional[int] = None) -> Dict[str, Any]:
        """获取客户健康度统计

        活跃客户：最近 90 天有 DailyConsumption 记录的客户
        余额预警：余额 < 1000 的客户
        流失风险：曾有过消耗但最近 90 天无消耗的客户

        mine_user_id: 数据可见性约束（服务端强制）。
        """
        from datetime import timedelta

        ninety_days_ago = datetime.utcnow() - timedelta(days=90)

        # 可见性过滤条件（无 view_all 时仅统计当前用户负责的客户）
        scope_conds = (
            [or_(Customer.manager_id == mine_user_id, Customer.sales_manager_id == mine_user_id)]
            if mine_user_id
            else []
        )

        # 查询 1: 总客户数 + 活跃客户数（通过 DailyConsumption 关联）
        # 拆分为独立查询避免与 CustomerBalance 的笛卡尔积
        active_stmt = (
            select(func.count(func.distinct(DailyConsumption.customer_id)))
            .join(Customer, DailyConsumption.customer_id == Customer.id)
            .where(
                and_(
                    DailyConsumption.consumption_date >= ninety_days_ago.date(),
                    Customer.deleted_at.is_(None),
                )
            )
        )
        if scope_conds:
            active_stmt = active_stmt.where(*scope_conds)
        active_count = (await self.db.execute(active_stmt)).scalar() or 0

        # 查询 2: 总客户数
        total_stmt = select(func.count(Customer.id)).where(
            and_(Customer.deleted_at.is_(None), Customer.is_disabled.is_(False))
        )
        if scope_conds:
            total_stmt = total_stmt.where(*scope_conds)
        total_count = (await self.db.execute(total_stmt)).scalar() or 0

        # 查询 3: 余额预警数（独立查询避免笛卡尔积）
        warning_stmt = (
            select(func.count(CustomerBalance.customer_id))
            .join(Customer, CustomerBalance.customer_id == Customer.id)
            .where(
                and_(
                    CustomerBalance.total_amount < 1000,
                    CustomerBalance.deleted_at.is_(None),
                    Customer.deleted_at.is_(None),
                )
            )
        )
        if scope_conds:
            warning_stmt = warning_stmt.where(*scope_conds)
        warning_count = (await self.db.execute(warning_stmt)).scalar() or 0

        # 查询 4: 流失风险客户（曾有过消耗但最近 90 天无消耗）
        # 使用 DailyConsumption 而非 ConsumptionRecord
        has_usage_subq = (
            select(func.distinct(DailyConsumption.customer_id).label("customer_id"))
            .where(DailyConsumption.deleted_at.is_(None))
            .subquery()
        )
        recent_usage_subq = (
            select(func.distinct(DailyConsumption.customer_id).label("customer_id"))
            .where(
                and_(
                    DailyConsumption.consumption_date >= ninety_days_ago.date(),
                    DailyConsumption.deleted_at.is_(None),
                )
            )
            .subquery()
        )
        churn_stmt = (
            select(func.count(Customer.id))
            .join(has_usage_subq, Customer.id == has_usage_subq.c.customer_id)
            .outerjoin(recent_usage_subq, Customer.id == recent_usage_subq.c.customer_id)
            .where(
                and_(
                    Customer.deleted_at.is_(None),
                    recent_usage_subq.c.customer_id.is_(None),
                )
            )
        )
        if scope_conds:
            churn_stmt = churn_stmt.where(*scope_conds)
        churn_count = (await self.db.execute(churn_stmt)).scalar() or 0

        return {
            "total_customers": total_count,
            "active_customers": active_count,
            "inactive_customers": total_count - active_count,
            "warning_customers": warning_count,
            "churn_risk_customers": churn_count,
            "active_rate": round(active_count / total_count * 100, 2) if total_count > 0 else 0,
        }

    async def get_balance_warning_list(
        self, threshold: float = 1000, mine_user_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """获取余额预警客户列表

        mine_user_id: 数据可见性约束（服务端强制）。
        """
        stmt = (
            select(
                Customer.id,
                Customer.name,
                Customer.company_id,
                CustomerBalance.total_amount,
                CustomerBalance.real_amount,
                CustomerBalance.bonus_amount,
                User.real_name.label("manager_name"),
            )
            .join(CustomerBalance, Customer.id == CustomerBalance.customer_id)
            .outerjoin(User, Customer.manager_id == User.id)
            .where(
                and_(
                    CustomerBalance.total_amount < threshold,
                    Customer.deleted_at.is_(None),
                )
            )
            .order_by(CustomerBalance.total_amount.asc())
        )
        if mine_user_id:
            stmt = stmt.where(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )

        result = (await self.db.execute(stmt)).all()
        return [
            {
                "customer_id": row.id,
                "company_id": row.company_id,
                "customer_name": row.name,
                "total_amount": float(row.total_amount) if row.total_amount else 0.0,
                "real_amount": float(row.real_amount) if row.real_amount else 0.0,
                "bonus_amount": float(row.bonus_amount) if row.bonus_amount else 0.0,
                "manager_name": row.manager_name or "未分配",
            }
            for row in result
        ]

    async def get_inactive_customers(
        self,
        days: int = 30,
        limit: Optional[int] = None,
        mine_user_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """获取长期未消耗客户列表

        基于 DailyConsumption 表查找：曾经有消耗记录但最近 N 天无消耗的客户。
        返回 days 字段表示距离上次消耗的天数。

        mine_user_id: 数据可见性约束（服务端强制）。
        """
        from datetime import timedelta

        cutoff_date = (datetime.utcnow() - timedelta(days=days)).date()

        # 子查询：每个客户最近一次消耗日期
        last_usage_subq = (
            select(
                DailyConsumption.customer_id.label("customer_id"),
                func.max(DailyConsumption.consumption_date).label("last_date"),
            )
            .where(DailyConsumption.deleted_at.is_(None))
            .group_by(DailyConsumption.customer_id)
            .subquery()
        )

        # 子查询：最近 N 天内有消耗的客户
        recent_usage_subq = (
            select(func.distinct(DailyConsumption.customer_id).label("customer_id"))
            .where(
                and_(
                    DailyConsumption.consumption_date >= cutoff_date,
                    DailyConsumption.deleted_at.is_(None),
                )
            )
            .subquery()
        )

        stmt = (
            select(
                Customer.id,
                Customer.name,
                Customer.company_id,
                Customer.manager_id,
                User.real_name.label("manager_name"),
                last_usage_subq.c.last_date.label("last_consumption_date"),
            )
            .join(last_usage_subq, Customer.id == last_usage_subq.c.customer_id)
            .outerjoin(recent_usage_subq, Customer.id == recent_usage_subq.c.customer_id)
            .outerjoin(User, Customer.manager_id == User.id)
            .where(
                and_(
                    Customer.deleted_at.is_(None),
                    recent_usage_subq.c.customer_id.is_(None),
                )
            )
            .order_by(last_usage_subq.c.last_date.asc())
        )
        if mine_user_id:
            stmt = stmt.where(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )
        if limit is not None:
            stmt = stmt.limit(limit)

        now = datetime.utcnow().date()
        result = (await self.db.execute(stmt)).all()
        items = []
        for row in result:
            # consumption_date 为 timestamptz（datetime），统一转为 date 再计算天数
            last_date = row.last_consumption_date
            if isinstance(last_date, datetime):
                last_date = last_date.date()
            items.append(
                {
                    "customer_id": row.id,
                    "company_id": row.company_id,
                    "customer_name": row.name,
                    "manager_id": row.manager_id,
                    "manager_name": row.manager_name or "未分配",
                    "last_consumption_date": (
                        row.last_consumption_date.isoformat() if row.last_consumption_date else None
                    ),
                    "days": (now - last_date).days if last_date else days,
                }
            )
        return items

    # ========== 画像分析 ==========

    async def get_industry_distribution(
        self, mine_user_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """获取行业分布

        以 Customer 为主表 LEFT JOIN CustomerProfile + IndustryType，
        确保所有未删除客户都被统计（无画像的客户归入"未分类"）。

        mine_user_id: 数据可见性约束（服务端强制）。
        """
        scope_conds = (
            [or_(Customer.manager_id == mine_user_id, Customer.sales_manager_id == mine_user_id)]
            if mine_user_id
            else []
        )
        stmt = (
            select(
                IndustryType.name,
                func.count(Customer.id).label("count"),
            )
            .select_from(Customer)
            .outerjoin(
                CustomerProfile,
                and_(
                    Customer.id == CustomerProfile.customer_id,
                    CustomerProfile.deleted_at.is_(None),
                ),
            )
            .outerjoin(
                IndustryType,
                and_(
                    CustomerProfile.industry_type_id == IndustryType.id,
                    IndustryType.deleted_at.is_(None),
                ),
            )
            .where(
                and_(
                    Customer.deleted_at.is_(None),
                    Customer.is_disabled.is_(False),
                )
            )
            .group_by(IndustryType.name)
            .order_by(func.count(Customer.id).desc())
        )
        if scope_conds:
            stmt = stmt.where(*scope_conds)

        result = (await self.db.execute(stmt)).all()
        total = sum(row.count for row in result)  # pyright: ignore[reportArgumentType, reportCallIssue]

        return [
            {
                "industry": row.name or "未分类",
                "count": row.count,
                "percentage": round(row.count / total * 100, 2) if total > 0 else 0,
            }
            for row in result
        ]

    async def get_scale_level_stats(
        self, mine_user_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """获取客户规模等级统计

        以 Customer 为主表 LEFT JOIN CustomerProfile，确保所有未删除客户都被统计。
        将非标准值（NULL 或不在 S/A/B/C/D/E 中的旧值）归类为"未分类"，
        并按 S→A→B→C→D→E→未分类 的固定顺序返回。

        mine_user_id: 数据可见性约束（服务端强制）。
        """
        valid_levels = ["S", "A", "B", "C", "D", "E"]
        scope_conds = (
            [or_(Customer.manager_id == mine_user_id, Customer.sales_manager_id == mine_user_id)]
            if mine_user_id
            else []
        )
        normalized_level = case(
            (CustomerProfile.scale_level.in_(valid_levels), CustomerProfile.scale_level),
            else_="未分类",
        ).label("scale_level")

        stmt = (
            select(
                normalized_level,
                func.count(Customer.id).label("count"),
            )
            .select_from(Customer)
            .outerjoin(
                CustomerProfile,
                and_(
                    Customer.id == CustomerProfile.customer_id,
                    CustomerProfile.deleted_at.is_(None),
                ),
            )
            .where(
                and_(
                    Customer.deleted_at.is_(None),
                    Customer.is_disabled.is_(False),
                )
            )
            .group_by(normalized_level)
        )
        if scope_conds:
            stmt = stmt.where(*scope_conds)

        result = (await self.db.execute(stmt)).all()
        total = sum(row.count for row in result)  # pyright: ignore[reportArgumentType, reportCallIssue]

        # 构建 level -> count 映射，按固定顺序输出
        count_map = {row.scale_level: row.count for row in result}
        ordered_levels = valid_levels + ["未分类"]

        return [
            {
                "scale_level": level,
                "count": count_map.get(level, 0),
                "percentage": round(count_map.get(level, 0) / total * 100, 2) if total > 0 else 0,
            }
            for level in ordered_levels
            if count_map.get(level, 0)
            > 0  # 隐藏 count=0 的分类  # pyright: ignore[reportOperatorIssue]
        ]

    async def get_consume_level_stats(
        self, mine_user_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """获取客户消费等级统计

        以 Customer 为主表 LEFT JOIN CustomerProfile，确保所有未删除客户都被统计。

        mine_user_id: 数据可见性约束（服务端强制）。
        """
        scope_conds = (
            [or_(Customer.manager_id == mine_user_id, Customer.sales_manager_id == mine_user_id)]
            if mine_user_id
            else []
        )
        stmt = (
            select(
                CustomerProfile.consume_level,
                func.count(Customer.id).label("count"),
            )
            .select_from(Customer)
            .outerjoin(
                CustomerProfile,
                and_(
                    Customer.id == CustomerProfile.customer_id,
                    CustomerProfile.deleted_at.is_(None),
                ),
            )
            .where(
                and_(
                    Customer.deleted_at.is_(None),
                    Customer.is_disabled.is_(False),
                )
            )
            .group_by(CustomerProfile.consume_level)
            .order_by(func.count(Customer.id).desc())
        )
        if scope_conds:
            stmt = stmt.where(*scope_conds)

        result = (await self.db.execute(stmt)).all()
        total = sum(row.count for row in result)  # pyright: ignore[reportArgumentType, reportCallIssue]

        return [
            {
                "consume_level": row.consume_level or "未分类",
                "count": row.count,
                "percentage": round(row.count / total * 100, 2) if total > 0 else 0,
            }
            for row in result
        ]

    async def get_real_estate_stats(self, mine_user_id: Optional[int] = None) -> Dict[str, Any]:
        """获取房产客户统计

        is_real_estate 是 Customer 表字段，无需 JOIN CustomerProfile。
        同时返回有画像的客户数，供前端计算"画像覆盖率"。

        mine_user_id: 数据可见性约束（服务端强制）。
        """
        scope_conds = (
            [or_(Customer.manager_id == mine_user_id, Customer.sales_manager_id == mine_user_id)]
            if mine_user_id
            else []
        )
        total_stmt = select(func.count(Customer.id)).where(
            and_(
                Customer.deleted_at.is_(None),
                Customer.is_disabled.is_(False),
            )
        )
        if scope_conds:
            total_stmt = total_stmt.where(*scope_conds)
        total = (await self.db.execute(total_stmt)).scalar() or 0

        # 房产客户数：直接查 Customer 表，不 JOIN Profile
        real_estate_stmt = select(func.count(Customer.id)).where(
            and_(
                Customer.deleted_at.is_(None),
                Customer.is_disabled.is_(False),
                Customer.is_real_estate.is_(True),
            ),
        )
        if scope_conds:
            real_estate_stmt = real_estate_stmt.where(*scope_conds)
        real_estate = (await self.db.execute(real_estate_stmt)).scalar() or 0

        # 有画像的客户数（用于画像覆盖率）
        profile_stmt = (
            select(func.count(CustomerProfile.id))
            .join(Customer, CustomerProfile.customer_id == Customer.id)
            .where(
                and_(
                    Customer.deleted_at.is_(None),
                    Customer.is_disabled.is_(False),
                    CustomerProfile.deleted_at.is_(None),
                )
            )
        )
        if scope_conds:
            profile_stmt = profile_stmt.where(*scope_conds)
        profile_count = (await self.db.execute(profile_stmt)).scalar() or 0

        return {
            "total_customers": total,
            "real_estate_customers": real_estate,
            "non_real_estate_customers": total - real_estate,
            "real_estate_percentage": round(real_estate / total * 100, 2) if total > 0 else 0,
            "profile_count": profile_count,
            "profile_coverage_rate": round(profile_count / total * 100, 2) if total > 0 else 0,
        }

    async def get_real_estate_industry_stats(
        self, mine_user_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """获取房产客户行业子分类统计

        以 Customer 为主表 LEFT JOIN CustomerProfile + IndustryType，
        确保所有房产客户都被统计（无画像的归入"未分类"）。

        mine_user_id: 数据可见性约束（服务端强制）。
        """
        scope_conds = (
            [or_(Customer.manager_id == mine_user_id, Customer.sales_manager_id == mine_user_id)]
            if mine_user_id
            else []
        )
        stmt = (
            select(
                IndustryType.name,
                func.count(Customer.id).label("count"),
            )
            .select_from(Customer)
            .outerjoin(
                CustomerProfile,
                and_(
                    Customer.id == CustomerProfile.customer_id,
                    CustomerProfile.deleted_at.is_(None),
                ),
            )
            .outerjoin(
                IndustryType,
                and_(
                    CustomerProfile.industry_type_id == IndustryType.id,
                    IndustryType.deleted_at.is_(None),
                ),
            )
            .where(
                and_(
                    Customer.deleted_at.is_(None),
                    Customer.is_disabled.is_(False),
                    Customer.is_real_estate.is_(True),
                )
            )
            .group_by(IndustryType.name)
            .order_by(func.count(Customer.id).desc())
        )
        if scope_conds:
            stmt = stmt.where(*scope_conds)

        result = (await self.db.execute(stmt)).all()
        total = sum(row.count for row in result)  # pyright: ignore[reportArgumentType, reportCallIssue]

        return [
            {
                "industry": row.name or "未分类",
                "count": row.count,
                "percentage": round(row.count / total * 100, 2) if total > 0 else 0,
            }
            for row in result
        ]

    # ========== 预测回款 ==========

    async def predict_monthly_payment(
        self,
        year: int,
        month: Optional[int] = None,
        customer_id: Optional[int] = None,
        keyword: Optional[str] = None,
        mine_user_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """预测月度回款

        基于客户该时段的实际消耗数据（DailyConsumption.total_cost）预测回款金额。
        month=None 表示全年汇总。

        以 DailyConsumption 为主表聚合（按 customer_id + device_type），
        再 LEFT JOIN PricingRule 获取计费类型，避免定价规则重复导致的笛卡尔积膨胀。

        Returns:
            预测明细列表，每条记录包含客户、设备类型、用量（订单数）、预测金额等信息。
        """
        # 确定查询的时间范围（转为 UTC datetime）
        from datetime import datetime as dt

        from ..utils.timezone import CST, UTC

        if month is not None:
            period_start = dt(year, month, 1, 0, 0, 0, tzinfo=CST).astimezone(UTC)
            last_day = monthrange(year, month)[1]
            period_end = dt(year, month, last_day, 23, 59, 59, tzinfo=CST).astimezone(UTC)
        else:
            period_start = dt(year, 1, 1, 0, 0, 0, tzinfo=CST).astimezone(UTC)
            period_end = dt(year, 12, 31, 23, 59, 59, tzinfo=CST).astimezone(UTC)

        # 以 DailyConsumption 为主表聚合消耗，再关联 Customer 和 PricingRule
        # 使用子查询先聚合消耗，避免 LEFT JOIN PricingRule 多行导致 SUM 翻倍
        usage_subq = (
            select(
                DailyConsumption.customer_id.label("customer_id"),
                DailyConsumption.device_type.label("device_type"),
                func.coalesce(func.sum(DailyConsumption.total_cost), 0).label("total_cost"),
                func.coalesce(func.sum(DailyConsumption.order_count), 0).label("total_orders"),
            )
            .where(
                DailyConsumption.consumption_date >= period_start,
                DailyConsumption.consumption_date <= period_end,
            )
            .group_by(DailyConsumption.customer_id, DailyConsumption.device_type)
            .subquery()
        )

        stmt = (
            select(
                Customer.id.label("customer_id"),
                Customer.name.label("customer_name"),
                Customer.company_id,
                usage_subq.c.device_type,
                usage_subq.c.total_cost,
                usage_subq.c.total_orders,
                func.max(PricingRule.pricing_type).label("pricing_type"),
            )
            .select_from(usage_subq)
            .join(Customer, usage_subq.c.customer_id == Customer.id)
            .outerjoin(
                PricingRule,
                and_(
                    Customer.id == PricingRule.customer_id,
                    usage_subq.c.device_type == PricingRule.device_type,
                    PricingRule.deleted_at.is_(None),
                    PricingRule.effective_date <= period_end,
                    or_(
                        PricingRule.expiry_date.is_(None),
                        PricingRule.expiry_date >= period_start,
                    ),
                ),
            )
            .where(Customer.deleted_at.is_(None))
            .group_by(
                Customer.id,
                Customer.name,
                Customer.company_id,
                usage_subq.c.device_type,
                usage_subq.c.total_cost,
                usage_subq.c.total_orders,
            )
        )

        if mine_user_id:
            stmt = stmt.where(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )

        if customer_id:
            stmt = stmt.where(Customer.id == customer_id)
        if keyword:
            stmt = stmt.where(Customer.name.ilike(f"%{keyword}%"))

        result = (await self.db.execute(stmt)).all()

        predictions = []
        for row in result:
            predicted_amount = float(row.total_cost or 0)
            if predicted_amount <= 0:
                continue

            predictions.append(
                {
                    "customer_id": row.customer_id,
                    "company_id": row.company_id,
                    "customer_name": row.customer_name,
                    "device_type": row.device_type,
                    "quantity": int(row.total_orders or 0),
                    "pricing_type": row.pricing_type or "unknown",
                    "predicted_amount": predicted_amount,
                }
            )

        # 按预测金额降序排列
        predictions.sort(key=lambda x: x["predicted_amount"], reverse=True)

        return predictions

    async def get_prediction_summary(
        self,
        year: int,
        month: Optional[int] = None,
        customer_id: Optional[int] = None,
        keyword: Optional[str] = None,
        mine_user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """获取预测回款汇总统计

        返回预测总额、已确认回款（已支付结算单）、待确认回款、完成率等。

        mine_user_id: 数据可见性约束（服务端强制）。
        """
        from calendar import monthrange

        predictions = await self.predict_monthly_payment(
            year, month, customer_id, keyword, mine_user_id=mine_user_id
        )

        total_predicted = sum(p["predicted_amount"] for p in predictions)
        predicted_customers = len({p["customer_id"] for p in predictions})

        # 查询已确认回款（已支付/已完成的结算单净额）
        if month is not None:
            period_start = date(year, month, 1)
            period_end = date(year, month, monthrange(year, month)[1])
        else:
            period_start = date(year, 1, 1)
            period_end = date(year, 12, 31)

        confirmed_stmt = (
            select(
                func.coalesce(func.sum(Invoice.total_amount - Invoice.discount_amount), 0).label(
                    "confirmed_amount"
                )
            )
            .join(Customer, Invoice.customer_id == Customer.id)
            .where(
                and_(
                    Invoice.period_start >= period_start,
                    Invoice.period_end <= period_end,
                    Invoice.status.in_(["completed"]),
                    Customer.deleted_at.is_(None),
                )
            )
        )
        if customer_id:
            confirmed_stmt = confirmed_stmt.where(Invoice.customer_id == customer_id)
        if keyword:
            confirmed_stmt = confirmed_stmt.where(Customer.name.ilike(f"%{keyword}%"))
        if mine_user_id:
            confirmed_stmt = confirmed_stmt.where(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )

        confirmed_amount = float((await self.db.execute(confirmed_stmt)).scalar() or 0)

        pending_amount = round(total_predicted - confirmed_amount, 2)
        completion_rate = (
            round(confirmed_amount / total_predicted * 100, 2) if total_predicted > 0 else 0
        )

        return {
            "total_predicted": round(total_predicted, 2),
            "confirmed_amount": round(confirmed_amount, 2),
            "pending_amount": pending_amount,
            "completion_rate": completion_rate,
            "predicted_customers": predicted_customers,
        }

    # ========== 预测消费（新引擎，替代 predict_monthly_payment） ==========

    async def forecast_consumption(
        self,
        year: int,
        month: Optional[int] = None,
        customer_id: Optional[int] = None,
        keyword: Optional[str] = None,
        device_type: Optional[str] = None,
        apply_to: str = "all",
        forecast_months: Optional[int] = None,
        forecast_until: Optional[str] = None,
        mine_user_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """预测消费：金额优先的月消费预测明细

        仅统计正式账号（与客户管理/余额页口径一致）。
        明细金额 = 所选月（未选=当前 CST 月）的整月预测：
        - 基准 = 最近 3 个完整月的客户×设备月金额（total_cost）3:2:1 加权平均；
          缺金额月（total_cost=0）用「单价参数 × order_count」补该月金额；
          窗口无该设备用量时回退自身近 12 月（补齐口径），仍无才 peers 冷启动；
        - 近 12 月窗口 ≥6 个有用量月时，按「该日历月用量×单价 / 窗口月均」季节因子调整
          （clamp 0.5~2，日历月键，单价在比值中约掉）；
        - 从无消费记录但有结算单的客户，用近 3 月结算净额加权平均兜底
          （device_type="结算"）；
        - 休眠客户保留明细行、预测金额 0；
        - 截断只作用于估算行：真实锚定行不削顶，纯估算/冷启动行按
          3×P95（同设备真实月金额）截断。

        forecast_months / forecast_until 只影响趋势接口，不影响明细行数。
        mine_user_id: 数据可见性约束（服务端强制）。
        """
        from ..utils.timezone import cst_today

        models = await self._build_forecast_models(
            customer_id=customer_id,
            keyword=keyword,
            device_type=device_type,
            mine_user_id=mine_user_id,
        )

        target_month = month if month is not None else cst_today().month
        forecasts = []
        for model in models:
            factor = model["seasonal"].get(target_month, 1.0)
            forecasts.append(
                {
                    "customer_id": model["customer_id"],
                    "company_id": model["company_id"],
                    "customer_name": model["customer_name"],
                    "device_type": model["device_type"],
                    "estimated_usage": model["estimated_usage"],
                    "unit_price": model["unit_price"],
                    "forecast_amount": round(model["base_amount"] * factor, 2),
                    "forecast_method": model["forecast_method"],
                    "is_active": model["is_active"],
                    "consume_level": model["consume_level"] or "",
                    "seasonal_factor": round(factor, 2),
                }
            )

        forecasts.sort(key=lambda x: x["forecast_amount"], reverse=True)
        return forecasts

    async def _build_forecast_models(
        self,
        customer_id: Optional[int] = None,
        keyword: Optional[str] = None,
        device_type: Optional[str] = None,
        mine_user_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """构建客户×设备预测模型（金额优先，缺金额月用单价补）

        - 宇宙：仅正式账号；结算兜底同样仅正式账号；
        - 基准 = 最近 3 个完整 CST 月的客户×设备月金额（total_cost，缺金额月用
          order_count×单价补）3:2:1 加权平均；
        - 季节：近 12 月窗口 ≥6 个有用量月时，生成「日历月用量×单价/窗口月均」因子（日历月键）；
        - 结算兜底：从无消费记录但有结算单的客户，用近 3 月结算净额加权平均；
        - 休眠客户保留模型（金额 0）；
        - 截断：真实锚定行不削顶；纯估算行与冷启动行按 3×P95（同设备真实月金额）
          截断，设备无真实月时回退 3×P95（同设备估算月金额）。
        """
        from calendar import monthrange
        from datetime import datetime as dt

        from dateutil.relativedelta import relativedelta

        from ..utils.timezone import CST, UTC

        unit_prices = await self.get_unit_prices()

        # 1. 锚点 = 最新完整 CST 月；消费表全空时回退上一完整月（结算兜底仍有窗口）
        anchor = await self._get_latest_usage_month()
        if not anchor:
            anchor = cst_today().replace(day=1) - relativedelta(months=1)

        # 2. 窗口 = anchor 及前 2 个完整月，CST 业务月边界
        first = anchor - relativedelta(months=2)
        window_start = dt(first.year, first.month, 1, tzinfo=CST).astimezone(UTC)
        last_day = monthrange(anchor.year, anchor.month)[1]
        window_end = dt(anchor.year, anchor.month, last_day, 23, 59, 59, tzinfo=CST).astimezone(UTC)

        # 3. 查询 A：客户×设备×CST 月的用量与金额聚合（月桶不依赖会话时区）
        cst_month = func.date_trunc(
            "month", DailyConsumption.consumption_date.op("AT TIME ZONE")("Asia/Shanghai")
        )
        usage_stmt = (
            select(
                DailyConsumption.customer_id,
                DailyConsumption.device_type,
                cst_month.label("month_start"),
                func.coalesce(func.sum(DailyConsumption.order_count), 0).label("orders"),
                func.coalesce(func.sum(DailyConsumption.total_cost), 0).label("cost"),
            )
            .where(
                DailyConsumption.consumption_date >= window_start,
                DailyConsumption.consumption_date <= window_end,
            )
            .group_by(DailyConsumption.customer_id, DailyConsumption.device_type, cst_month)
        )
        usage_rows = (await self.db.execute(usage_stmt)).all()

        # 4. 查询 C：近 12 个完整月的客户×设备×月用量（统一补齐口径）
        ly_first = anchor - relativedelta(months=11)
        ly_start = dt(ly_first.year, ly_first.month, 1, tzinfo=CST).astimezone(UTC)
        ly_stmt = (
            select(
                DailyConsumption.customer_id,
                DailyConsumption.device_type,
                cst_month.label("month_start"),
                func.coalesce(func.sum(DailyConsumption.order_count), 0).label("orders"),
            )
            .where(
                DailyConsumption.consumption_date >= ly_start,
                DailyConsumption.consumption_date <= window_end,
            )
            .group_by(DailyConsumption.customer_id, DailyConsumption.device_type, cst_month)
        )
        pair_12m: Dict[tuple, Dict[int, float]] = {}
        avail_by_cid: Dict[int, Dict[int, float]] = {}
        for row in (await self.db.execute(ly_stmt)).all():
            filled = int(row.orders or 0) * unit_prices.get(row.device_type, 10.0)
            if filled <= 0:
                continue
            cal = self._cst_date(row.month_start).month
            pair = (row.customer_id, row.device_type)
            bucket = pair_12m.setdefault(pair, {})
            bucket[cal] = bucket.get(cal, 0.0) + filled
            avail = avail_by_cid.setdefault(row.customer_id, {})
            avail[cal] = avail.get(cal, 0.0) + filled

        # 季节因子：日历月键；分子分母同口径补齐，单价约掉 → 纯用量季节性
        seasonal_by_cid: Dict[int, Dict[int, float]] = {}
        for cid, months in avail_by_cid.items():
            if len(months) < MIN_SEASONAL_MONTHS:
                continue
            avg = sum(months.values()) / len(months)
            seasonal_by_cid[cid] = {
                cal: min(2.0, max(0.5, amount / avg)) for cal, amount in months.items()
            }

        # 5. 查询 D：结算兜底（仅从无消费记录的客户，窗口内净额，按月摊薄）
        settle_buckets: Dict[int, Dict[int, float]] = {}
        settle_meta: Dict[int, Dict[str, Any]] = {}
        if not device_type:
            consumption_cids = select(DailyConsumption.customer_id).distinct()
            for settle_model in (Invoice, VrSettlement):
                stmt_d = (
                    select(
                        settle_model.customer_id,
                        Customer.name.label("customer_name"),
                        Customer.company_id,
                        settle_model.period_start,
                        settle_model.period_end,
                        (
                            settle_model.total_amount
                            - func.coalesce(settle_model.discount_amount, 0)
                        ).label("net"),
                    )
                    .join(Customer, settle_model.customer_id == Customer.id)
                    .where(
                        settle_model.customer_id.isnot(None),
                        settle_model.customer_id.notin_(consumption_cids),
                        settle_model.status.in_(["customer_confirmed", "completed"]),
                        settle_model.period_start >= window_start,
                        settle_model.period_start <= window_end,
                        Customer.deleted_at.is_(None),
                        Customer.account_type == "正式账号",
                    )
                )
                if customer_id:
                    stmt_d = stmt_d.where(settle_model.customer_id == customer_id)
                if keyword:
                    stmt_d = stmt_d.where(Customer.name.ilike(f"%{keyword}%"))
                if mine_user_id:
                    stmt_d = stmt_d.where(
                        or_(
                            Customer.manager_id == mine_user_id,
                            Customer.sales_manager_id == mine_user_id,
                        )
                    )
                for row in (await self.db.execute(stmt_d)).all():
                    net = float(row.net or 0)
                    if net <= 0:
                        continue
                    start_cst = self._cst_date(row.period_start)
                    end_cst = self._cst_date(row.period_end)
                    span = (
                        (end_cst.year * 12 + end_cst.month)
                        - (start_cst.year * 12 + start_cst.month)
                        + 1
                    )
                    idx = start_cst.year * 12 + start_cst.month - 1
                    bucket = settle_buckets.setdefault(row.customer_id, {})
                    bucket[idx] = bucket.get(idx, 0.0) + net / max(1, span)
                    settle_meta[row.customer_id] = {
                        "customer_name": row.customer_name,
                        "company_id": row.company_id,
                    }

        # 6. 查询 B：历史上有消费的客户×设备全集 + 画像 + 活跃标记
        #    驱动表取全时全集，休眠客户也能进明细；活跃 = 窗口内用量 > 0
        pairs_subq = (
            select(DailyConsumption.customer_id, DailyConsumption.device_type).distinct().subquery()
        )
        active_subq = (
            select(DailyConsumption.customer_id.label("active_cid"))
            .where(
                DailyConsumption.consumption_date >= window_start,
                DailyConsumption.consumption_date <= window_end,
            )
            .group_by(DailyConsumption.customer_id)
            .having(func.coalesce(func.sum(DailyConsumption.order_count), 0) > 0)
            .subquery()
        )
        profile_subq = (
            select(
                CustomerProfile.customer_id.label("profile_cid"),
                CustomerProfile.consume_level.label("consume_level"),
            )
            .where(CustomerProfile.customer_id.isnot(None))
            .subquery()
        )
        stmt = (
            select(
                Customer.id.label("customer_id"),
                Customer.name.label("customer_name"),
                Customer.company_id,
                pairs_subq.c.device_type,
                profile_subq.c.consume_level,
                active_subq.c.active_cid.isnot(None).label("is_active"),
            )
            .select_from(pairs_subq)
            .join(Customer, pairs_subq.c.customer_id == Customer.id)
            .outerjoin(profile_subq, pairs_subq.c.customer_id == profile_subq.c.profile_cid)
            .outerjoin(active_subq, pairs_subq.c.customer_id == active_subq.c.active_cid)
            .where(
                Customer.deleted_at.is_(None),
                # 与客户管理/余额页口径一致：仅正式账号
                Customer.account_type == "正式账号",
            )
        )

        if customer_id:
            stmt = stmt.where(Customer.id == customer_id)
        if keyword:
            stmt = stmt.where(Customer.name.ilike(f"%{keyword}%"))
        if device_type:
            stmt = stmt.where(pairs_subq.c.device_type == device_type)
        if mine_user_id:
            stmt = stmt.where(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )

        result = (await self.db.execute(stmt)).all()

        # 7. 组织月金额；真实月金额用于 cap 与冷启动均值，补齐月仅进客户自身基线
        level_by_cid = {row.customer_id: row.consume_level for row in result}
        usage: Dict[tuple, Dict[int, float]] = {}
        real_months: Dict[tuple, Dict[int, float]] = {}
        real_by_device: Dict[str, List[float]] = {}
        est_by_device: Dict[str, List[float]] = {}
        amounts_by_level: Dict[tuple, List[float]] = {}

        for row in usage_rows:
            dev_type = row.device_type
            price = unit_prices.get(dev_type, 10.0)
            cost = float(row.cost or 0)
            orders = int(row.orders or 0)
            amt = cost if cost > 0 else orders * price
            if amt <= 0:
                continue
            idx = self._month_idx(row.month_start)
            pair = (row.customer_id, dev_type)
            usage.setdefault(pair, {})[idx] = amt
            level = level_by_cid.get(row.customer_id)
            if cost > 0:
                real_months.setdefault(pair, {})[idx] = cost
                real_by_device.setdefault(dev_type, []).append(cost)
                if level:
                    amounts_by_level.setdefault((dev_type, level), []).append(cost)
            else:
                est_by_device.setdefault(dev_type, []).append(amt)

        # 离群上限用分位数而非中位数：重尾业务下中位数会削掉真实大客户
        cap_by_device = {
            dev: 3 * self._percentile(vals, 0.95) for dev, vals in real_by_device.items()
        }
        for dev, vals in est_by_device.items():
            cap_by_device.setdefault(dev, 3 * self._percentile(vals, 0.95))
        cold_level_avg = {key: sum(vals) / len(vals) for key, vals in amounts_by_level.items()}
        cold_device_avg = {dev: sum(vals) / len(vals) for dev, vals in real_by_device.items()}
        est_device_avg = {dev: sum(vals) / len(vals) for dev, vals in est_by_device.items()}

        # 8. 构建模型
        models: List[Dict[str, Any]] = []
        for row in result:
            dev_type = row.device_type
            consume_level = row.consume_level
            is_active = bool(row.is_active)
            unit_price = unit_prices.get(dev_type, 10.0)
            pair = (row.customer_id, dev_type)
            # 窗口无该设备用量时回退自身近 12 月（补齐口径），仍无才 peers 冷启动
            months = usage.get(pair) or pair_12m.get(pair, {})
            real_anchored = pair in real_months

            if not is_active:
                # 休眠客户：保留明细行，不产生预测金额
                base_amount, method = 0.0, "dormant"
            elif months:
                base_amount = self._weighted(months)
                if len(months) == 1:
                    method = "amount_hold" if real_anchored else "historical_hold"
                else:
                    method = "amount_average" if real_anchored else "moving_average"
            else:
                # 活跃但该设备窗口零用量：同类型+等级真实月均冷启动
                base_amount = (
                    cold_level_avg.get((dev_type, consume_level))
                    or cold_device_avg.get(dev_type)
                    or est_device_avg.get(dev_type, 0.0)
                )
                if base_amount <= 0:
                    continue
                method = "cold_start"

            # 截断只作用于估算值：真实历史金额是事实，不削顶
            cap = cap_by_device.get(dev_type)
            if is_active and not real_anchored and cap and base_amount > cap:
                base_amount = round(cap, 2)
                if method != "cold_start":
                    method = "trimmed"

            base_amount = round(base_amount, 2)
            models.append(
                {
                    "customer_id": row.customer_id,
                    "company_id": row.company_id,
                    "customer_name": row.customer_name,
                    "device_type": dev_type,
                    "consume_level": consume_level or "",
                    "is_active": is_active,
                    "base_amount": base_amount,
                    "estimated_usage": (
                        int(round(base_amount / unit_price)) if unit_price > 0 else 0
                    ),
                    "unit_price": unit_price,
                    "forecast_method": method,
                    "seasonal": seasonal_by_cid.get(row.customer_id, {}),
                }
            )

        # 9. 结算兜底模型
        for cid, bucket in settle_buckets.items():
            base_amount = self._weighted(bucket)
            if base_amount <= 0:
                continue
            meta = settle_meta.get(cid, {})
            models.append(
                {
                    "customer_id": cid,
                    "company_id": meta.get("company_id", ""),
                    "customer_name": meta.get("customer_name", ""),
                    "device_type": "结算",
                    "consume_level": "",
                    "is_active": True,
                    "base_amount": base_amount,
                    "estimated_usage": 0,
                    "unit_price": 0.0,
                    "forecast_method": "settlement_average",
                    "seasonal": {},
                }
            )

        return models

    @staticmethod
    def _month_idx(value: Any) -> int:
        """CST 月首（date 或 naive datetime）→ 连续月索引 y*12+m-1"""
        if isinstance(value, datetime):
            value = value.date()
        return value.year * 12 + value.month - 1

    @staticmethod
    def _cst_date(value: Any) -> date:
        """timestamptz/date → CST 业务日期"""
        from ..utils.timezone import CST

        if isinstance(value, datetime):
            if value.tzinfo is None:
                return value.date()
            return value.astimezone(CST).date()
        return value

    @staticmethod
    def _percentile(values: List[float], q: float) -> float:
        """线性插值分位数（q ∈ [0,1]）"""
        if not values:
            return 0.0
        ordered = sorted(values)
        k = (len(ordered) - 1) * q
        lo = int(k)
        hi = min(lo + 1, len(ordered) - 1)
        return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)

    @staticmethod
    def _weighted(months: Dict[int, float]) -> float:
        """月份降序 3:2:1 加权平均（最多取最近 3 个月）"""
        ranked = sorted(months.items(), reverse=True)[:3]
        weights = (3, 2, 1)[: len(ranked)]
        return round(sum(w * v for w, (_, v) in zip(weights, ranked)) / sum(weights), 2)

    async def get_forecast_summary(
        self,
        year: int,
        month: Optional[int] = None,
        customer_id: Optional[int] = None,
        keyword: Optional[str] = None,
        device_type: Optional[str] = None,
        apply_to: str = "all",
        forecast_months: Optional[int] = None,
        forecast_until: Optional[str] = None,
        mine_user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """获取消费预测汇总统计

        mine_user_id: 数据可见性约束（服务端强制）。
        """
        from calendar import monthrange

        forecasts = await self.forecast_consumption(
            year,
            month,
            customer_id,
            keyword,
            device_type,
            apply_to=apply_to,
            forecast_months=forecast_months,
            forecast_until=forecast_until,
            mine_user_id=mine_user_id,
        )

        # 活跃客户的总预测
        active_forecasts = [f for f in forecasts if f["is_active"]]
        total_forecast = sum(f["forecast_amount"] for f in active_forecasts)
        active_count = len({f["customer_id"] for f in active_forecasts})
        total_count = len({f["customer_id"] for f in forecasts})

        # 实盘月：选中月，或当前 CST 月（卡片「本月实盘」）
        from datetime import datetime as dt

        from dateutil.relativedelta import relativedelta

        from ..utils.timezone import CST, UTC, cst_today

        today = cst_today()
        target = date(year, month, 1) if month is not None else date(today.year, today.month, 1)

        async def month_actual(m: date) -> float:
            last_day = monthrange(m.year, m.month)[1]
            start = dt(m.year, m.month, 1, 0, 0, 0, tzinfo=CST).astimezone(UTC)
            end = dt(m.year, m.month, last_day, 23, 59, 59, tzinfo=CST).astimezone(UTC)
            stmt = (
                select(func.coalesce(func.sum(DailyConsumption.total_cost), 0))
                .join(Customer, DailyConsumption.customer_id == Customer.id)
                .where(
                    DailyConsumption.consumption_date >= start,
                    DailyConsumption.consumption_date <= end,
                    Customer.deleted_at.is_(None),
                )
            )
            if mine_user_id:
                stmt = stmt.where(
                    or_(
                        Customer.manager_id == mine_user_id,
                        Customer.sales_manager_id == mine_user_id,
                    )
                )
            if customer_id:
                stmt = stmt.where(DailyConsumption.customer_id == customer_id)
            if keyword:
                stmt = stmt.where(Customer.name.ilike(f"%{keyword}%"))
            if device_type:
                stmt = stmt.where(DailyConsumption.device_type == device_type)
            return float((await self.db.execute(stmt)).scalar() or 0)

        async def month_actuals(months: List[tuple]) -> Dict[tuple, float]:
            """多月实盘合计：一条 SQL 按月分桶，边界与 month_actual 同口径"""
            if not months:
                return {}
            first, last = min(months), max(months)
            start = dt(first[0], first[1], 1, 0, 0, 0, tzinfo=CST).astimezone(UTC)
            end = dt(
                last[0], last[1], monthrange(last[0], last[1])[1], 23, 59, 59, tzinfo=CST
            ).astimezone(UTC)
            cst_month = func.date_trunc(
                "month", DailyConsumption.consumption_date.op("AT TIME ZONE")("Asia/Shanghai")
            )
            year_expr = extract("year", cst_month)
            month_expr = extract("month", cst_month)
            stmt = (
                select(
                    year_expr.label("y"),
                    month_expr.label("m"),
                    func.coalesce(func.sum(DailyConsumption.total_cost), 0).label("amount"),
                )
                .join(Customer, DailyConsumption.customer_id == Customer.id)
                .where(
                    DailyConsumption.consumption_date >= start,
                    DailyConsumption.consumption_date <= end,
                    Customer.deleted_at.is_(None),
                )
                .group_by(year_expr, month_expr)
            )
            if mine_user_id:
                stmt = stmt.where(
                    or_(
                        Customer.manager_id == mine_user_id,
                        Customer.sales_manager_id == mine_user_id,
                    )
                )
            if customer_id:
                stmt = stmt.where(DailyConsumption.customer_id == customer_id)
            if keyword:
                stmt = stmt.where(Customer.name.ilike(f"%{keyword}%"))
            if device_type:
                stmt = stmt.where(DailyConsumption.device_type == device_type)
            rows = (await self.db.execute(stmt)).all()
            return {(int(r.y), int(r.m)): float(r.amount) for r in rows}

        actual_this_month = await month_actual(target)
        # 本月整月预测不得低于已发生额（仅当前 CST 月；选中历史月不地板）
        if target == date(today.year, today.month, 1):
            total_forecast = max(total_forecast, actual_this_month)
        last_actual = await month_actual(target - relativedelta(months=1))
        mom_change = (
            round((actual_this_month / last_actual - 1) * 100, 2)
            if actual_this_month > 0 and last_actual > 0
            else 0.0
        )

        # 全年合计 = 该年已发生消费 + 剩余月份预测，与 forecast-trend 同口径
        # （已结束月取实盘、当前 CST 月取 max(模型, 实盘)、未来月取模型）
        year_details = await self._forecast_month_details(
            [(year, m) for m in range(1, 13)],
            customer_id=customer_id,
            keyword=keyword,
            device_type=device_type,
            mine_user_id=mine_user_id,
        )
        cur = (today.year, today.month)
        past_actuals = await month_actuals([key for key in year_details if key < cur])
        current_actual = None
        if year == today.year:
            current_actual = (
                actual_this_month
                if target == date(today.year, today.month, 1)
                else await month_actual(date(today.year, today.month, 1))
            )
        year_forecast = 0.0
        for (y, m), item in year_details.items():
            if (y, m) < cur:
                year_forecast += past_actuals.get((y, m), 0.0)
                continue
            value = item["forecast"]
            if current_actual is not None and (y, m) == cur:
                value = max(value, current_actual)
            year_forecast += value

        # 置信度
        confidence = await self._calculate_confidence()

        return {
            "total_forecast": round(total_forecast, 2),
            "year_forecast": round(year_forecast, 2),
            "actual_this_month": round(actual_this_month, 2),
            "month_over_month_change": mom_change,
            "active_customer_count": active_count,
            "total_customer_count": total_count,
            "confidence": confidence,
        }

    async def get_forecast_trend(
        self,
        year: int,
        apply_to: str = "all",
        forecast_months: Optional[int] = None,
        forecast_until: Optional[str] = None,
        mine_user_id: Optional[int] = None,
        month: Optional[int] = None,
        customer_id: Optional[int] = None,
        keyword: Optional[str] = None,
        device_type: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """获取预测 vs 实际消费趋势

        Args:
            year: 目标年份
            apply_to: 'all' 返回全年 / 'future_only' 从当前月开始
            forecast_months: 预测月份数（从起始月开始）
            forecast_until: 截止月份 YYYY-MM
            mine_user_id: 数据可见性约束（服务端强制）
            month: 指定月份（1-12）；提供时只返回该月，忽略范围参数

        未来各月预测金额 = Σ(活跃客户基准月金额 × 该月同比季节因子)；
        实盘为已发生消费（total_cost）。
        """
        from calendar import monthrange
        from datetime import datetime as dt

        from ..utils.timezone import CST, UTC, cst_today

        # 按 CST 业务月计算范围（UTC 环境下 CST 次月前 8 小时会偏一个月）
        today = cst_today()
        cur = (today.year, today.month)

        if month is not None:
            # 图表跟随月份筛选：单月只看该月
            months = [(year, month)]
        else:
            # 起点：全年从 1 月；仅后续月份从当前月（跨年时该年从 1 月起）
            if apply_to == "future_only" and year == cur[0]:
                start = cur
            else:
                start = (year, 1)

            # 终点：forecast_until 精确指定；forecast_months 从当前月起算 N 个月（可跨年）；默认全年
            if forecast_until:
                try:
                    ey, em = map(int, forecast_until.split("-"))
                    end = (ey, em)
                except (ValueError, TypeError):
                    end = (year, 12)
            elif forecast_months and forecast_months > 0:
                idx = cur[0] * 12 + cur[1] - 1 + min(forecast_months, 24) - 1
                end = (idx // 12, idx % 12 + 1)
            else:
                end = (year, 12)

            if end < start:
                return []

            months = []
            idx = start[0] * 12 + start[1] - 1
            end_idx = end[0] * 12 + end[1] - 1
            while idx <= end_idx:
                months.append((idx // 12, idx % 12 + 1))
                idx += 1

        # 一次性计算未来各月预测总额与展示参数（口径与 forecast_consumption / summary 一致）
        month_details = await self._forecast_month_details(
            months,
            mine_user_id=mine_user_id,
            customer_id=customer_id,
            keyword=keyword,
            device_type=device_type,
        )

        trend = []
        for y, m in months:
            month_start = dt(y, m, 1, 0, 0, 0, tzinfo=CST).astimezone(UTC)
            last_day_m = monthrange(y, m)[1]
            month_end = dt(y, m, last_day_m, 23, 59, 59, tzinfo=CST).astimezone(UTC)

            # 实际消费
            actual_stmt = (
                select(func.coalesce(func.sum(DailyConsumption.total_cost), 0))
                .join(Customer, DailyConsumption.customer_id == Customer.id)
                .where(
                    DailyConsumption.consumption_date >= month_start,
                    DailyConsumption.consumption_date <= month_end,
                    Customer.deleted_at.is_(None),
                )
            )
            if mine_user_id:
                actual_stmt = actual_stmt.where(
                    or_(
                        Customer.manager_id == mine_user_id,
                        Customer.sales_manager_id == mine_user_id,
                    )
                )
            if customer_id:
                actual_stmt = actual_stmt.where(DailyConsumption.customer_id == customer_id)
            if keyword:
                actual_stmt = actual_stmt.where(Customer.name.ilike(f"%{keyword}%"))
            if device_type:
                actual_stmt = actual_stmt.where(DailyConsumption.device_type == device_type)
            actual = float((await self.db.execute(actual_stmt)).scalar() or 0)

            detail = month_details.get((y, m), {})
            if (y, m) < cur:
                # 已结束的自然月一律算实盘；无数据即 0，不把未来预测值画到过去月上
                is_actual = True
                forecast = actual
                detail = {}  # 已结束月不展示预测参数
                status = "past"
            else:
                # 当月为部分实盘（整月预测柱 + 累计实盘线），未来月纯预测
                is_actual = (y, m) == cur and actual > 0
                forecast = detail.get("forecast", 0.0)
                if (y, m) == cur:
                    # 与 summary 同规则：整月预测不得低于当月已发生额
                    forecast = max(forecast, actual)
                status = "current" if (y, m) == cur else "future"

            trend.append(
                {
                    "month": f"{y}-{m:02d}",
                    "actual": round(actual, 2) if actual > 0 else None,
                    "forecast": round(forecast, 2),
                    "is_actual": is_actual,
                    "month_status": status,
                    "base_total": detail.get("base_total"),
                    "season_factor": detail.get("season_factor"),
                    "active_customer_count": detail.get("active_customers"),
                }
            )

        return trend

    async def get_data_readiness(self) -> Dict[str, Any]:
        """获取数据就绪度信息（横幅+置信度用）"""
        # 查询有数据的最早和最晚月份
        stmt = select(
            func.min(DailyConsumption.consumption_date),
            func.max(DailyConsumption.consumption_date),
        )
        row = (await self.db.execute(stmt)).one()
        min_date, max_date = row[0], row[1]

        if not min_date or not max_date:
            return {
                "months_with_data": 0,
                "total_months_target": 12,
                "customer_coverage_pct": 0.0,
                "confidence": "low",
                "earliest_data_month": None,
                "latest_data_month": None,
            }

        # 客户总数
        total_customers = (
            await self.db.execute(
                select(func.count(Customer.id)).where(Customer.deleted_at.is_(None))
            )
        ).scalar() or 0

        # 有消费数据的客户数
        customers_with_data = (
            await self.db.execute(select(func.count(func.distinct(DailyConsumption.customer_id))))
        ).scalar() or 0

        # 有数据的月份数
        months_with_data = (
            await self.db.execute(
                select(
                    func.count(
                        func.distinct(
                            func.concat(
                                func.extract("year", DailyConsumption.consumption_date),
                                "-",
                                func.extract("month", DailyConsumption.consumption_date),
                            )
                        )
                    )
                )
            )
        ).scalar() or 0

        coverage_pct = (
            round(customers_with_data / total_customers * 100, 1) if total_customers > 0 else 0.0
        )
        confidence = "low"
        if months_with_data >= 12:
            confidence = "high"
        elif months_with_data >= 3:
            confidence = "medium"

        return {
            "months_with_data": months_with_data,
            "total_months_target": 12,
            "customer_coverage_pct": coverage_pct,
            "confidence": confidence,
            "earliest_data_month": str(min_date) if min_date else None,
            "latest_data_month": str(max_date) if max_date else None,
        }

    # ========== 预测消费辅助方法 ==========

    async def _get_latest_usage_month(self) -> Optional[date]:
        """获取有消费数据的最新完整 CST 月

        最新数据月若正是进行中的当前月，说明数据尚未同步完整：存在更早
        数据时回退到上一月作基线，避免把半月用量当作整月基线。
        （只有当月数据的新部署保留当月，置信度本来就是 low。）
        """
        stmt = select(func.max(DailyConsumption.consumption_date))
        max_date = (await self.db.execute(stmt)).scalar()
        if not max_date:
            return None

        from datetime import datetime as dt

        from dateutil.relativedelta import relativedelta

        from ..utils.timezone import CST, UTC, cst_today

        cst_max = max_date.astimezone(CST)
        anchor = date(cst_max.year, cst_max.month, 1)
        if anchor == cst_today().replace(day=1):
            month_start_utc = dt(anchor.year, anchor.month, 1, tzinfo=CST).astimezone(UTC)
            has_earlier = (
                await self.db.execute(
                    select(DailyConsumption.id)
                    .where(DailyConsumption.consumption_date < month_start_utc)
                    .limit(1)
                )
            ).first() is not None
            if has_earlier:
                anchor -= relativedelta(months=1)
        return anchor

    async def _calculate_confidence(self) -> str:
        """计算置信度（基于数据月份数）"""
        months = (
            await self.db.execute(
                select(
                    func.count(
                        func.distinct(
                            func.concat(
                                func.extract("year", DailyConsumption.consumption_date),
                                "-",
                                func.extract("month", DailyConsumption.consumption_date),
                            )
                        )
                    )
                )
            )
        ).scalar() or 0
        if months >= 12:
            return "high"
        if months >= 3:
            return "medium"
        return "low"

    async def _forecast_month_details(
        self,
        months: List[tuple],
        mine_user_id: Optional[int] = None,
        customer_id: Optional[int] = None,
        keyword: Optional[str] = None,
        device_type: Optional[str] = None,
    ) -> Dict[tuple, Dict[str, Any]]:
        """逐月预测明细：Σ(活跃客户基准 × 该月同比季节因子) 及展示参数

        season_factor 为按基准金额加权的平均季节因子（= 预测合计 ÷ 基准合计）。
        customer_id / keyword / device_type: 业务筛选，与 forecast_consumption 同口径。
        mine_user_id: 数据可见性约束（服务端强制）。
        """
        models = await self._build_forecast_models(
            customer_id=customer_id,
            keyword=keyword,
            device_type=device_type,
            mine_user_id=mine_user_id,
        )
        active_models = [m for m in models if m["is_active"]]
        base_total = round(sum(m["base_amount"] for m in active_models), 2)
        active_customers = len({m["customer_id"] for m in active_models})

        details: Dict[tuple, Dict[str, Any]] = {}
        for y, m in months:
            total = sum(
                model["base_amount"] * model["seasonal"].get(m, 1.0) for model in active_models
            )
            details[(y, m)] = {
                "forecast": round(total, 2),
                "base_total": base_total,
                "season_factor": round(total / base_total, 2) if base_total > 0 else None,
                "active_customers": active_customers,
            }
        return details

    async def _forecast_month_totals(
        self,
        months: List[tuple],
        mine_user_id: Optional[int] = None,
        customer_id: Optional[int] = None,
        keyword: Optional[str] = None,
        device_type: Optional[str] = None,
    ) -> Dict[tuple, float]:
        """逐月预测总额：Σ(活跃客户基准 × 该月同比季节因子)"""
        details = await self._forecast_month_details(
            months,
            mine_user_id=mine_user_id,
            customer_id=customer_id,
            keyword=keyword,
            device_type=device_type,
        )
        return {key: item["forecast"] for key, item in details.items()}

    async def _estimate_future_consumption(self, mine_user_id: Optional[int] = None) -> float:
        """估算当前 CST 月整月消费（活跃客户预测口径，与 summary 一致）

        mine_user_id: 数据可见性约束（服务端强制）。
        """
        today = cst_today()
        totals = await self._forecast_month_totals(
            [(today.year, today.month)], mine_user_id=mine_user_id
        )
        return totals[(today.year, today.month)]

    # ========== 单价配置 ==========

    async def get_unit_prices(self) -> Dict[str, float]:
        """获取单价配置：优先从配置表，无数据时回退到 config.py 默认值"""
        try:
            stmt = select(ForecastUnitPrice)
            result = (await self.db.execute(stmt)).scalars().all()
        except ProgrammingError as exc:
            # 表缺失（远程未跑迁移）时兜底，避免预测消费接口 500
            logger.warning("读取 forecast_unit_prices 表失败，回退默认单价: %s", exc)
            from ..config import get_settings

            return dict(get_settings().consumption_forecast_unit_prices)
        if result:
            return {row.device_type: float(row.unit_price) for row in result}
        from ..config import get_settings

        return dict(get_settings().consumption_forecast_unit_prices)

    async def update_unit_prices(self, prices: Dict[str, float]) -> None:
        """更新单价配置"""
        for device_type, unit_price in prices.items():
            stmt = select(ForecastUnitPrice).where(ForecastUnitPrice.device_type == device_type)
            existing = (await self.db.execute(stmt)).scalar_one_or_none()
            if existing:
                existing.unit_price = Decimal(str(unit_price))
            else:
                self.db.add(
                    ForecastUnitPrice(device_type=device_type, unit_price=Decimal(str(unit_price)))
                )

    async def get_prediction_trend(
        self, year: int, mine_user_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """获取全年 12 个月预测 vs 实际回款趋势

        每月返回预测金额（消耗总额）和实际回款（已支付结算单净额）。

        mine_user_id: 数据可见性约束（服务端强制）。
        """
        from calendar import monthrange

        scope_conds = (
            [or_(Customer.manager_id == mine_user_id, Customer.sales_manager_id == mine_user_id)]
            if mine_user_id
            else []
        )
        trend = []
        for m in range(1, 13):
            from datetime import datetime as dt

            from ..utils.timezone import CST, UTC

            month_start = dt(year, m, 1, 0, 0, 0, tzinfo=CST).astimezone(UTC)
            last_day_m = monthrange(year, m)[1]
            month_end = dt(year, m, last_day_m, 23, 59, 59, tzinfo=CST).astimezone(UTC)

            # 预测金额 = 当月消耗总额
            predicted_stmt = (
                select(func.coalesce(func.sum(DailyConsumption.total_cost), 0).label("predicted"))
                .join(Customer, DailyConsumption.customer_id == Customer.id)
                .where(
                    DailyConsumption.consumption_date >= month_start,
                    DailyConsumption.consumption_date <= month_end,
                    Customer.deleted_at.is_(None),
                )
            )
            if scope_conds:
                predicted_stmt = predicted_stmt.where(*scope_conds)
            predicted = float((await self.db.execute(predicted_stmt)).scalar() or 0)

            # 实际回款 = 当月已支付/已完成结算单净额
            actual_stmt = (
                select(
                    func.coalesce(
                        func.sum(Invoice.total_amount - Invoice.discount_amount), 0
                    ).label("actual")
                )
                .join(Customer, Invoice.customer_id == Customer.id)
                .where(
                    Invoice.period_start >= month_start,
                    Invoice.period_end <= month_end,
                    Invoice.status.in_(["completed"]),
                    Customer.deleted_at.is_(None),
                )
            )
            if scope_conds:
                actual_stmt = actual_stmt.where(*scope_conds)
            actual = float((await self.db.execute(actual_stmt)).scalar() or 0)

            trend.append(
                {
                    "month": f"{year}-{m:02d}",
                    "predicted": round(predicted, 2),
                    "actual": round(actual, 2),
                }
            )

        return trend

    # ========== 预测准确度追踪 ==========

    async def record_prediction_accuracy(self) -> Dict[str, Any]:
        """记录预测准确度（预测 vs 实际消费）

        每月结束后，用 AuditLog.extra_metadata 记录预测与实际的偏差，
        计算 MAPE 和偏差百分比。偏差 >30% 时返回告警标记。

        Returns:
            准确度记录 dict（含 mape, deviation_pct, alert 标记）
        """
        from calendar import monthrange

        # 取最新数据月作为实际数据
        latest = await self._get_latest_usage_month()
        if not latest:
            return {"recorded": False, "reason": "no_data"}

        # 预测值（活跃客户预测口径，与 summary 一致）
        forecast_total = await self._estimate_future_consumption()

        # 实际值（最新完整月的 total_cost，注意开发环境 total_cost 可能不可信）
        latest_start = date(latest.year, latest.month, 1)
        latest_end = date(latest.year, latest.month, monthrange(latest.year, latest.month)[1])
        actual_stmt = select(func.coalesce(func.sum(DailyConsumption.total_cost), 0)).where(
            DailyConsumption.consumption_date >= latest_start,
            DailyConsumption.consumption_date <= latest_end,
        )
        actual_total = float((await self.db.execute(actual_stmt)).scalar() or 0)

        if actual_total <= 0:
            return {"recorded": False, "reason": "no_actual_data"}

        # MAPE 和偏差
        mape = round(abs(forecast_total - actual_total) / actual_total * 100, 2)
        deviation_pct = round((forecast_total - actual_total) / actual_total * 100, 2)
        alert = deviation_pct > 30

        # 记录到审计日志
        log = AuditLog(
            user_id=None,
            action="forecast_accuracy",
            module="analytics",
            record_id=latest.year,
            record_type="monthly_forecast",
            changes=None,
            operation_type="standard",
            extra_metadata={
                "year": latest.year,
                "month": latest.month,
                "forecast_total": round(forecast_total, 2),
                "actual_total": round(actual_total, 2),
                "mape": mape,
                "deviation_pct": deviation_pct,
                "alert": alert,
            },
        )
        self.db.add(log)
        await self.db.flush()

        return {
            "recorded": True,
            "year": latest.year,
            "month": latest.month,
            "forecast_total": round(forecast_total, 2),
            "actual_total": round(actual_total, 2),
            "mape": mape,
            "deviation_pct": deviation_pct,
            "alert": alert,
        }

    # ========== 余额趋势 ==========

    async def get_balance_trend(self, customer_id: int, months: int = 6) -> List[Dict[str, Any]]:
        """获取客户余额趋势（按月聚合）"""
        from dateutil.relativedelta import relativedelta

        # 趋势窗口按 CST 业务日：窗口边界与 RechargeRecord.created_at
        # （timestamp without time zone，CST 墙钟）比较，datetime.utcnow() 在
        # UTC 16:00-24:00 会取到 CST 次日，窗口整体多一天。
        end_date = cst_today()
        start_date = end_date - relativedelta(months=months - 1)
        start_of_period = date(start_date.year, start_date.month, 1)

        # 获取当前余额
        current_balance = await self._get_current_balance(customer_id)
        if current_balance is None:
            return []

        # 查询趋势窗口内的充值记录（按月聚合）
        recharge_stmt = select(
            extract("year", RechargeRecord.recharge_date).label("year"),
            extract("month", RechargeRecord.recharge_date).label("month"),
            func.sum(RechargeRecord.real_amount).label("real_amount"),
            func.sum(RechargeRecord.bonus_amount).label("bonus_amount"),
        ).where(
            and_(
                RechargeRecord.customer_id == customer_id,
                # 已撤销（软删）充值不计入趋势，否则余额与趋势口径矛盾
                RechargeRecord.deleted_at.is_(None),
                RechargeRecord.recharge_date >= start_of_period,
                RechargeRecord.recharge_date <= end_date,
            )
        )
        recharge_stmt = recharge_stmt.group_by(
            extract("year", RechargeRecord.recharge_date),
            extract("month", RechargeRecord.recharge_date),
        )
        recharge_result = (await self.db.execute(recharge_stmt)).all()

        # 查询趋势窗口内的结算单（按月聚合）
        invoice_stmt = select(
            extract("year", Invoice.period_start).label("year"),
            extract("month", Invoice.period_start).label("month"),
            func.sum(Invoice.total_amount).label("total_amount"),
        ).where(
            and_(
                Invoice.customer_id == customer_id,
                Invoice.period_start >= start_of_period,
                Invoice.period_end <= end_date,
                Invoice.status != "cancelled",
            )
        )
        invoice_stmt = invoice_stmt.group_by(
            extract("year", Invoice.period_start),
            extract("month", Invoice.period_start),
        )
        invoice_result = (await self.db.execute(invoice_stmt)).all()

        # 构建月度查找字典
        recharge_by_month: Dict[str, Dict[str, float]] = {}
        for row in recharge_result:
            key = f"{int(row.year)}-{int(row.month):02d}"
            recharge_by_month[key] = {
                "real_amount": float(row.real_amount) if row.real_amount else 0.0,
                "bonus_amount": float(row.bonus_amount) if row.bonus_amount else 0.0,
            }

        invoice_by_month: Dict[str, float] = {}
        for row in invoice_result:
            key = f"{int(row.year)}-{int(row.month):02d}"
            invoice_by_month[key] = float(row.total_amount) if row.total_amount else 0.0

        # 计算趋势窗口开始前的历史累计充值和消耗
        historical_recharge_stmt = select(
            func.sum(RechargeRecord.real_amount).label("real_amount"),
            func.sum(RechargeRecord.bonus_amount).label("bonus_amount"),
        ).where(
            and_(
                RechargeRecord.customer_id == customer_id,
                # 已撤销（软删）充值不计入历史累计
                RechargeRecord.deleted_at.is_(None),
                RechargeRecord.recharge_date < start_of_period,
            )
        )
        await self.db.execute(historical_recharge_stmt)

        historical_invoice_stmt = select(func.sum(Invoice.total_amount)).where(
            and_(
                Invoice.customer_id == customer_id,
                Invoice.period_start < start_of_period,
                Invoice.status != "cancelled",
            )
        )
        await self.db.execute(historical_invoice_stmt)

        # 计算起始余额 = 当前余额 - 窗口内净变化
        window_recharge_real = sum(v["real_amount"] for v in recharge_by_month.values())
        window_recharge_bonus = sum(v["bonus_amount"] for v in recharge_by_month.values())
        window_invoice = sum(invoice_by_month.values())

        start_total = (
            current_balance["total_amount"]
            - (window_recharge_real + window_recharge_bonus)
            + window_invoice
        )
        start_real = current_balance["real_amount"] - window_recharge_real + window_invoice
        start_bonus = current_balance["bonus_amount"] - window_recharge_bonus

        # 逐月计算余额
        result = []
        running_total = start_total
        running_real = start_real
        running_bonus = start_bonus

        for i in range(months):
            month_date = start_date + relativedelta(months=i)
            month_key = f"{month_date.year}-{month_date.month:02d}"

            recharge = recharge_by_month.get(month_key, {"real_amount": 0.0, "bonus_amount": 0.0})
            invoice = invoice_by_month.get(month_key, 0.0)

            running_total += recharge["real_amount"] + recharge["bonus_amount"]
            running_total -= invoice
            running_real += recharge["real_amount"]
            running_real -= invoice
            running_bonus += recharge["bonus_amount"]

            result.append(
                {
                    "month": month_key,
                    "total_amount": round(running_total, 2),
                    "real_amount": round(running_real, 2),
                    "bonus_amount": round(running_bonus, 2),
                }
            )

        return result

    async def _get_current_balance(self, customer_id: int) -> Optional[Dict[str, float]]:
        """获取客户当前余额"""
        stmt = select(
            CustomerBalance.total_amount,
            CustomerBalance.real_amount,
            CustomerBalance.bonus_amount,
        ).where(
            and_(
                CustomerBalance.customer_id == customer_id,
                CustomerBalance.deleted_at.is_(None),
            )
        )
        result = (await self.db.execute(stmt)).first()
        if result is None or result.total_amount is None:
            return None
        return {
            "total_amount": float(result.total_amount),
            "real_amount": float(result.real_amount) if result.real_amount else 0.0,
            "bonus_amount": float(result.bonus_amount) if result.bonus_amount else 0.0,
        }

    # ========== 客户健康度评分 ==========

    async def get_customer_health_score(self, customer_id: int) -> Dict[str, Any]:
        """获取单个客户的健康度评分

        健康度 = 用量达标率 × 50% + 余额充足率 × 30% + 回款及时率 × 20%

        排除规则：不结算（is_settlement_enabled=False）、客户测试账号、内部账号
        不参与评估，返回 score=None、health_level="not_applicable"，前端展示「不参与评估」。

        Returns:
            {
                "score": float | None,    # 健康度总分 (0-100)；排除客户为 None
                "usage_rate": float | None,
                "balance_rate": float | None,
                "payment_rate": float | None,
                "health_level": str,      # healthy/normal/unhealthy/not_applicable
            }
        """
        from datetime import timedelta

        # 0. 查询客户信息；命中排除条件（不结算/客户测试账号/内部账号）直接返回，跳过评分计算
        customer_stmt = select(Customer).where(
            Customer.id == customer_id,
            Customer.deleted_at.is_(None),
        )
        customer_result = await self.db.execute(customer_stmt)
        customer = customer_result.scalars().first()
        if customer is None:
            # 路由层已有存在性校验（404）；服务层兜底，避免与「不参与评估」语义混淆
            raise ValueError(f"客户不存在或已删除: customer_id={customer_id}")
        if customer.is_settlement_enabled is False or customer.account_type in (
            "客户测试账号",
            "内部账号",
        ):
            return {
                "score": None,
                "usage_rate": None,
                "balance_rate": None,
                "payment_rate": None,
                "health_level": "not_applicable",
            }

        thirty_days_ago = datetime.utcnow() - timedelta(days=30)
        ninety_days_ago = datetime.utcnow() - timedelta(days=90)
        # 历史基线窗口下限：第 31~120 天（= 前 90 天，排除最近 30 天）
        one_twenty_days_ago = datetime.utcnow() - timedelta(days=120)

        # 1. 获取近30天实际用量
        usage_stmt = select(
            func.coalesce(func.sum(DailyConsumption.order_count), 0).label("total_quantity")
        ).where(
            and_(
                DailyConsumption.customer_id == customer_id,
                DailyConsumption.consumption_date >= thirty_days_ago.date(),
            )
        )
        usage_result = (await self.db.execute(usage_stmt)).first()
        actual_usage = float(usage_result.total_quantity or 0)  # pyright: ignore[reportOptionalMemberAccess]

        # 2. 获取预期用量（从定价规则取期望值，如果没有则用近30天日均 * 30）
        pricing_stmt = select(PricingRule).where(
            and_(
                PricingRule.customer_id == customer_id,
                PricingRule.effective_date <= datetime.utcnow().date(),
                or_(
                    PricingRule.expiry_date.is_(None),
                    PricingRule.expiry_date >= datetime.utcnow().date(),
                ),
            )
        )
        pricing_result = (await self.db.execute(pricing_stmt)).scalars().first()
        expected_usage = 0.0
        if pricing_result and pricing_result.tiers:
            # 从 tiers 中提取预期用量（如果有配置）
            # 历史脏数据可能无法归一化：该分支只影响预测展示，降级为「无阶梯配置」而非报错
            try:
                tiers = normalize_tiers(pricing_result.tiers) or []
            except TierFormatError as e:
                logger.warning("定价规则 tiers 形态非法，已忽略预期用量：%s", e)
                tiers = []
            if len(tiers) > 0:
                # 取最后一个 tier 的 max 作为预期用量参考
                last_tier = tiers[-1]
                last_max = last_tier.get("max")
                if last_max is not None:
                    expected_usage = float(last_max)
                else:
                    # 末档无上界（max=null，规范阶梯形态）：退用其入口边界 min 作为预期用量，
                    # 语义最接近旧实现读末档 threshold 的有限值，避免落入 usage_rate=100% 的回退
                    expected_usage = float(last_tier.get("min", 0))
        if expected_usage == 0:
            # 无有效阈值参照：无阶梯配置，或单档无上界且首档 min=0（模板推荐的统一定价形态）。
            # 此时改用「客户自身历史节奏」作预期——前 90 天的日均用量 × 30。
            #
            # 注意不要用「近 30 天日均 × 30」：actual_usage 本身就是近 30 天总量，那样算恰好等于
            # actual_usage，达标率恒为 100%（旧实现即 `expected_usage = actual_usage`，用量维度
            # 对平板定价客户完全失效，占健康度 50% 权重形同虚设）。
            # 基线窗口刻意排除最近 30 天：用量上升时达标率封顶 100%，用量下滑时才会低于 100%。
            baseline_stmt = select(
                func.coalesce(func.sum(DailyConsumption.order_count), 0).label("total_quantity"),
                func.min(DailyConsumption.consumption_date).label("earliest"),
            ).where(
                and_(
                    DailyConsumption.customer_id == customer_id,
                    DailyConsumption.consumption_date >= one_twenty_days_ago.date(),
                    DailyConsumption.consumption_date < thirty_days_ago.date(),
                )
            )
            baseline_result = (await self.db.execute(baseline_stmt)).first()
            baseline_total = float(
                baseline_result.total_quantity or 0  # pyright: ignore[reportOptionalMemberAccess]
            )
            earliest = baseline_result.earliest  # pyright: ignore[reportOptionalMemberAccess]
            if baseline_total > 0 and earliest:
                # 按窗口内实际覆盖天数折算日均，避免开户不足 90 天的客户被低估预期用量
                covered_days = min(90, (thirty_days_ago.date() - earliest).days + 1)
                expected_usage = baseline_total / covered_days * 30

        # 3. 获取当前余额
        balance_result = await self._get_current_balance(customer_id)
        current_balance = balance_result["total_amount"] if balance_result else 0.0

        # 4. 获取月均消耗（过去90天，基于 DailyConsumption）
        avg_consumption_stmt = select(
            func.avg(DailyConsumption.total_cost).label("avg_amount")
        ).where(
            and_(
                DailyConsumption.customer_id == customer_id,
                DailyConsumption.consumption_date >= ninety_days_ago.date(),
            )
        )
        avg_result = (await self.db.execute(avg_consumption_stmt)).first()
        monthly_avg = float(avg_result.avg_amount or 0)  # pyright: ignore[reportOptionalMemberAccess]

        # 5. 计算各项指标
        usage_rate = await self._calculate_usage_rate(actual_usage, expected_usage)
        balance_rate = await self._calculate_balance_rate(current_balance, monthly_avg)
        payment_rate = await self._calculate_payment_rate(customer_id)

        # 6. 综合评分
        score = round(usage_rate * 0.5 + balance_rate * 0.3 + payment_rate * 0.2, 2)

        # 7. 健康等级映射
        if score >= 80:
            health_level = "healthy"
        elif score >= 60:
            health_level = "normal"
        else:
            health_level = "unhealthy"

        return {
            "score": score,
            "usage_rate": round(usage_rate, 2),
            "balance_rate": round(balance_rate, 2),
            "payment_rate": round(payment_rate, 2),
            "health_level": health_level,
        }

    async def _calculate_usage_rate(self, actual_usage: float, expected_usage: float) -> float:
        """计算用量达标率

        用量达标率 = min(实际用量 / 预期用量，1.0) × 100
        """
        if expected_usage <= 0:
            return 0.0
        return min(actual_usage / expected_usage, 1.0) * 100

    async def _calculate_balance_rate(self, current_balance: float, monthly_avg: float) -> float:
        """计算余额充足率

        余额充足率 = min(当前余额 / 月均消耗，1.0) × 100
        """
        if monthly_avg <= 0:
            return 0.0
        return min(current_balance / monthly_avg, 1.0) * 100

    async def _calculate_payment_rate(self, customer_id: int) -> float:
        """计算回款及时率

        回款及时率 = 按时付款结算单数 / 总结算单数 × 100
        按时付款定义为：结算单状态为 paid 或 completed
        """
        # 总结算单数
        total_stmt = select(func.count(Invoice.id)).where(
            and_(
                Invoice.customer_id == customer_id,
                Invoice.status != "cancelled",
                Invoice.status != "draft",
            )
        )
        total_count = (await self.db.execute(total_stmt)).scalar() or 0

        if total_count == 0:
            return 0.0

        # 按时付款结算单数
        paid_stmt = select(func.count(Invoice.id)).where(
            and_(
                Invoice.customer_id == customer_id,
                Invoice.status.in_(["completed"]),
            )
        )
        paid_count = (await self.db.execute(paid_stmt)).scalar() or 0

        return paid_count / total_count * 100

    # ========== 首页仪表盘 ==========

    async def get_dashboard_stats(self, mine_user_id: Optional[int] = None) -> Dict[str, Any]:
        """获取仪表盘统计数据（修复笛卡尔积：拆分为 2 个独立查询）

        mine_user_id: 数据可见性约束（服务端强制），非空时仅统计该用户负责的客户。
        """
        today = datetime.utcnow()
        current_month_start = date(today.year, today.month, 1)
        current_month_end = date(today.year, today.month, monthrange(today.year, today.month)[1])

        # 数据可见性约束条件
        scope_conds = []
        if mine_user_id is not None:
            scope_conds.append(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )

        # 查询 1: 客户统计 + 余额（仅 JOIN 1:1 关系的 CustomerBalance，避免笛卡尔积）
        balance_stmt = (
            select(
                func.count(Customer.id).label("total_customers"),
                func.count(
                    case(
                        (Customer.is_key_customer, Customer.id),  # pyright: ignore[reportArgumentType]  # SQLAlchemy stub：case() 的 whens 元组
                    )
                ).label("key_customers"),
                func.sum(CustomerBalance.total_amount).label("total_balance"),
                func.sum(CustomerBalance.real_amount).label("real_balance"),
                func.sum(CustomerBalance.bonus_amount).label("bonus_balance"),
            )
            .select_from(Customer)
            .outerjoin(
                CustomerBalance,
                and_(
                    Customer.id == CustomerBalance.customer_id,
                    CustomerBalance.deleted_at.is_(None),
                ),
            )
            .where(Customer.deleted_at.is_(None))
        )
        if scope_conds:
            balance_stmt = balance_stmt.where(and_(*scope_conds))
        balance_result = (await self.db.execute(balance_stmt)).first()

        # 查询 2: 结算单统计（独立查询，不与 CustomerBalance JOIN）
        invoice_stmt = (
            select(
                func.count(
                    case(
                        (
                            and_(
                                Invoice.period_start >= current_month_start,
                                Invoice.period_end <= current_month_end,
                            ),
                            Invoice.id,
                        )
                    )
                ).label("month_invoice_count"),
                func.count(case((Invoice.status == "pending_customer", Invoice.id))).label(
                    "pending_confirmation"
                ),
                func.sum(
                    case(
                        (
                            and_(
                                Invoice.period_start >= current_month_start,
                                Invoice.period_end <= current_month_end,
                                Invoice.status != "cancelled",
                            ),
                            Invoice.total_amount,
                        )
                    )
                ).label("month_consumption"),
            )
            .select_from(Customer)
            .outerjoin(Invoice, Customer.id == Invoice.customer_id)
            .where(Customer.deleted_at.is_(None))
        )
        if scope_conds:
            invoice_stmt = invoice_stmt.where(and_(*scope_conds))
        invoice_result = (await self.db.execute(invoice_stmt)).first()

        # 查询 3: 低余额客户数（与余额预警 total_amount<1000 口径一致）
        low_balance_stmt = (
            select(func.count(Customer.id))
            .select_from(Customer)
            .join(
                CustomerBalance,
                and_(
                    Customer.id == CustomerBalance.customer_id,
                    CustomerBalance.deleted_at.is_(None),
                ),
            )
            .where(
                and_(
                    Customer.deleted_at.is_(None),
                    CustomerBalance.total_amount < 1000,
                )
            )
        )
        if scope_conds:
            low_balance_stmt = low_balance_stmt.where(and_(*scope_conds))
        low_balance_count = (await self.db.execute(low_balance_stmt)).scalar() or 0

        # 查询 4: 待回款金额/单数（与回款分析「应收净额 − 已回款」同口径：
        # 排除草稿/取消/已结清，保留审批确认链路中的未结单）
        outstanding_status = [
            "pending_ops",
            "pending_sales",
            "pending_discount_approval",
            "pending_customer",
            "customer_confirmed",
        ]
        outstanding_stmt = (
            select(
                func.count(Invoice.id).label("pending_payment_count"),
                func.sum(Invoice.total_amount - func.coalesce(Invoice.discount_amount, 0)).label(
                    "pending_payment_amount"
                ),
            )
            .select_from(Customer)
            .join(Invoice, Customer.id == Invoice.customer_id)
            .where(
                and_(
                    Customer.deleted_at.is_(None),
                    Invoice.status.in_(outstanding_status),
                )
            )
        )
        if scope_conds:
            outstanding_stmt = outstanding_stmt.where(and_(*scope_conds))
        outstanding_result = (await self.db.execute(outstanding_stmt)).first()
        pending_payment_count = outstanding_result.pending_payment_count or 0  # pyright: ignore[reportOptionalMemberAccess]
        pending_payment_amount = float(outstanding_result.pending_payment_amount or 0)  # pyright: ignore[reportOptionalMemberAccess]

        # 查询 5: 同步链路健康度（成功率/异常数/最近·下次同步）
        sync_stats = await self._get_sync_health_stats()

        # 查询 6: 环比基准（上月同期：上月末存量客户 / 上月结算消耗）
        prev_month_start = (
            date(today.year - 1, 12, 1)
            if today.month == 1
            else date(today.year, today.month - 1, 1)
        )
        prev_month_end = current_month_start - timedelta(days=1)

        prev_customer_stmt = select(func.count(Customer.id)).where(
            and_(
                Customer.deleted_at.is_(None),
                Customer.created_at < current_month_start,
            )
        )
        if scope_conds:
            prev_customer_stmt = prev_customer_stmt.where(and_(*scope_conds))
        prev_customer_count = (await self.db.execute(prev_customer_stmt)).scalar() or 0

        prev_consumption_stmt = (
            select(
                func.sum(
                    case(
                        (
                            and_(
                                Invoice.period_start >= prev_month_start,
                                Invoice.period_end <= prev_month_end,
                                Invoice.status != "cancelled",
                            ),
                            Invoice.total_amount,
                        )
                    )
                )
            )
            .select_from(Customer)
            .outerjoin(Invoice, Customer.id == Invoice.customer_id)
            .where(Customer.deleted_at.is_(None))
        )
        if scope_conds:
            prev_consumption_stmt = prev_consumption_stmt.where(and_(*scope_conds))
        prev_month_consumption = float((await self.db.execute(prev_consumption_stmt)).scalar() or 0)

        total_customers = int(balance_result.total_customers or 0)  # pyright: ignore[reportOptionalMemberAccess]
        month_consumption = float(invoice_result.month_consumption or 0)  # pyright: ignore[reportOptionalMemberAccess]
        total_customers_mom_pct = (
            round((total_customers - prev_customer_count) / prev_customer_count * 100, 1)
            if prev_customer_count > 0
            else None
        )
        month_consumption_mom_pct = (
            round((month_consumption - prev_month_consumption) / prev_month_consumption * 100, 1)
            if prev_month_consumption > 0
            else None
        )

        return {
            "total_customers": total_customers,
            "key_customers": balance_result.key_customers or 0,  # pyright: ignore[reportOptionalMemberAccess]
            "total_balance": float(balance_result.total_balance or 0),  # pyright: ignore[reportOptionalMemberAccess]
            "real_balance": float(balance_result.real_balance or 0),  # pyright: ignore[reportOptionalMemberAccess]
            "bonus_balance": float(balance_result.bonus_balance or 0),  # pyright: ignore[reportOptionalMemberAccess]
            "month_invoice_count": invoice_result.month_invoice_count or 0,  # pyright: ignore[reportOptionalMemberAccess]
            "pending_confirmation": invoice_result.pending_confirmation or 0,  # pyright: ignore[reportOptionalMemberAccess]
            "month_consumption": month_consumption,
            "low_balance_count": int(low_balance_count),
            "pending_payment_amount": pending_payment_amount,
            "pending_payment_count": pending_payment_count,
            "sync_success_rate": sync_stats.get("success_rate"),
            "abnormal_task_count": sync_stats.get("abnormal_count", 0),
            "last_sync_time": sync_stats.get("last_sync_time"),
            "next_sync_time": sync_stats.get("next_sync_time"),
            "total_customers_mom_pct": total_customers_mom_pct,
            "month_consumption_mom_pct": month_consumption_mom_pct,
        }

    async def _get_sync_health_stats(self) -> Dict[str, Any]:
        """聚合同步链路健康度（仅统计 consumption_sync 消费同步任务，与同步日志页 SyncTask 口径一致）

        SyncTaskLog.task_name='consumption_sync' 的 status 终值为 success/partial/failed
        （pending 为运行中，排除）；check_balance_warning/send_overdue_emails/
        generate_monthly_invoices 等业务检查任务不参与同步健康统计。
        executed_at 为固定宽度字符串（%Y-%m-%d %H:%M:%S）且统一写入**本地时间**
        （与 func.now()/排程 sync_time 同基准；historical utcnow 混用已修正），字符串比较安全。
        next_sync_time 由 SyncScheduleConfig(daily_sync) 排程推算，未启用返回 None。
        """
        # 最近 30 条已完成日志（按 id 倒序限制，避免全表扫描）。
        # 【口径】只统计 consumption_sync（消费数据同步），与同步日志页
        # 的 SyncTask 表口径一致；check_balance_warning/send_overdue_emails/
        # generate_monthly_invoices 是业务检查/通知任务，不入同步健康统计。
        # 成功率按【任务】级别聚合（status 终值为任务级健康判定）：
        # 不同任务写入的 success_count/failed_count/skipped_count 单位不一致
        # （consumption_sync=天数、check_balance_warning=客户数、email/invoice=条数），
        # 混合汇总无意义；partial 计为 0.5。
        sync_task_filter = SyncTaskLog.task_name == "consumption_sync"
        recent_subq = (
            select(SyncTaskLog.status)
            .where(
                sync_task_filter,
                SyncTaskLog.status.in_(["success", "partial", "failed"]),
            )
            .order_by(SyncTaskLog.id.desc())
            .limit(30)
            .subquery()
        )
        rate_row = (
            await self.db.execute(
                select(
                    func.coalesce(
                        func.sum(case((recent_subq.c.status == "success", 1), else_=0)), 0
                    ).label("success"),
                    func.coalesce(
                        func.sum(case((recent_subq.c.status == "partial", 1), else_=0)), 0
                    ).label("partial"),
                    func.coalesce(
                        func.sum(case((recent_subq.c.status == "failed", 1), else_=0)), 0
                    ).label("failed"),
                )
            )
        ).first()
        success_cnt = int(rate_row.success)  # pyright: ignore[reportOptionalMemberAccess]
        partial_cnt = int(rate_row.partial)  # pyright: ignore[reportOptionalMemberAccess]
        failed_cnt = int(rate_row.failed)  # pyright: ignore[reportOptionalMemberAccess]
        processed_total = success_cnt + partial_cnt + failed_cnt
        if processed_total > 0:
            success_rate = round((success_cnt + partial_cnt * 0.5) / processed_total, 4)
        else:
            success_rate = None

        # 近 7 天异常任务（partial/failed）
        # 基准取 CST 墙钟时刻：SyncTaskLog.executed_at 是 String 列，写入值为
        # 服务器本地（CST）时间，用 datetime.now() 在 UTC 环境下窗口边界偏移
        seven_days_ago_str = (cst_now() - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
        abnormal_count = (
            await self.db.execute(
                select(func.count(SyncTaskLog.id)).where(
                    sync_task_filter,
                    SyncTaskLog.status.in_(["partial", "failed"]),
                    SyncTaskLog.executed_at >= seven_days_ago_str,
                )
            )
        ).scalar() or 0

        # 最近同步时间（仅消费同步任务）
        last_sync_time = (
            await self.db.execute(
                select(func.max(SyncTaskLog.executed_at)).where(
                    sync_task_filter,
                    SyncTaskLog.status.in_(["success", "partial", "failed"]),
                )
            )
        ).scalar()

        # 下次同步时间（本地业务时间 HH:MM，与排程配置同语义）
        from ..models.sync_schedule import SyncScheduleConfig

        schedule = (
            await self.db.execute(
                select(SyncScheduleConfig).where(
                    SyncScheduleConfig.task_name == "daily_sync",
                    SyncScheduleConfig.enabled.is_(True),
                )
            )
        ).scalar_one_or_none()
        next_sync_time: Optional[str] = None
        if schedule is not None and schedule.sync_time:
            sync_time = schedule.sync_time
            # 当前时刻与 sync_time 均按 CST 墙钟比较（sync_time 是用户在
            # CST 语义下配置的 HH:MM），用 datetime.now() 在 UTC 环境下
            # 会整体偏移 8 小时
            now = cst_now()
            now_hm = now.strftime("%H:%M")
            day_offset = 0 if now_hm < sync_time else 1
            target = now + timedelta(days=day_offset)
            next_sync_time = f"{target.strftime('%Y-%m-%d')} {sync_time}"

        return {
            "success_rate": success_rate,
            "abnormal_count": int(abnormal_count),
            "last_sync_time": last_sync_time,
            "next_sync_time": next_sync_time,
        }

    async def get_dashboard_todos(
        self,
        mine_user_id: Optional[int] = None,
        include_ops_pending: bool = False,
        include_sales_pending: bool = False,
        include_vr_cs_pending: bool = False,
        include_vr_sales_pending: bool = False,
        include_vr_discount_pending: bool = False,
        current_user_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """聚合仪表盘待办（行动中心）

        全部按 mine_user_id scope 过滤；「待我处理结算单」仅在调用方持有对应
        审批权限时聚合（ops→pending_ops 第一步、sales→pending_sales 第二步）。

        VR 结算单待办：
        - 客服主管/减免节点按权限 + 数据范围聚合；
        - 销售节点只统计 current_user_id 作为客户当前销售经理的单据
          （身份校验在审批接口实时执行，变更销售经理后待办随之切换）。

        Returns:
            [{id, title, count, amount, urgency, priority, action_url, due}]
            （按 urgency 降序；due 当前无到期日概念，恒为 None）
        """
        from ..models.daily_consumption import DailyConsumption

        # 「本月」按 CST 业务月：datetime.now().date() 在 UTC 环境下会取到
        # CST 的次日，导致月初几天把上月数据算进本月
        today_date = cst_today()
        current_month_start = date(today_date.year, today_date.month, 1)
        next_month_start = (
            date(today_date.year + 1, 1, 1)
            if today_date.month == 12
            else date(today_date.year, today_date.month + 1, 1)
        )
        scope_conds = []
        if mine_user_id is not None:
            scope_conds.append(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )

        def _todo(
            item_id: str,
            title: str,
            count: int,
            urgency: int,
            action_url: str,
            amount: float = 0.0,
        ) -> Dict[str, Any]:
            priority = "high" if urgency >= 7 else ("medium" if urgency >= 5 else "low")
            return {
                "id": item_id,
                "title": title,
                "count": count,
                "amount": amount,
                "urgency": urgency,
                "priority": priority,
                "action_url": action_url,
                "due": None,
            }

        todos: List[Dict[str, Any]] = []

        # 1) 低余额客户（total_amount<1000，与余额预警口径一致）
        low_balance_stmt = (
            select(func.count(Customer.id))
            .select_from(Customer)
            .join(
                CustomerBalance,
                and_(
                    Customer.id == CustomerBalance.customer_id,
                    CustomerBalance.deleted_at.is_(None),
                ),
            )
            .where(
                and_(
                    Customer.deleted_at.is_(None),
                    CustomerBalance.total_amount < 1000,
                )
            )
        )
        if scope_conds:
            low_balance_stmt = low_balance_stmt.where(and_(*scope_conds))
        low_balance_count = (await self.db.execute(low_balance_stmt)).scalar() or 0
        todos.append(
            _todo(
                "low_balance",
                "低余额客户",
                int(low_balance_count),
                9,
                "/billing/balances?warning=1",
            )
        )

        # 2) 逾期结算单（结算周期已结束仍未结清） + 3) 临期回款（本月应收未结清）
        # 口径与回款分析一致：排除草稿/取消/已回款
        unsettled_status = [
            "pending_ops",
            "pending_sales",
            "pending_discount_approval",
            "pending_customer",
            "customer_confirmed",
        ]
        invoice_pending_filter = (
            Customer.deleted_at.is_(None),
            Invoice.status.in_(unsettled_status),
        )

        def _invoice_count_stmt(period_cond, amount_label: str) -> Any:
            stmt = (
                select(
                    func.count(Invoice.id).label("count"),
                    func.sum(
                        Invoice.total_amount - func.coalesce(Invoice.discount_amount, 0)
                    ).label(amount_label),
                )
                .select_from(Customer)
                .join(Invoice, Customer.id == Invoice.customer_id)
                .where(and_(*invoice_pending_filter, period_cond))
            )
            if scope_conds:
                stmt = stmt.where(and_(*scope_conds))
            return stmt

        overdue_row = (
            await self.db.execute(
                _invoice_count_stmt(Invoice.period_end < current_month_start, "amount")
            )
        ).first()
        overdue_count = int(overdue_row.count or 0)  # pyright: ignore[reportOptionalMemberAccess, reportArgumentType]
        overdue_amount = float(overdue_row.amount or 0)  # pyright: ignore[reportOptionalMemberAccess]
        todos.append(
            _todo(
                "overdue_invoices",
                "逾期结算单",
                overdue_count,
                8,
                "/billing/invoices?status=overdue",
                amount=overdue_amount,
            )
        )

        due_soon_row = (
            await self.db.execute(
                _invoice_count_stmt(
                    and_(
                        Invoice.period_end >= current_month_start,
                        Invoice.period_end < next_month_start,
                    ),
                    "amount",
                )
            )
        ).first()
        due_soon_count = int(due_soon_row.count or 0)  # pyright: ignore[reportOptionalMemberAccess, reportArgumentType]
        todos.append(
            _todo("due_soon", "临期回款", due_soon_count, 6, "/billing/invoices?status=pending")
        )

        # 4) 流失风险客户（曾有消耗但近 90 天无消耗，与 get_inactive_customers 同口径）
        cutoff_date = (datetime.utcnow() - timedelta(days=90)).date()
        last_usage_subq = (
            select(DailyConsumption.customer_id.label("customer_id"))
            .where(
                DailyConsumption.deleted_at.is_(None),
                DailyConsumption.consumption_date < cutoff_date,
            )
            .group_by(DailyConsumption.customer_id)
            .subquery()
        )
        # 全部客户 LEFT JOIN 近 90 天无消耗 → 排除存在近期消耗的客户
        recent_usage_ids = (
            select(func.distinct(DailyConsumption.customer_id).label("customer_id"))
            .where(
                DailyConsumption.consumption_date >= cutoff_date,
                DailyConsumption.deleted_at.is_(None),
            )
            .subquery()
        )
        churn_stmt = (
            select(func.count(Customer.id))
            .join(last_usage_subq, Customer.id == last_usage_subq.c.customer_id)
            .outerjoin(recent_usage_ids, Customer.id == recent_usage_ids.c.customer_id)
            .where(
                and_(
                    Customer.deleted_at.is_(None),
                    recent_usage_ids.c.customer_id.is_(None),
                )
            )
        )
        if scope_conds:
            churn_stmt = churn_stmt.where(and_(*scope_conds))
        churn_count = (await self.db.execute(churn_stmt)).scalar() or 0
        todos.append(
            _todo("churn_risk", "流失风险客户", int(churn_count), 5, "/analytics/health?tab=churn")
        )

        # 5) 待我处理结算单（按权限聚合）
        if include_ops_pending:
            ops_stmt = (
                select(func.count(Invoice.id))
                .select_from(Customer)
                .join(Invoice, Customer.id == Invoice.customer_id)
                .where(
                    Customer.deleted_at.is_(None),
                    Invoice.status == "pending_ops",
                )
            )
            if scope_conds:
                ops_stmt = ops_stmt.where(and_(*scope_conds))
            ops_count = (await self.db.execute(ops_stmt)).scalar() or 0
            todos.append(
                _todo(
                    "pending_ops",
                    "待运营确认",
                    int(ops_count),
                    7,
                    "/billing/invoices?status=pending_ops",
                )
            )
        if include_sales_pending:
            sales_stmt = (
                select(func.count(Invoice.id))
                .select_from(Customer)
                .join(Invoice, Customer.id == Invoice.customer_id)
                .where(
                    Customer.deleted_at.is_(None),
                    Invoice.status == "pending_sales",
                )
            )
            if scope_conds:
                sales_stmt = sales_stmt.where(and_(*scope_conds))
            sales_count = (await self.db.execute(sales_stmt)).scalar() or 0
            todos.append(
                _todo(
                    "pending_sales",
                    "待销售审批",
                    int(sales_count),
                    7,
                    "/billing/invoices?status=pending_sales",
                )
            )

        # 6) VR 结算单待办：按当前节点 + 身份/权限聚合
        from ..models.vr_settlement import VrSettlement

        if include_vr_cs_pending:
            vr_cs_stmt = (
                select(func.count(VrSettlement.id))
                .select_from(Customer)
                .join(VrSettlement, Customer.id == VrSettlement.customer_id)
                .where(
                    Customer.deleted_at.is_(None),
                    VrSettlement.deleted_at.is_(None),
                    VrSettlement.status == "pending_cs_supervisor",
                )
            )
            if scope_conds:
                vr_cs_stmt = vr_cs_stmt.where(and_(*scope_conds))
            vr_cs_count = (await self.db.execute(vr_cs_stmt)).scalar() or 0
            todos.append(
                _todo(
                    "vr_pending_cs",
                    "待客服主管审批(VR)",
                    int(vr_cs_count),
                    7,
                    "/billing/vr-settlements?status=pending_cs_supervisor",
                )
            )

        if include_vr_sales_pending and current_user_id is not None:
            # 销售节点身份校验 = 客户当前 sales_manager_id：变更后待办随之切换
            vr_sales_stmt = (
                select(func.count(VrSettlement.id))
                .select_from(Customer)
                .join(VrSettlement, Customer.id == VrSettlement.customer_id)
                .where(
                    Customer.deleted_at.is_(None),
                    VrSettlement.deleted_at.is_(None),
                    VrSettlement.status == "pending_sales",
                    Customer.sales_manager_id == current_user_id,
                )
            )
            vr_sales_count = (await self.db.execute(vr_sales_stmt)).scalar() or 0
            todos.append(
                _todo(
                    "vr_pending_sales",
                    "待销售审批(VR)",
                    int(vr_sales_count),
                    7,
                    "/billing/vr-settlements?status=pending_sales",
                )
            )

        if include_vr_discount_pending:
            vr_discount_stmt = (
                select(func.count(VrSettlement.id))
                .select_from(Customer)
                .join(VrSettlement, Customer.id == VrSettlement.customer_id)
                .where(
                    Customer.deleted_at.is_(None),
                    VrSettlement.deleted_at.is_(None),
                    VrSettlement.status == "pending_discount_approval",
                )
            )
            if scope_conds:
                vr_discount_stmt = vr_discount_stmt.where(and_(*scope_conds))
            vr_discount_count = (await self.db.execute(vr_discount_stmt)).scalar() or 0
            todos.append(
                _todo(
                    "vr_pending_discount",
                    "待减免审批(VR)",
                    int(vr_discount_count),
                    7,
                    "/billing/vr-settlements?status=pending_discount_approval",
                )
            )

        todos.sort(key=lambda t: t["urgency"], reverse=True)
        return todos

    async def get_consumption_trend_daily(
        self, start_date: datetime, end_date: datetime, mine_user_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """获取仪表盘消耗趋势（基于每日消耗数据，按月聚合）

        与 get_consumption_trend（Invoice 维度）不同，本方法基于 DailyConsumption，
        反映真实消耗流水，供运营工作台「经营趋势」图表使用。

        mine_user_id: 数据可见性约束（服务端强制），非空时仅统计该用户负责的客户。
        """
        from ..models.daily_consumption import DailyConsumption

        stmt = select(
            extract("year", DailyConsumption.consumption_date).label("year"),
            extract("month", DailyConsumption.consumption_date).label("month"),
            func.sum(DailyConsumption.total_cost).label("total_amount"),
        ).where(
            and_(
                DailyConsumption.consumption_date >= start_date,
                DailyConsumption.consumption_date <= end_date,
                DailyConsumption.deleted_at.is_(None),
            )
        )
        if mine_user_id is not None:
            stmt = stmt.join(Customer, Customer.id == DailyConsumption.customer_id).where(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )
        stmt = stmt.group_by(
            extract("year", DailyConsumption.consumption_date),
            extract("month", DailyConsumption.consumption_date),
        ).order_by(
            extract("year", DailyConsumption.consumption_date),
            extract("month", DailyConsumption.consumption_date),
        )

        result = (await self.db.execute(stmt)).all()
        return [
            {
                "period": f"{int(row.year)}-{int(row.month):02d}",
                "total_amount": float(row.total_amount or 0),
            }
            for row in result
        ]

    async def get_customer_count_trend(
        self, start_date: datetime, end_date: datetime, mine_user_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """获取仪表盘客户数趋势（按月统计当月有消耗的去重客户数）

        mine_user_id: 数据可见性约束（服务端强制），非空时仅统计该用户负责的客户。
        """
        from ..models.daily_consumption import DailyConsumption

        stmt = select(
            extract("year", DailyConsumption.consumption_date).label("year"),
            extract("month", DailyConsumption.consumption_date).label("month"),
            func.count(func.distinct(DailyConsumption.customer_id)).label("customer_count"),
        ).where(
            and_(
                DailyConsumption.consumption_date >= start_date,
                DailyConsumption.consumption_date <= end_date,
                DailyConsumption.deleted_at.is_(None),
            )
        )
        if mine_user_id is not None:
            stmt = stmt.join(Customer, Customer.id == DailyConsumption.customer_id).where(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )
        stmt = stmt.group_by(
            extract("year", DailyConsumption.consumption_date),
            extract("month", DailyConsumption.consumption_date),
        ).order_by(
            extract("year", DailyConsumption.consumption_date),
            extract("month", DailyConsumption.consumption_date),
        )

        result = (await self.db.execute(stmt)).all()
        return [
            {
                "period": f"{int(row.year)}-{int(row.month):02d}",
                "customer_count": int(row.customer_count or 0),
            }
            for row in result
        ]

    async def get_risk_customers(
        self, limit: int = 20, mine_user_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """获取风险客户列表（余额覆盖不足 + 流失风险）

        余额风险：近 90 天有消耗记录，但余额缺失或不足 1000 元
        流失风险：曾有消耗但最近 90 天无消耗

        mine_user_id: 数据可见性约束（服务端强制）。
        """
        from datetime import timedelta

        from ..models.daily_consumption import DailyConsumption

        now = datetime.utcnow()
        ninety_days_ago = now - timedelta(days=90)

        # 近 90 天有消耗的客户
        active_ids_stmt = (
            select(DailyConsumption.customer_id.label("customer_id"))
            .where(
                and_(
                    DailyConsumption.consumption_date >= ninety_days_ago,
                    DailyConsumption.deleted_at.is_(None),
                )
            )
            .distinct()
            .subquery()
        )

        # 余额信息（LEFT JOIN 保留无余额记录客户）
        # 余额风险判定下沉 SQL：余额缺失（无余额记录）优先，其次余额不足（<1000 元）
        remaining_expr = func.coalesce(CustomerBalance.real_amount, 0) + func.coalesce(
            CustomerBalance.bonus_amount, 0
        )
        balance_missing = and_(
            CustomerBalance.real_amount.is_(None),
            CustomerBalance.bonus_amount.is_(None),
        )
        risk_score = case((balance_missing, 50), else_=30)
        stmt = (
            select(
                Customer.id,
                Customer.name,
                Customer.manager_id,
                User.real_name.label("manager_name"),
                CustomerBalance.real_amount,
                CustomerBalance.bonus_amount,
                risk_score.label("risk_score"),
            )
            .join(active_ids_stmt, Customer.id == active_ids_stmt.c.customer_id)
            .outerjoin(User, Customer.manager_id == User.id)
            .outerjoin(
                CustomerBalance,
                and_(
                    CustomerBalance.customer_id == Customer.id,
                    CustomerBalance.deleted_at.is_(None),
                ),
            )
            .where(
                and_(
                    Customer.deleted_at.is_(None),
                    or_(balance_missing, remaining_expr < 1000),
                )
            )
            .order_by(risk_score.desc(), Customer.id)
            .limit(limit)
        )
        if mine_user_id:
            stmt = stmt.where(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )
        result = (await self.db.execute(stmt)).all()

        customers: List[Dict[str, Any]] = []
        for row in result:
            has_balance = row.real_amount is not None or row.bonus_amount is not None
            remaining = float(row.real_amount or 0) + float(row.bonus_amount or 0)
            if not has_balance:
                risk_type, score = "余额缺失", 50
            elif remaining < 1000:
                risk_type, score = "余额不足", 30
            else:
                continue  # 余额充足（防御：SQL 已过滤）
            customers.append(
                {
                    "customer_id": row.id,
                    "customer_name": row.name,
                    "score": score,
                    "risk_type": risk_type,
                    "manager_name": row.manager_name or "未分配",
                }
            )

        # 补充流失风险客户（曾有消耗但近 90 天无消耗）
        if len(customers) < limit:
            inactive = await self.get_inactive_customers(
                days=90, limit=limit - len(customers), mine_user_id=mine_user_id
            )
            existing_ids = {c["customer_id"] for c in customers}
            for ic in inactive:
                if ic["customer_id"] in existing_ids:
                    continue
                existing_ids.add(ic["customer_id"])
                customers.append(
                    {
                        "customer_id": ic["customer_id"],
                        "customer_name": ic["customer_name"],
                        "score": 40,
                        "risk_type": "流失风险",
                        "manager_name": ic.get("manager_name", "未分配"),
                    }
                )
                if len(customers) >= limit:
                    break

        return customers
