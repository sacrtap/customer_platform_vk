"""结算与余额管理服务"""

import logging
import random
import string
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from ..models.billing import (
    ConsumptionRecord,
    CustomerBalance,
    Invoice,
    InvoiceDiscountHistory,
    InvoiceItem,
    PackagePlan,
    PricingRule,
    RechargeRecord,
)
from ..models.customers import Customer, CustomerProfile
from ..models.daily_consumption import DailyConsumption
from ..models.industry_type import IndustryType
from ..repository import (
    BalanceRepository,
    BalanceRepositoryProtocol,
    InvoiceRepositoryProtocol,
    PricingRepositoryProtocol,
)
from ..utils.audit_helpers import create_audit_entry
from ..utils.tiers import normalize_tiers, validate_tiers_or_raise
from ..utils.timezone import (
    CST,
    cst_now,
    cst_today,
    local_date_to_utc_end,
    local_date_to_utc_start,
)

logger = logging.getLogger(__name__)

# 死锁重试耗尽后的对外提示：调用方将 OperationalError 降级为该业务错误码，
# 避免数据库异常穿透成 500，同时让前端能提示用户稍后重试
_DB_BUSY_MESSAGE = "数据库繁忙，请稍后重试"

# NUMERIC(12,2) 可表示的最大值：充值/余额的入账上限
NUMERIC_12_2_MAX = Decimal("9999999999.99")


def _month_utc_bounds(month_start: date) -> tuple[datetime, datetime]:
    """CST 自然月 → [月初, 次月初) 的 aware UTC 边界。

    Invoice.period_start / period_end 以 aware UTC 存储（写入经
    local_date_range_to_utc），所以月份筛选必须同样按 CST 换算后再比较；
    直接拿 date 与 timestamptz 比较会按 PG 会话时区解释，边界偏移 8 小时。

    month_start 必须是某月 1 日（调用方由 YYYY-MM 解析得出）。
    """
    first = month_start.replace(day=1)
    next_first = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    return (
        local_date_to_utc_start(first.isoformat()),
        local_date_to_utc_start(next_first.isoformat()),
    )


class RechargeRevokeError(Exception):
    """充值撤销的业务拒绝，携带对外 HTTP 状态码

    `403`：无权限或资金已消耗且非超管；`409`：余额不足且未确认强制撤销。
    """

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def serialize_balance(balance: Any) -> Dict[str, str]:
    """余额快照序列化（金额统一两位小数字符串）"""
    real = Decimal(balance.real_amount or 0)
    bonus = Decimal(balance.bonus_amount or 0)
    total = balance.total_amount if balance.total_amount is not None else real + bonus
    return {
        "real_amount": f"{real:.2f}",
        "bonus_amount": f"{bonus:.2f}",
        "total_amount": f"{Decimal(total or 0):.2f}",
    }


# 减免可编辑状态：设置/修改/移除共用同一窗口，避免前端按钮与后端拒绝口径漂移。
# pending_discount_approval 属「重新申请/撤回申请」窗口；客户确认后锁定。
_INVOICE_DISCOUNT_EDITABLE_STATUSES = (
    "draft",
    "pending_ops",
    "pending_sales",
    "pending_discount_approval",
)

# 回退目标映射：当前节点 → 上一步。pending_discount_approval 的回退由既有
# reject_discount 承担（其退回点即上一步，理由必填）；pending_customer 及以后不回退。
_INVOICE_ROLLBACK_TARGETS = {
    "pending_ops": "draft",
    "pending_sales": "pending_ops",
}


def _invoice_item_pricing_type(item: InvoiceItem) -> Optional[str]:
    """明细的计费类型：冻结快照优先，历史行回退规则当前值"""
    if item.pricing_type:
        return item.pricing_type
    rule = item.pricing_rule
    return rule.pricing_type if rule is not None else None


def _invoice_item_amount(item: InvoiceItem) -> Decimal:
    """明细小计：冻结 subtotal 优先，历史行（F3 迁移前）回退 quantity × unit_price"""
    if item.subtotal is not None:
        return Decimal(item.subtotal)
    return Decimal(item.quantity) * Decimal(item.unit_price)


def _compute_deductible_amount(invoice: Invoice) -> Tuple[Decimal, Decimal]:
    """计算客户确认时应从余额扣减的金额（B 口径：包年明细不扣余额）

    - 包年明细（pricing_type == "package"）只作应收凭据，不扣余额
    - 减免只冲抵应扣段：应扣 = max(0, 非包年明细合计 - discount_amount)
      （discount_amount 为负即加价，全额计入应扣段）
    - 无明细（Excel 导入单只建单头/历史异常单）：回退整单口径
      total_amount - discount_amount，保持既有行为
    - 结算账户代扣只影响扣谁的余额，不影响金额口径

    Returns:
        (应扣金额, 不扣余额的包年段金额)
    """
    total_amount = Decimal(invoice.total_amount or 0)
    discount_amount = Decimal(invoice.discount_amount or 0)

    items = list(invoice.items or [])
    if not items:
        return max(Decimal(0), total_amount - discount_amount), Decimal(0)

    package_amount = Decimal(0)
    deductible_base = Decimal(0)
    for item in items:
        amount = _invoice_item_amount(item)
        if _invoice_item_pricing_type(item) == "package":
            package_amount += amount
        else:
            deductible_base += amount

    return max(Decimal(0), deductible_base - discount_amount), package_amount


def _build_package_limited_breakdown(
    base_fee: Decimal, package_limits: dict, total_quantity: Decimal
) -> Dict[str, Any]:
    """包年限量套餐计费分解（F4 共享纯函数）

    calculate_items_from_rules 与 get_invoice 冻结快照组装共用，避免两处公式漂移。
    输入：
        base_fee: 年费
        package_limits: PricingRule.package_limits JSON
        total_quantity: 套餐内累计订单数（daily_consumptions.order_count 之和）
    返回：
        package_type='limited' / base_fee / limit_count / in_package_quantity /
        over_limit_quantity / over_limit_unit_price / over_limit_cost /
        usage_cost / unit_price / subtotal（unit_price/subtotal 为 Decimal，
        其余与 calculate_items_from_rules 既有输出同型）
    """
    limit_count = Decimal(str(package_limits.get("limit_count", 0) or 0))
    if limit_count <= 0:
        # limit_count 为 0 时无法计算，返回 0（与 calculate_items_from_rules 零值分支一致）
        return {
            "package_type": "limited",
            "base_fee": float(base_fee),
            "limit_count": 0,
            "in_package_quantity": 0,
            "over_limit_quantity": 0,
            "over_limit_unit_price": 0.0,
            "over_limit_cost": 0.0,
            "usage_cost": 0.0,
            "unit_price": Decimal(0),
            "subtotal": Decimal(0),
        }

    # 超额单价：NULL 表示自动计算（base_fee / limit_count），非 NULL 为自定义价格
    raw_price = package_limits.get("over_limit_unit_price")
    if raw_price is not None and float(raw_price) > 0:
        over_limit_unit_price = Decimal(str(raw_price))
    else:
        over_limit_unit_price = (base_fee / limit_count).quantize(Decimal("0.01"))

    # 套餐内用量费用：min(实际用量, limit_count) × (base_fee / limit_count)
    in_package_quantity = min(total_quantity, limit_count)
    unit_price = (base_fee / limit_count).quantize(Decimal("0.01"))
    usage_cost = (in_package_quantity * unit_price).quantize(Decimal("0.01"))

    # 超出部分用量（按订单数量判断）
    over_limit_quantity = max(Decimal(0), total_quantity - limit_count)
    over_limit_cost = (over_limit_quantity * over_limit_unit_price).quantize(Decimal("0.01"))
    subtotal = usage_cost + over_limit_cost

    return {
        "package_type": "limited",
        "base_fee": float(base_fee),
        "limit_count": int(limit_count),
        "in_package_quantity": int(in_package_quantity),
        "over_limit_quantity": int(over_limit_quantity),
        "over_limit_unit_price": float(over_limit_unit_price),
        "over_limit_cost": float(over_limit_cost),
        "usage_cost": float(usage_cost),
        "unit_price": unit_price,
        "subtotal": subtotal,
    }


def _rule_active_window_cst(
    rule: PricingRule, period_start: datetime, period_end: datetime
) -> tuple[date, date] | None:
    """计费规则有效期 ∩ 账期的 CST 业务日窗口（闭区间）

    calculate_items_from_rules 分段选规则与 get_invoice 冻结快照的包年分量还原共用，
    避免两处分段口径漂移。

    period_start/period_end 为 aware UTC（local_date_range_to_utc 输出）。有效期按
    CST 业务日粒度比较，与创建/导入时的日边界（local_date_to_utc_start/end）以及
    cost_calc 的按日判定一致：库内 2026-11-20T15:59:59Z 是 CST 11-20 当日有效。

    Returns:
        (窗口首日, 窗口末日)；与账期无重叠时返回 None。
    """
    period_first_day = period_start.astimezone(CST).date()
    period_last_day = period_end.astimezone(CST).date()
    effective_day = rule.effective_date.astimezone(CST).date()
    expiry_day = rule.expiry_date.astimezone(CST).date() if rule.expiry_date is not None else None

    window_start = max(period_first_day, effective_day)
    window_end = period_last_day if expiry_day is None else min(period_last_day, expiry_day)
    if window_start > window_end:
        return None
    return window_start, window_end


def _pick_latest_rule(rules: List[PricingRule]) -> PricingRule:
    """同一 key 多规则时的确定性选择：生效日期最新 → 创建最早

    与前端 PricingRules.vue「设备精确匹配 → 有效期最新 → 创建最早」的提示一致，
    消除缺 ORDER BY 时字典 last-wins 的不确定性。
    """
    return max(rules, key=lambda r: (r.effective_date, -r.created_at.timestamp()))


class BalanceService:
    """余额服务类"""

    def __init__(self, balance_repo: BalanceRepositoryProtocol):
        self.balance_repo = balance_repo

    @property
    def db(self) -> AsyncSession:
        return self.balance_repo.db  # pyright: ignore[reportAttributeAccessIssue]

    async def get_balance_by_customer_id(self, customer_id: int) -> Optional[CustomerBalance]:
        """获取客户余额"""
        return await self.balance_repo.get_by_customer_id(customer_id)

    async def get_or_create_balance(self, customer_id: int) -> CustomerBalance:
        """获取或创建客户余额"""
        return await self.balance_repo.get_or_create(customer_id)

    async def recalculate_balance(self, customer_id: int) -> Optional[CustomerBalance]:
        """重算客户余额的 total_amount

        将 total_amount 修正为 real_amount + bonus_amount，
        用于修复因历史脏数据或并发问题导致的不一致。

        Returns:
            更新后的 CustomerBalance，或 None（余额不存在）
        """
        balance = await self.get_balance_by_customer_id(customer_id)
        if not balance:
            return None

        old_total = balance.total_amount
        new_total = (balance.real_amount or 0) + (balance.bonus_amount or 0)
        if old_total != new_total:
            balance.total_amount = new_total  # pyright: ignore[reportAttributeAccessIssue]
            await self.db.commit()
        return balance

    async def recharge(
        self,
        customer_id: int,
        real_amount: Decimal,
        bonus_amount: Decimal,
        operator_id: int,
        payment_proof: Optional[str] = None,
        remark: Optional[str] = None,
        *,
        recharge_date: Optional[date] = None,
        crm_payment_id: Optional[int] = None,
    ) -> RechargeRecord:
        """客户充值——事务内记账（不 commit / rollback）

        调用方必须已在 `async with db_session.begin():` 内；本方法只负责加行锁、
        写余额与充值记录，并 flush 让调用方能拿到自增 ID。

        Args:
            recharge_date: 业务归期（实际回款日）；省略时取 CST 今天
            crm_payment_id: CRM 来源回款 ID；None 表示手动/Excel 充值
        """
        if not self.db.in_transaction():
            raise RuntimeError("BalanceService.recharge 必须在调用方事务内执行")

        # 锁序：Customer → 余额行（CRM 导入与数据库清理使用同一锁序）
        customer_exists = await self.db.scalar(
            select(Customer.id).where(Customer.id == customer_id).with_for_update()
        )
        if customer_exists is None:
            raise ValueError("客户不存在")

        real_amount = Decimal(real_amount)
        bonus_amount = Decimal(bonus_amount)
        for amount in (real_amount, bonus_amount):
            if abs(amount) > NUMERIC_12_2_MAX:
                raise ValueError("充值金额超出可入账上限")

        # 无余额行时并发首次只创建一行（ON CONFLICT 兜底 get_or_create 的竞态）
        await self.db.execute(
            pg_insert(CustomerBalance)
            .values(customer_id=customer_id)
            .on_conflict_do_nothing(index_elements=["customer_id"])
        )
        balance = await self.db.scalar(
            select(CustomerBalance)
            .where(CustomerBalance.customer_id == customer_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if balance is None:  # pragma: no cover - INSERT 后必然存在
            raise RuntimeError("客户余额行创建失败")

        if balance.deleted_at is not None:
            historical_values = (
                balance.total_amount,
                balance.real_amount,
                balance.bonus_amount,
                balance.used_total,
                balance.used_real,
                balance.used_bonus,
            )
            if any(Decimal(value or 0) != 0 for value in historical_values):
                raise ValueError("客户余额记录已删除且存在历史余额，请先核对后再充值")
            # 全零软删行直接恢复，保持 customer_id 单行唯一，不新建重复 FK
            balance.deleted_at = None

        new_real = Decimal(balance.real_amount or 0) + real_amount
        new_bonus = Decimal(balance.bonus_amount or 0) + bonus_amount
        if abs(new_real) > NUMERIC_12_2_MAX or abs(new_bonus) > NUMERIC_12_2_MAX:
            raise ValueError("充值后余额超出可入账上限")
        balance.real_amount = new_real
        balance.bonus_amount = new_bonus
        # 重算 total_amount（与扣款逻辑保持一致，避免累积误差）
        balance.total_amount = new_real + new_bonus

        record = RechargeRecord(
            customer_id=customer_id,
            real_amount=real_amount,
            bonus_amount=bonus_amount,
            operator_id=operator_id,
            payment_proof=payment_proof,
            remark=remark,
            recharge_date=recharge_date or cst_today(),
            crm_payment_id=crm_payment_id,
        )
        self.db.add(record)
        await self.db.flush()
        await self.db.refresh(record)
        return record

    async def revoke_recharge(
        self,
        *,
        record_id: int,
        reason: str,
        operator_id: int,
        is_super_admin: bool,
        force: bool = False,
        scope_user_id: Optional[int] = None,
        ip_address: Optional[str] = None,
    ) -> Dict[str, Any]:
        """撤销一笔手动/Excel 充值——事务内记账（不 commit / rollback）

        余额是池化的：消费流水与充值记录之间没有关联列，无法判定某笔充值是否已被
        消耗，只能以「当前余额是否够扣」为准。手动充值的 `crm_payment_id` 为空，
        不受 `crm_payment_id` 覆盖软删的唯一键约束，因此撤销采用**软删**：原始金额、
        备注、凭证保留，资金留痕由审计的 before 快照承担。

        锁序与 `recharge` 一致：客户 → 余额行 → 充值记录（记录需先无锁读取以取得
        customer_id）。

        余额不足（资金已被消耗）时仅超级管理员可 `force` 撤销，撤销后余额可为负
        （表示客户欠款），并标记 `needs_manual_reconciliation` 供线下核对。

        Raises:
            RechargeRevokeError: 记录不存在/CMS 来源/已撤销/无权/余额不足等业务拒绝
        """
        if not self.db.in_transaction():
            raise RuntimeError("BalanceService.revoke_recharge 必须在调用方事务内执行")

        # 先无锁读取定位客户（锁序要求客户行最先加锁）
        target = await self.db.scalar(select(RechargeRecord).where(RechargeRecord.id == record_id))
        if target is None:
            raise RechargeRevokeError("充值记录不存在", 404)
        if target.deleted_at is not None:
            raise RechargeRevokeError("该充值记录已撤销", 400)
        if target.crm_payment_id is not None:
            raise RechargeRevokeError("CRM 来源充值请在 CRM 回款页撤销", 400)
        customer_id = target.customer_id

        customer = await self.db.scalar(
            select(Customer)
            .where(Customer.id == customer_id, Customer.deleted_at.is_(None))
            .with_for_update()
        )
        if customer is None:
            raise RechargeRevokeError("客户不存在", 404)
        if scope_user_id is not None and not (
            customer.manager_id == scope_user_id or customer.sales_manager_id == scope_user_id
        ):
            raise RechargeRevokeError("无权操作该客户", 403)

        await self.db.execute(
            pg_insert(CustomerBalance)
            .values(customer_id=customer_id)
            .on_conflict_do_nothing(index_elements=["customer_id"])
        )
        balance = await self.db.scalar(
            select(CustomerBalance)
            .where(CustomerBalance.customer_id == customer_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if balance is None:  # pragma: no cover - INSERT 后必然存在
            raise RechargeRevokeError("客户余额行不存在", 400)
        if balance.deleted_at is not None:
            raise RechargeRevokeError("客户余额记录已删除，请先核对后再撤销", 400)

        # 加锁后复核：并发重复点击只有一笔能通过
        record = await self.db.scalar(
            select(RechargeRecord)
            .where(RechargeRecord.id == record_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if record is None:
            raise RechargeRevokeError("充值记录不存在", 404)
        if record.deleted_at is not None:
            raise RechargeRevokeError("该充值记录已撤销", 400)

        real_amount = Decimal(record.real_amount or 0)
        bonus_amount = Decimal(record.bonus_amount or 0)
        current_real = Decimal(balance.real_amount or 0)
        current_bonus = Decimal(balance.bonus_amount or 0)
        shortfall_real = max(Decimal("0"), real_amount - current_real)
        shortfall_bonus = max(Decimal("0"), bonus_amount - current_bonus)
        needs_manual = shortfall_real > 0 or shortfall_bonus > 0

        if needs_manual and not is_super_admin:
            raise RechargeRevokeError(
                "该笔资金已被消耗，只有超级管理员可强制撤销（需线下核对）", 403
            )
        if needs_manual and not force:
            raise RechargeRevokeError("余额不足以回退，请确认强制撤销并线下核对欠款", 409)

        new_real = current_real - real_amount
        new_bonus = current_bonus - bonus_amount
        if abs(new_real) > NUMERIC_12_2_MAX or abs(new_bonus) > NUMERIC_12_2_MAX:
            raise RechargeRevokeError("撤销后余额超出可入账范围", 400)

        before_balance = serialize_balance(balance)
        balance.real_amount = new_real
        balance.bonus_amount = new_bonus
        balance.total_amount = new_real + new_bonus

        recharge_date = record.recharge_date.isoformat() if record.recharge_date else None
        await create_audit_entry(
            self.db,
            operator_id,
            "billing_recharge_revoke",
            "billing",
            record.id,
            "recharge_record",
            changes={
                "reason": reason,
                "customer_id": customer_id,
                "real_amount": f"{real_amount:.2f}",
                "bonus_amount": f"{bonus_amount:.2f}",
                "recharge_date": recharge_date,
                # 软删后原始凭据只在审计快照中可查
                "record_snapshot": {
                    "payment_proof": record.payment_proof,
                    "remark": record.remark,
                    "record_operator_id": record.operator_id,
                    "created_at": record.created_at.isoformat() if record.created_at else None,  # pyright: ignore[reportGeneralTypeIssues]
                },
                "forced": needs_manual,
                "needs_manual_reconciliation": needs_manual,
                "shortfall_real": f"{shortfall_real:.2f}",
                "shortfall_bonus": f"{shortfall_bonus:.2f}",
                "balance_before": before_balance,
                "balance_after": serialize_balance(balance),
            },
            ip_address=ip_address,
        )

        # deleted_at 是 naive 列，按项目约定写入 CST 墙钟（直接写 aware 会被 asyncpg 拒绝）
        record.deleted_at = cst_now().replace(tzinfo=None)
        await self.db.flush()

        return {
            "recharge_record_id": record.id,
            "customer_id": customer_id,
            "real_amount": f"{real_amount:.2f}",
            "bonus_amount": f"{bonus_amount:.2f}",
            "recharge_date": recharge_date,
            "needs_manual_reconciliation": needs_manual,
            "shortfall_real": f"{shortfall_real:.2f}",
            "shortfall_bonus": f"{shortfall_bonus:.2f}",
            "balance": serialize_balance(balance),
        }

    async def batch_import_recharge(
        self,
        rows: List[Dict[str, Any]],
        operator_id: int,
    ) -> Tuple[int, List[str]]:
        """批量导入充值

        每行用 savepoint 隔离错误：单行失败只回滚该行，不影响其他行；
        实际记账统一走 `recharge`，不重复实现余额累加。

        Args:
            rows: 校验通过的数据行列表，每行包含 customer_id, real_amount, bonus_amount, remark
            operator_id: 操作人 ID

        Returns:
            (success_count, errors)
        """
        if not self.db.in_transaction():
            raise RuntimeError("BalanceService.batch_import_recharge 必须在调用方事务内执行")

        success_count = 0
        errors: List[str] = []

        for idx, row in enumerate(rows, start=1):
            customer_id = row["customer_id"]
            real_amount = Decimal(str(row.get("real_amount", 0) or 0))
            bonus_amount = Decimal(str(row.get("bonus_amount", 0) or 0))
            remark = row.get("remark")

            try:
                async with self.db.begin_nested():
                    await self.recharge(
                        customer_id=customer_id,
                        real_amount=real_amount,
                        bonus_amount=bonus_amount,
                        operator_id=operator_id,
                        payment_proof="批量导入",
                        remark=remark,
                    )
                success_count += 1
            except Exception as e:
                logger.error(
                    "批量充值第 %s 行失败 customer_id=%s real_amount=%s bonus_amount=%s operator_id=%s error=%s",
                    idx,
                    customer_id,
                    real_amount,
                    bonus_amount,
                    operator_id,
                    e,
                )
                errors.append(f"第 {idx} 行：充值失败 - {str(e)}")

        return success_count, errors

    async def consume(
        self,
        customer_id: int,
        amount: Decimal,
        invoice_id: Optional[int] = None,
        vr_settlement_id: Optional[int] = None,
    ) -> Tuple[bool, str]:
        """消费扣款（先赠后实）- 带事务保护和行级锁

        允许余额不足时强制扣款，real_amount 可变为负数（欠费模式）。

        Args:
            customer_id: 客户 ID
            amount: 消费金额
            invoice_id: 关联发票 ID
            vr_settlement_id: 关联 VR 结算单 ID（与 invoice_id 互斥，二选一）

        Returns:
            (success, message)

        Raises:
            OperationalError: 数据库操作错误（重试后仍失败则抛出）
        """
        # consume 以独立事务执行（内部 db.begin()）。调用方可能残留 autobegin 事务
        # （例如 get_invoice_by_id 的 SELECT），此时 db.begin() 会抛 InvalidRequestError
        # ——它不属于 OperationalError，既不会被重试也不会被降级，会直接穿透成 500。
        # 在此显式收敛，使事务边界不再依赖调用方是否记得先 commit。
        if self.db.in_transaction():
            await self.db.commit()

        # 死锁重试配置
        # - 3 次尝试：平衡死锁恢复与用户体验
        # - 0.1s 起步退避 + 抖动：多个事务同时重试时错开，避免同步撞锁（重试风暴）
        # - 1.0s 上限：防止过度延迟
        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(3),
                wait=wait_exponential_jitter(initial=0.1, max=1.0),
                retry=retry_if_exception_type(OperationalError),
                reraise=True,
            ):
                with attempt:
                    # 每次重试获得新的事务边界
                    async with self.db.begin():
                        # 使用行级锁获取余额记录，防止并发修改
                        # with_for_update() 会锁定选中的行，其他事务必须等待当前事务提交
                        result = await self.db.execute(
                            select(CustomerBalance)
                            .where(
                                CustomerBalance.customer_id == customer_id,
                                CustomerBalance.deleted_at.is_(None),
                            )
                            .with_for_update()  # SELECT FOR UPDATE - 行级排他锁
                        )
                        balance = result.scalar_one_or_none()

                        if not balance:
                            logger.error(
                                "扣款失败：客户余额账户不存在 customer_id=%s amount=%s invoice_id=%s",
                                customer_id,
                                amount,
                                invoice_id,
                            )
                            return False, "客户余额账户不存在"

                        # 允许余额不足扣款：不再拦截，real_amount 可为负数
                        # 先消耗赠金，再消耗实充（实充不足部分变为负数）
                        remaining = amount
                        bonus_used = Decimal(0)
                        real_used = Decimal(0)

                        if balance.bonus_amount and balance.bonus_amount > 0:  # pyright: ignore[reportGeneralTypeIssues]
                            if balance.bonus_amount >= remaining:  # pyright: ignore[reportGeneralTypeIssues]
                                bonus_used = remaining
                                balance.bonus_amount -= remaining  # pyright: ignore[reportAttributeAccessIssue]
                                remaining = Decimal(0)
                            else:
                                bonus_used = balance.bonus_amount
                                remaining -= balance.bonus_amount
                                balance.bonus_amount = Decimal(0)  # pyright: ignore[reportAttributeAccessIssue]

                        if remaining > 0:
                            # 实充余额不足时允许变为负数（欠费）
                            real_used = remaining
                            balance.real_amount = (balance.real_amount or 0) - remaining  # pyright: ignore[reportAttributeAccessIssue]

                        # 更新总额
                        balance.used_total = (balance.used_total or 0) + amount  # pyright: ignore[reportAttributeAccessIssue]
                        balance.used_bonus = (balance.used_bonus or 0) + bonus_used  # pyright: ignore[reportAttributeAccessIssue]
                        balance.used_real = (balance.used_real or 0) + real_used  # pyright: ignore[reportAttributeAccessIssue]
                        # total_amount = real_amount + bonus_amount（当前可用余额，可为负）
                        balance.total_amount = (balance.real_amount or 0) + (
                            balance.bonus_amount or 0
                        )  # pyright: ignore[reportAttributeAccessIssue]

                        # 创建消费记录
                        consumption = ConsumptionRecord(
                            customer_id=customer_id,
                            invoice_id=invoice_id,
                            vr_settlement_id=vr_settlement_id,
                            amount=amount,
                            bonus_used=bonus_used,
                            real_used=real_used,
                            balance_after=(balance.real_amount or 0) + (balance.bonus_amount or 0),
                        )
                        self.db.add(consumption)

                        # 提交事务
                        await self.db.commit()

                        return True, "扣款成功"
        except OperationalError as e:
            # 重试耗尽（3 次尝试均失败）：记录诊断上下文后按原契约抛出
            logger.error(
                "扣款失败：数据库操作重试耗尽 customer_id=%s amount=%s invoice_id=%s error=%s",
                customer_id,
                amount,
                invoice_id,
                e,
            )
            raise

        # 不可达：reraise=True 保证重试耗尽时抛出原异常，
        # 此处仅为收窄返回类型，不再伪装成业务错误码（原实现误导调用方以为会返回 False）
        raise AssertionError("consume 抵达不可达分支（AsyncRetrying 必然 return 或抛出）")

    async def get_recharge_records(
        self,
        customer_id: Optional[int] = None,
        page: int = 1,
        page_size: int = 20,
        mine_user_id: Optional[int] = None,
    ) -> Tuple[List[RechargeRecord], int]:
        """获取充值记录列表

        mine_user_id: 数据可见性约束（服务端强制）。非 None 时仅返回该用户
        （作为运营经理或销售经理）负责客户的充值记录。
        """
        from ..models.customers import Customer

        stmt = select(RechargeRecord).where(RechargeRecord.deleted_at.is_(None))

        if customer_id:
            stmt = stmt.where(RechargeRecord.customer_id == customer_id)
        if mine_user_id is not None:
            stmt = stmt.join(Customer, Customer.id == RechargeRecord.customer_id).where(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )

        # 总数
        count_stmt = select(func.count()).select_from(stmt.subquery())
        total = (await self.db.execute(count_stmt)).scalar()

        # 分页
        # 列表维持按创建时刻倒序（操作追溯顺序），同值再按 id 倒序；
        # 财务归期另由 recharge_date 表达，不参与此处排序
        stmt = stmt.order_by(RechargeRecord.created_at.desc(), RechargeRecord.id.desc())
        stmt = stmt.offset((page - 1) * page_size).limit(page_size)

        result = await self.db.execute(stmt)
        records = result.scalars().all()

        return list(records), total  # pyright: ignore[reportReturnType]


class PricingService:
    """定价规则服务类"""

    def __init__(self, pricing_repo: PricingRepositoryProtocol):
        self.pricing_repo = pricing_repo

    @property
    def db(self) -> AsyncSession:
        return self.pricing_repo.db  # pyright: ignore[reportAttributeAccessIssue]

    async def get_pricing_rules(
        self,
        customer_id: Optional[int] = None,
        keyword: Optional[str] = None,
        device_type: Optional[str] = None,
        layer_type: Optional[str] = None,
        pricing_type: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
        mine_user_id: Optional[int] = None,
    ) -> Tuple[List[PricingRule], int]:
        """获取定价规则列表（支持分页）

        mine_user_id: 数据可见性约束（服务端强制）。非 None 时仅返回该用户
        （作为运营经理或销售经理）负责客户的定价规则。
        """
        from ..models.customers import Customer

        base_stmt = (
            select(PricingRule)
            .join(Customer, PricingRule.customer_id == Customer.id, isouter=True)
            .where(PricingRule.deleted_at.is_(None), Customer.deleted_at.is_(None))
        )

        if customer_id:
            base_stmt = base_stmt.where(PricingRule.customer_id == customer_id)
        if keyword:
            base_stmt = base_stmt.where(Customer.name.ilike(f"%{keyword}%"))
        if device_type:
            base_stmt = base_stmt.where(PricingRule.device_type == device_type)
        if layer_type:
            base_stmt = base_stmt.where(PricingRule.layer_type == layer_type)
        if pricing_type:
            base_stmt = base_stmt.where(PricingRule.pricing_type == pricing_type)
        if mine_user_id:
            base_stmt = base_stmt.where(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )

        # 总数
        count_stmt = select(func.count()).select_from(base_stmt.subquery())
        total = (await self.db.execute(count_stmt)).scalar()

        # 分页
        stmt = base_stmt.options(selectinload(PricingRule.customer))
        stmt = stmt.order_by(PricingRule.created_at.desc())
        stmt = stmt.offset((page - 1) * page_size).limit(page_size)

        result = await self.db.execute(stmt)
        rules = result.scalars().all()

        return list(rules), total  # pyright: ignore[reportReturnType]

    async def _check_package_overlap(
        self,
        customer_id: int,
        effective_date: datetime,
        expiry_date: Optional[datetime],
        exclude_id: Optional[int] = None,
    ) -> None:
        """检查包年结算规则的有效期重叠（只按 customer_id + pricing_type='package' + 有效期判断）"""
        conflict_stmt = select(PricingRule).where(
            PricingRule.customer_id == customer_id,
            PricingRule.pricing_type == "package",
            PricingRule.deleted_at.is_(None),
        )

        if exclude_id is not None:
            conflict_stmt = conflict_stmt.where(PricingRule.id != exclude_id)

        result = await self.db.execute(conflict_stmt)
        existing_rules = result.scalars().all()

        for rule in existing_rules:
            rule_expiry = rule.expiry_date
            new_expiry = expiry_date

            if rule_expiry is None or new_expiry is None:
                if rule_expiry is None and new_expiry is None:
                    raise ValueError("该客户已存在包年结算规则，有效期存在重叠")
                elif rule_expiry is None:
                    if new_expiry is not None and new_expiry >= rule.effective_date:
                        raise ValueError("该客户已存在包年结算规则，有效期存在重叠")
                else:
                    if effective_date <= rule_expiry:
                        raise ValueError("该客户已存在包年结算规则，有效期存在重叠")
            else:
                if effective_date <= rule_expiry and new_expiry >= rule.effective_date:
                    raise ValueError("该客户已存在包年结算规则，有效期存在重叠")

    async def _check_overlap(
        self,
        customer_id: int,
        device_type: Optional[str],
        layer_type: Optional[str],
        effective_date: datetime,
        expiry_date: Optional[datetime],
        exclude_id: Optional[int] = None,
    ) -> None:
        """检查是否存在有效期重叠的规则，存在则抛出 ValueError

        当 layer_type 为 'single_and_multi' 时，分别检查 'single' 和 'multi'。
        """
        # 确定需要检查的 layer_type 列表
        if layer_type == "single_and_multi":
            check_types = ["single", "multi"]
        elif layer_type is None:
            check_types = [None]
        else:
            check_types = [layer_type]

        for lt in check_types:
            await self._check_single_overlap(
                customer_id=customer_id,
                device_type=device_type,
                layer_type=lt,
                effective_date=effective_date,
                expiry_date=expiry_date,
                exclude_id=exclude_id,
            )

    async def _check_single_overlap(
        self,
        customer_id: int,
        device_type: Optional[str],
        layer_type: Optional[str],
        effective_date: datetime,
        expiry_date: Optional[datetime],
        exclude_id: Optional[int] = None,
    ) -> None:
        """检查单个 layer_type 的有效期重叠"""
        # 构建 layer_type 匹配条件（处理 NULL 情况）
        if layer_type is None:
            layer_condition = PricingRule.layer_type.is_(None)
        else:
            layer_condition = PricingRule.layer_type == layer_type

        # 构建 device_type 匹配条件（处理 NULL 情况）
        if device_type is None:
            device_condition = PricingRule.device_type.is_(None)
        else:
            device_condition = PricingRule.device_type == device_type

        conflict_stmt = select(PricingRule).where(
            PricingRule.customer_id == customer_id,
            device_condition,
            layer_condition,
            PricingRule.deleted_at.is_(None),
        )

        if exclude_id is not None:
            conflict_stmt = conflict_stmt.where(PricingRule.id != exclude_id)

        result = await self.db.execute(conflict_stmt)
        existing_rules = result.scalars().all()

        for rule in existing_rules:
            rule_expiry = rule.expiry_date
            new_expiry = expiry_date

            # 检查有效期是否有交集
            if rule_expiry is None or new_expiry is None:
                if rule_expiry is None and new_expiry is None:
                    raise ValueError("该客户已存在相同设备类型和楼层类型的定价规则，有效期存在重叠")
                elif rule_expiry is None:
                    if new_expiry is not None and new_expiry >= rule.effective_date:
                        raise ValueError(
                            "该客户已存在相同设备类型和楼层类型的定价规则，有效期存在重叠"
                        )
                else:
                    if effective_date <= rule_expiry:  # pyright: ignore[reportGeneralTypeIssues]
                        raise ValueError(
                            "该客户已存在相同设备类型和楼层类型的定价规则，有效期存在重叠"
                        )
            else:
                if effective_date <= rule_expiry and new_expiry >= rule.effective_date:  # pyright: ignore[reportGeneralTypeIssues]
                    raise ValueError("该客户已存在相同设备类型和楼层类型的定价规则，有效期存在重叠")

    async def create_pricing_rule(self, data: Dict[str, Any]) -> PricingRule:
        """创建定价规则

        如果 layer_type 为 'single_and_multi'，则拆分为两条记录：
        - layer_type='single'（单价相同）
        - layer_type='multi'（multi_floor_pricing_type='unified'，单价相同）
        返回最后一条创建的记录（multi）。

        包年结算（pricing_type='package'）时，device_type 和 layer_type 可为 None。
        """
        # tiers 归一化 + 覆盖完整性校验：全链路唯一形态为数组（见 utils/tiers.py）。
        # 非法形态/非法语义在此可控失败（TierFormatError 是 ValueError 子类，路由层转 40001），
        # 避免脏数据落库后把失败推迟到结算计算。
        if data.get("tiers") is not None:
            data["tiers"] = validate_tiers_or_raise(data["tiers"])

        customer_id = data.get("customer_id")
        pricing_type = data["pricing_type"]
        device_type = data.get("device_type")  # 包年结算时可为 None
        layer_type = data.get("layer_type")
        effective_date = data["effective_date"]
        expiry_date = data.get("expiry_date")

        # 包年结算：不拆分，直接创建单条记录
        if pricing_type == "package":
            # 包年结算的冲突检查只按 customer_id + pricing_type='package' + 有效期判断
            await self._check_package_overlap(
                customer_id=customer_id,  # pyright: ignore[reportArgumentType]
                effective_date=effective_date,
                expiry_date=expiry_date,
            )

            # 从 PackagePlan 表自动填充费用信息
            package_type = data.get("package_type")
            unit_price = data.get("unit_price")
            package_limits = data.get("package_limits")

            if package_type and not package_limits:
                # 前端未传 package_limits 时，从 PackagePlan 表查询填充
                plan_result = await self.db.execute(
                    select(PackagePlan).where(
                        PackagePlan.package_type == package_type,
                        PackagePlan.deleted_at.is_(None),
                        PackagePlan.status == "active",
                    )
                )
                plan = plan_result.scalar_one_or_none()
                if plan:
                    base_fee = Decimal(str(plan.base_fee))
                    is_unlimited = bool(plan.is_unlimited)
                    limit_count = plan.limit_count
                    over_limit_unit_price = (
                        Decimal(str(plan.over_limit_unit_price))
                        if plan.over_limit_unit_price  # pyright: ignore[reportAttributeAccessIssue]
                        else (
                            (base_fee / Decimal(limit_count)).quantize(Decimal("0.01"))
                            if limit_count
                            else None
                        )
                    )

                    # unit_price 存储按日分摊费用（base_fee / 365），兼容旧逻辑
                    daily_fee = (base_fee / Decimal(365)).quantize(Decimal("0.01"))
                    unit_price = float(daily_fee)

                    # package_limits 存储完整套餐信息，供 _calc_package 使用
                    package_limits = {
                        "base_fee": float(base_fee),
                        "is_unlimited": is_unlimited,
                        "limit_count": limit_count,
                        "over_limit_unit_price": float(over_limit_unit_price)
                        if over_limit_unit_price
                        else None,
                    }

            rule = PricingRule(
                customer_id=data.get("customer_id"),
                device_type=device_type,
                layer_type=layer_type,
                pricing_type=pricing_type,
                unit_price=unit_price,
                multi_floor_pricing_type=data.get("multi_floor_pricing_type"),
                additional_floor_price=data.get("additional_floor_price"),
                tiers=data.get("tiers") or [],  # NOT NULL JSON 列：None → 空列表
                package_type=package_type,
                package_limits=package_limits or [],
                effective_date=effective_date,
                expiry_date=expiry_date,
                created_by=data.get("created_by"),
            )
            self.db.add(rule)
            await self.db.commit()
            await self.db.refresh(rule)
            return rule

        # 处理 single_and_multi：拆分为两条记录
        if layer_type == "single_and_multi":
            # 分别检查 single 和 multi 的冲突
            await self._check_overlap(
                customer_id=customer_id,  # pyright: ignore[reportArgumentType]
                device_type=device_type,
                layer_type="single",
                effective_date=effective_date,
                expiry_date=expiry_date,
            )
            await self._check_overlap(
                customer_id=customer_id,  # pyright: ignore[reportArgumentType]
                device_type=device_type,
                layer_type="multi",
                effective_date=effective_date,
                expiry_date=expiry_date,
            )

            # 公共字段
            common_fields = {
                "customer_id": data.get("customer_id"),
                "device_type": device_type,
                "pricing_type": pricing_type,
                "unit_price": data.get("unit_price"),
                "tiers": data.get("tiers") or [],  # NOT NULL JSON 列：None → 空列表
                "package_type": data.get("package_type"),
                "package_limits": data.get("package_limits") or [],
                "effective_date": effective_date,
                "expiry_date": expiry_date,
                "created_by": data.get("created_by"),
            }

            # 创建 single 记录
            single_rule = PricingRule(
                layer_type="single",
                multi_floor_pricing_type=None,
                additional_floor_price=None,
                **common_fields,
            )
            self.db.add(single_rule)
            await self.db.commit()
            await self.db.refresh(single_rule)

            # 创建 multi 记录（强制 unified）
            multi_rule = PricingRule(
                layer_type="multi",
                multi_floor_pricing_type="unified",
                additional_floor_price=None,
                **common_fields,
            )
            self.db.add(multi_rule)
            await self.db.commit()
            await self.db.refresh(multi_rule)

            return multi_rule

        # 正常单条记录创建
        await self._check_overlap(
            customer_id=customer_id,  # pyright: ignore[reportArgumentType]
            device_type=device_type,
            layer_type=layer_type,
            effective_date=effective_date,
            expiry_date=expiry_date,
        )

        rule = PricingRule(
            customer_id=data.get("customer_id"),
            device_type=device_type,
            layer_type=layer_type,
            pricing_type=pricing_type,
            unit_price=data.get("unit_price"),
            multi_floor_pricing_type=data.get("multi_floor_pricing_type"),
            additional_floor_price=data.get("additional_floor_price"),
            tiers=data.get("tiers") or [],  # NOT NULL JSON 列：None → 空列表
            package_type=data.get("package_type"),
            package_limits=data.get("package_limits") or [],
            effective_date=effective_date,
            expiry_date=expiry_date,
            created_by=data.get("created_by"),
        )
        self.db.add(rule)
        await self.db.commit()
        await self.db.refresh(rule)
        return rule

    async def update_pricing_rule(
        self, rule_id: int, data: Dict[str, Any]
    ) -> Optional[PricingRule]:
        """更新定价规则"""
        result = await self.db.execute(
            select(PricingRule).where(PricingRule.id == rule_id, PricingRule.deleted_at.is_(None))
        )
        rule = result.scalar_one_or_none()

        if not rule:
            return None

        # tiers 归一化 + 覆盖完整性校验：与 create_pricing_rule 同一约束（唯一形态为数组）
        if data.get("tiers") is not None:
            data["tiers"] = validate_tiers_or_raise(data["tiers"])

        # 检查是否需要重叠校验
        overlap_fields = {
            "effective_date",
            "expiry_date",
            "customer_id",
            "device_type",
            "layer_type",
        }
        needs_overlap_check = any(f in data for f in overlap_fields)

        if needs_overlap_check:
            # 使用修改后的值（如果提供了）或原始值
            check_customer_id = data.get("customer_id", rule.customer_id)
            check_device_type = data.get("device_type", rule.device_type)
            check_layer_type = data.get("layer_type", rule.layer_type)
            check_effective_date = data.get("effective_date", rule.effective_date)
            check_expiry_date = data.get("expiry_date", rule.expiry_date)
            check_pricing_type = data.get("pricing_type", rule.pricing_type)

            # 包年规则：只按 customer_id + pricing_type='package' + 有效期判断
            if check_pricing_type == "package":  # pyright: ignore[reportGeneralTypeIssues]
                await self._check_package_overlap(
                    customer_id=check_customer_id,
                    effective_date=check_effective_date,
                    expiry_date=check_expiry_date,
                    exclude_id=rule_id,
                )
            else:
                await self._check_overlap(
                    customer_id=check_customer_id,
                    device_type=check_device_type,
                    layer_type=check_layer_type,
                    effective_date=check_effective_date,
                    expiry_date=check_expiry_date,
                    exclude_id=rule_id,
                )

        # 可更新字段
        updatable = [
            "device_type",
            "layer_type",
            "pricing_type",
            "unit_price",
            "multi_floor_pricing_type",
            "additional_floor_price",
            "tiers",
            "package_type",
            "package_limits",
            "effective_date",
            "expiry_date",
        ]

        for field in updatable:
            if field in data:
                setattr(rule, field, data[field])  # pyright: ignore[reportAttributeAccessIssue]

        # 包年规则：当 package_type 变更时，自动从 PackagePlan 重新填充费用信息
        current_pricing_type = data.get("pricing_type", rule.pricing_type)  # pyright: ignore[reportGeneralTypeIssues]
        if current_pricing_type == "package" and "package_type" in data:
            new_package_type = data["package_type"]
            if new_package_type and new_package_type != rule.package_type:
                plan_result = await self.db.execute(
                    select(PackagePlan).where(
                        PackagePlan.package_type == new_package_type,
                        PackagePlan.deleted_at.is_(None),
                        PackagePlan.status == "active",
                    )
                )
                plan = plan_result.scalar_one_or_none()
                if plan:
                    base_fee = Decimal(str(plan.base_fee))
                    is_unlimited = bool(plan.is_unlimited)
                    limit_count = plan.limit_count
                    over_limit_unit_price = (
                        Decimal(str(plan.over_limit_unit_price))
                        if plan.over_limit_unit_price  # pyright: ignore[reportAttributeAccessIssue]
                        else (
                            (base_fee / Decimal(limit_count)).quantize(Decimal("0.01"))
                            if limit_count
                            else None
                        )
                    )

                    daily_fee = (base_fee / Decimal(365)).quantize(Decimal("0.01"))
                    rule.unit_price = daily_fee  # pyright: ignore[reportAttributeAccessIssue]
                    rule.package_limits = {  # pyright: ignore[reportAttributeAccessIssue]
                        "base_fee": float(base_fee),
                        "is_unlimited": is_unlimited,
                        "limit_count": limit_count,
                        "over_limit_unit_price": float(over_limit_unit_price)
                        if over_limit_unit_price
                        else None,
                    }

        await self.db.commit()
        await self.db.refresh(rule)

        return rule

    async def check_pricing_rule_conflict(
        self,
        customer_id: int,
        pricing_type: str,
        effective_date: datetime,
        device_type: Optional[str] = None,
        layer_type: Optional[str] = None,
        expiry_date: Optional[datetime] = None,
        exclude_id: Optional[int] = None,
    ) -> List[PricingRule]:
        """查询与给定条件存在有效期重叠的规则，返回冲突列表

        包年结算（pricing_type='package'）时，只检查同一客户的其他包年结算规则，
        完全忽略设备类型和楼层类型。
        当 layer_type 为 'single_and_multi' 时，分别检查 'single' 和 'multi'，合并返回。
        """
        # 包年结算：只检查同一客户的其他包年结算规则，忽略设备类型和楼层类型
        if pricing_type == "package":
            return await self._check_package_conflict(
                customer_id=customer_id,
                effective_date=effective_date,
                expiry_date=expiry_date,
                exclude_id=exclude_id,
            )

        if layer_type == "single_and_multi":
            single_conflicts = await self._check_conflict_for_layer(
                customer_id=customer_id,
                device_type=device_type,
                layer_type="single",
                effective_date=effective_date,
                expiry_date=expiry_date,
                exclude_id=exclude_id,
            )
            multi_conflicts = await self._check_conflict_for_layer(
                customer_id=customer_id,
                device_type=device_type,
                layer_type="multi",
                effective_date=effective_date,
                expiry_date=expiry_date,
                exclude_id=exclude_id,
            )
            return single_conflicts + multi_conflicts
        else:
            return await self._check_conflict_for_layer(
                customer_id=customer_id,
                device_type=device_type,
                layer_type=layer_type,
                effective_date=effective_date,
                expiry_date=expiry_date,
                exclude_id=exclude_id,
            )

    async def _check_package_conflict(
        self,
        customer_id: int,
        effective_date: datetime,
        expiry_date: Optional[datetime],
        exclude_id: Optional[int] = None,
    ) -> List[PricingRule]:
        """查询与给定条件（同一客户的包年结算规则）存在有效期重叠的规则，返回冲突列表

        忽略设备类型和楼层类型，只按 customer_id + pricing_type='package' + 有效期判断。
        """
        conflict_stmt = select(PricingRule).where(
            PricingRule.customer_id == customer_id,
            PricingRule.pricing_type == "package",
            PricingRule.deleted_at.is_(None),
        )

        if exclude_id is not None:
            conflict_stmt = conflict_stmt.where(PricingRule.id != exclude_id)

        result = await self.db.execute(conflict_stmt)
        existing_rules = result.scalars().all()

        conflicting = []
        for rule in existing_rules:
            rule_expiry = rule.expiry_date
            new_expiry = expiry_date

            if rule_expiry is None or new_expiry is None:
                if rule_expiry is None and new_expiry is None:
                    conflicting.append(rule)
                elif rule_expiry is None:
                    if new_expiry is not None and new_expiry >= rule.effective_date:
                        conflicting.append(rule)
                else:
                    if effective_date <= rule_expiry:
                        conflicting.append(rule)
            else:
                if effective_date <= rule_expiry and new_expiry >= rule.effective_date:
                    conflicting.append(rule)

        return conflicting

    async def _check_conflict_for_layer(
        self,
        customer_id: int,
        device_type: Optional[str],
        layer_type: Optional[str],
        effective_date: datetime,
        expiry_date: Optional[datetime],
        exclude_id: Optional[int] = None,
    ) -> List[PricingRule]:
        """查询单个 layer_type 的冲突规则"""
        if layer_type is None:
            layer_condition = PricingRule.layer_type.is_(None)
        else:
            layer_condition = PricingRule.layer_type == layer_type

        if device_type is None:
            device_condition = PricingRule.device_type.is_(None)
        else:
            device_condition = PricingRule.device_type == device_type

        conflict_stmt = select(PricingRule).where(
            PricingRule.customer_id == customer_id,
            device_condition,
            layer_condition,
            PricingRule.deleted_at.is_(None),
        )

        if exclude_id is not None:
            conflict_stmt = conflict_stmt.where(PricingRule.id != exclude_id)

        result = await self.db.execute(conflict_stmt)
        existing_rules = result.scalars().all()

        conflicting = []
        for rule in existing_rules:
            rule_expiry = rule.expiry_date
            new_expiry = expiry_date

            if rule_expiry is None or new_expiry is None:
                if rule_expiry is None and new_expiry is None:
                    conflicting.append(rule)
                elif rule_expiry is None:
                    if new_expiry is not None and new_expiry >= rule.effective_date:
                        conflicting.append(rule)
                else:
                    if effective_date <= rule_expiry:  # pyright: ignore[reportGeneralTypeIssues]
                        conflicting.append(rule)
            else:
                if effective_date <= rule_expiry and new_expiry >= rule.effective_date:  # pyright: ignore[reportGeneralTypeIssues]
                    conflicting.append(rule)

        return conflicting

    async def delete_pricing_rule(self, rule_id: int) -> bool:
        """删除定价规则（软删除）"""
        result = await self.db.execute(
            select(PricingRule).where(PricingRule.id == rule_id, PricingRule.deleted_at.is_(None))
        )
        rule = result.scalar_one_or_none()

        if not rule:
            return False

        rule.deleted_at = func.now()  # pyright: ignore[reportAttributeAccessIssue]
        await self.db.commit()

        return True


class InvoiceService:
    """结算单服务类"""

    def __init__(
        self,
        invoice_repo: InvoiceRepositoryProtocol,
        pricing_repo: PricingRepositoryProtocol,
    ):
        self.invoice_repo = invoice_repo
        self.pricing_repo = pricing_repo

    @property
    def db(self) -> AsyncSession:
        return self.invoice_repo.db  # pyright: ignore[reportAttributeAccessIssue]

    async def calculate_items_from_rules(
        self,
        customer_id: int | None,
        period_start: datetime,
        period_end: datetime,
    ) -> Tuple[List[Dict[str, Any]], Decimal]:
        """
        根据计费规则 + 用量数据计算结算明细

        逻辑：
        1. 查询客户在结算周期内的每日用量（按 device_type + layer_type 分组汇总）
        2. 查询与账期重叠的生效规则（软删规则不参与）
        3. 按「规则有效期 ∩ 账期」的 CST 业务日边界把账期切成连续日段
        4. 每段选出该段内生效的规则（包年优先独占该段，其余按
           (device_type, layer_type) 精确匹配后回退 (device_type, 'single')）
        5. 段内用量归属到该段选中的规则，跨段按规则聚合后一次性套公式
           （阶梯/限量套餐是非线性公式，分段各算会算错）
        6. 根据 pricing_type 计算每项费用：
           - fixed: 总用量 × 单价
           - tiered: 按阶梯单价计算
           - package: 按包年规则的有效期天数与套餐用量计算

        跨期结算单（包年到期日落在账期中间）因此拆成「包年 N 天 + 后续规则」多段，
        与 daily_consumptions 的按日计费口径一致。

        Args:
            customer_id: 客户 ID
            period_start: 结算周期开始
            period_end: 结算周期结束

        Returns:
            (items, total_amount)
            items: [
                {
                    "device_type": "N",
                    "layer_type": "single",
                    "quantity": 1234,
                    "unit_price": 10.0,
                    "subtotal": 12340.0,
                    "pricing_rule_id": 2,
                }
            ]
        """
        from sqlalchemy import func as sa_func

        def _usage_stmt(start_dt: datetime, end_dt: datetime):
            """段内用量汇总（按 device_type + layer_type 分组）"""
            return (
                select(
                    DailyConsumption.device_type,
                    DailyConsumption.layer_type,
                    sa_func.sum(DailyConsumption.order_count).label("total_quantity"),
                    sa_func.sum(DailyConsumption.total_floor_count).label("total_floor_count"),
                )
                .where(
                    DailyConsumption.customer_id == customer_id,
                    DailyConsumption.consumption_date >= start_dt,
                    DailyConsumption.consumption_date <= end_dt,
                )
                .group_by(DailyConsumption.device_type, DailyConsumption.layer_type)
            )

        # 1. 查询结算周期内的用量汇总
        usage_result = await self.db.execute(_usage_stmt(period_start, period_end))
        usage_rows = usage_result.all()

        if not usage_rows:
            return [], Decimal(0)

        # 2. 查询与账期重叠的生效规则（软删规则不参与计费）
        rules_stmt = select(PricingRule).where(
            PricingRule.customer_id == customer_id,
            PricingRule.effective_date <= period_end,
            (PricingRule.expiry_date.is_(None)) | (PricingRule.expiry_date >= period_start),
            PricingRule.deleted_at.is_(None),
        )
        rules_result = await self.db.execute(rules_stmt)
        pricing_rules = rules_result.scalars().all()

        # 3. 按规则有效期边界把账期切分为连续 CST 业务日段
        period_first_day = period_start.astimezone(CST).date()
        period_last_day = period_end.astimezone(CST).date()
        day_after_period = period_last_day + timedelta(days=1)

        active_windows: Dict[int, Tuple[date, date]] = {}
        for rule in pricing_rules:
            window = _rule_active_window_cst(rule, period_start, period_end)
            if window is not None:
                active_windows[rule.id] = window

        boundaries = {period_first_day, day_after_period}
        for window_start, window_end in active_windows.values():
            boundaries.add(window_start)
            boundaries.add(window_end + timedelta(days=1))
        ordered_boundaries = sorted(
            day for day in boundaries if period_first_day <= day <= day_after_period
        )
        # 边界含全部规则起止日 → 任一规则与某段重叠即完整覆盖该段
        segments = [
            (ordered_boundaries[i], ordered_boundaries[i + 1] - timedelta(days=1))
            for i in range(len(ordered_boundaries) - 1)
        ]

        # 4. 逐段归属用量
        # 包年累计（按规则）：有效天数 / 订单数 / 楼层数
        package_totals: Dict[int, Dict[str, Any]] = {}
        # 非包年累计（按 (device_type, layer_type, rule_id)）：订单数 / 楼层数
        device_totals: Dict[Tuple[str, str, int], Dict[str, Any]] = {}

        for seg_start, seg_end in segments:
            if len(segments) == 1:
                # 单段（规则有效期覆盖整期）：直接复用整期用量，不额外查询
                segment_rows = usage_rows
            else:
                segment_result = await self.db.execute(
                    _usage_stmt(
                        local_date_to_utc_start(seg_start.isoformat()),
                        local_date_to_utc_end(seg_end.isoformat()),
                    )
                )
                segment_rows = segment_result.all()

            if not segment_rows:
                continue

            segment_rules = [
                rule
                for rule in pricing_rules
                if (window := active_windows.get(rule.id)) is not None
                and window[0] <= seg_start
                and window[1] >= seg_end
            ]
            if not segment_rules:
                # 该段无生效规则：不计费（沿用「无匹配跳过」语义）
                continue

            # 包年优先：该段由包年规则独占，其余规则不再计算
            package_candidates = [rule for rule in segment_rules if rule.pricing_type == "package"]
            if package_candidates:
                package_rule = _pick_latest_rule(package_candidates)
                totals = package_totals.setdefault(
                    package_rule.id,
                    {
                        "rule": package_rule,
                        "days": 0,
                        "orders": Decimal(0),
                        "floors": Decimal(0),
                    },
                )
                totals["days"] += (seg_end - seg_start).days + 1
                totals["orders"] += sum(
                    (Decimal(str(row.total_quantity or 0)) for row in segment_rows), Decimal(0)
                )
                totals["floors"] += sum(
                    (
                        Decimal(str(row.total_floor_count or row.total_quantity or 0))
                        for row in segment_rows
                    ),
                    Decimal(0),
                )
                continue

            # 非包年：按 (device_type, layer_type) 建段内规则映射，
            # 同 key 多规则取「生效日期最新 → 创建最早」保证确定性
            rules_by_key: Dict[Tuple[str, str], List[PricingRule]] = {}
            for rule in segment_rules:
                key = (rule.device_type, rule.layer_type or "single")
                rules_by_key.setdefault(key, []).append(rule)  # pyright: ignore[reportArgumentType]
            rules_map = {
                key: _pick_latest_rule(candidates) for key, candidates in rules_by_key.items()
            }

            for row in segment_rows:
                device_type = row.device_type
                layer_type = row.layer_type or "single"
                # 先尝试精确匹配 (device_type, layer_type)，再回退到 (device_type, 'single')
                rule = rules_map.get((device_type, layer_type)) or rules_map.get(
                    (device_type, "single")
                )
                if not rule:
                    # 没有匹配的定价规则，跳过
                    continue
                totals = device_totals.setdefault(
                    (device_type, layer_type, rule.id),  # pyright: ignore[reportArgumentType]
                    {"rule": rule, "orders": Decimal(0), "floors": Decimal(0)},
                )
                totals["orders"] += Decimal(str(row.total_quantity or 0))
                totals["floors"] += Decimal(str(row.total_floor_count or row.total_quantity or 0))

        # 5. 生成明细：先包年（按生效日期升序），后设备/楼层明细
        items: List[Dict[str, Any]] = []
        total_amount = Decimal(0)

        for totals in sorted(
            package_totals.values(), key=lambda t: (t["rule"].effective_date, t["rule"].id)
        ):
            package_rule = totals["rule"]
            package_limits = package_rule.package_limits or {}
            base_fee = Decimal(str(package_limits.get("base_fee", 0)))
            is_unlimited = package_limits.get("is_unlimited", False)
            total_quantity = totals["orders"]
            total_floor_count = totals["floors"]
            package_days = totals["days"]

            # 按日计收：规则有效期内的天数 × 日费
            daily_fee = (base_fee / Decimal(365)).quantize(Decimal("0.01"))
            period_base_cost = (daily_fee * Decimal(package_days)).quantize(Decimal("0.01"))

            if is_unlimited:
                # 不限量套餐：仅按日计收，不论用量多少
                items.append(
                    {
                        "device_type": None,
                        "layer_type": None,
                        "quantity": total_floor_count,
                        "order_count": total_quantity,
                        "unit_price": daily_fee,
                        "subtotal": period_base_cost,
                        "pricing_rule_id": package_rule.id,
                        "pricing_type": "package",
                        "package_type": "unlimited",
                        "base_fee": float(base_fee),
                        "period_days": package_days,
                    }
                )
                total_amount += period_base_cost
                continue

            # 限量套餐：套餐内按量计收 + 超量另计（分解逻辑与 F4 详情组装共用）
            # 套餐内费用 = min(实际用量, limit_count) × (base_fee / limit_count)
            # 超量费用 = max(0, 总订单数 - limit_count) × over_limit_unit_price
            limit_count = Decimal(str(package_limits.get("limit_count", 0) or 0))
            breakdown = _build_package_limited_breakdown(base_fee, package_limits, total_quantity)

            if limit_count <= 0:
                # limit_count 为 0 时无法计算，返回 0
                items.append(
                    {
                        "device_type": None,
                        "layer_type": None,
                        "quantity": total_quantity,
                        "order_count": total_quantity,
                        "unit_price": Decimal(0),
                        "subtotal": Decimal(0),
                        "pricing_rule_id": package_rule.id,
                        "pricing_type": "package",
                        "base_fee": float(base_fee),
                        **breakdown,
                    }
                )
                continue

            items.append(
                {
                    "device_type": None,
                    "layer_type": None,
                    "quantity": total_quantity,
                    "order_count": total_quantity,
                    "pricing_rule_id": package_rule.id,
                    "pricing_type": "package",
                    "unit_price": breakdown["unit_price"],
                    "subtotal": breakdown["subtotal"],
                    **{k: v for k, v in breakdown.items() if k not in ("unit_price", "subtotal")},
                }
            )
            total_amount += breakdown["subtotal"]

        for (device_type, layer_type, _rule_id), totals in sorted(
            device_totals.items(), key=lambda kv: (str(kv[0][0]), kv[0][1], kv[0][2])
        ):
            rule = totals["rule"]
            total_quantity = totals["orders"]
            total_floor_count = totals["floors"]

            if rule.pricing_type == "fixed":  # pyright: ignore[reportGeneralTypeIssues]
                unit_price = Decimal(str(rule.unit_price or 0))
                multi_pricing_type = rule.multi_floor_pricing_type or "unified"  # pyright: ignore[reportGeneralTypeIssues]

                # 多层递增模式
                if (
                    layer_type == "multi"
                    and multi_pricing_type == "incremental"
                    and rule.additional_floor_price is not None  # pyright: ignore[reportGeneralTypeIssues]
                ):
                    additional_price = Decimal(str(rule.additional_floor_price or 0))  # pyright: ignore[reportGeneralTypeIssues]
                    # 递增：unit_price × order_count + additional_floor_price × (total_floor_count - order_count)
                    base_cost = total_quantity * unit_price
                    extra_floors = total_floor_count - total_quantity
                    if extra_floors < 0:
                        extra_floors = Decimal(0)
                    extra_cost = extra_floors * additional_price
                    subtotal = base_cost + extra_cost
                    items.append(
                        {
                            "device_type": device_type,
                            "layer_type": layer_type,
                            "quantity": total_floor_count,
                            "order_count": total_quantity,
                            "unit_price": unit_price,
                            "additional_floor_price": additional_price,
                            "multi_floor_pricing_type": "incremental",
                            "subtotal": subtotal,
                            "pricing_rule_id": rule.id,
                            "pricing_type": "fixed",
                        }
                    )
                else:
                    # 统一模式：按订单数量 × 单价（不区分楼层）
                    subtotal = total_quantity * unit_price
                    items.append(
                        {
                            "device_type": device_type,
                            "layer_type": layer_type,
                            "quantity": total_quantity,
                            "order_count": total_quantity,
                            "unit_price": unit_price,
                            "subtotal": subtotal,
                            "pricing_rule_id": rule.id,
                            "pricing_type": "fixed",
                        }
                    )
                total_amount += subtotal

            elif rule.pricing_type == "tiered":  # pyright: ignore[reportGeneralTypeIssues]
                # 阶梯结算：按阶梯单价计算（使用 total_floor_count 作为用量）
                # normalize_tiers 是唯一的归一化入口，非法形态会抛 TierFormatError
                tiers = normalize_tiers(rule.tiers) or []
                subtotal = self._calculate_tiered_price(total_floor_count, tiers)
                # 阶梯计价的 unit_price 显示为平均单价
                avg_unit_price = (
                    subtotal / total_floor_count if total_floor_count > 0 else Decimal(0)
                )
                items.append(
                    {
                        "device_type": device_type,
                        "layer_type": layer_type,
                        "quantity": total_floor_count,
                        "order_count": total_quantity,
                        "unit_price": avg_unit_price,
                        "subtotal": subtotal,
                        "pricing_rule_id": rule.id,
                        "pricing_type": "tiered",
                        "tiers": rule.tiers,
                    }
                )
                total_amount += subtotal

        return items, total_amount

    def _calculate_tiered_price(self, quantity: Decimal, tiers: List[Dict[str, Any]]) -> Decimal:
        """
        计算阶梯价格

        tiers 是经 normalize_tiers 归一化后的数组，格式示例：
        [
            {"min": 0, "max": 1000, "price": 10},
            {"min": 1001, "max": 5000, "price": 8},
            {"min": 5001, "max": null, "price": 5}
        ]
        """
        if not tiers:
            return Decimal(0)

        remaining = quantity
        total = Decimal(0)

        for tier in sorted(tiers, key=lambda x: x.get("min", 0)):
            if remaining <= 0:
                break

            tier_min = Decimal(str(tier.get("min", 0)))
            tier_max = tier.get("max")
            tier_price = Decimal(str(tier.get("price", 0)))

            if tier_max is not None:
                tier_max = Decimal(str(tier_max))
                tier_capacity = tier_max - tier_min + 1
            else:
                tier_capacity = remaining  # 无上限，使用剩余数量

            # 计算实际使用的数量（不能超过剩余数量）
            used = min(remaining, tier_capacity)
            total += used * tier_price
            remaining -= used

        return total

    async def _check_invoice_period_overlap(
        self, customer_id: int, period_start: date | datetime, period_end: date | datetime
    ) -> None:
        """周期去重（F5）：同客户已存在周期重叠的未取消结算单 → 拒绝生成。

        走既有索引 idx_invoice_customer_period (customer_id, period_start, period_end)。
        period_* 为 date（无时刻）时归一化为 UTC 日起/止——date 与 timestamptz
        列直接比较会按 UTC 00:00 解释，与 CST 业务日边界错位 8 小时。
        """
        period_start_dt = (
            period_start
            if isinstance(period_start, datetime)
            else local_date_to_utc_start(period_start.isoformat())
        )
        period_end_dt = (
            period_end
            if isinstance(period_end, datetime)
            else local_date_to_utc_end(period_end.isoformat())
        )
        result = await self.db.execute(
            select(Invoice.id, Invoice.invoice_no).where(
                Invoice.customer_id == customer_id,
                Invoice.deleted_at.is_(None),
                Invoice.status != "cancelled",
                Invoice.period_start <= period_end_dt,
                Invoice.period_end >= period_start_dt,
            )
        )
        existing = result.first()
        if existing is not None:
            raise ValueError(f"已存在同期结算单 {existing.invoice_no}（周期重叠），请勿重复生成")

    async def generate_invoice(
        self,
        customer_id: int,
        period_start: date | datetime,
        period_end: date | datetime,
        items: List[Dict[str, Any]],
        created_by: int,
        is_auto_generated: bool = False,
    ) -> Invoice:
        """
        生成结算单

        Args:
            customer_id: 客户 ID
            period_start: 结算周期开始
            period_end: 结算周期结束
            items: 结算项列表 [{'device_type': 'X', 'layer_type': 'single', 'quantity': 100, 'unit_price': 10}]
            created_by: 创建人 ID
            is_auto_generated: 是否自动生成

        Returns:
            Invoice
        """
        # 周期去重（F5）：同客户已存在周期重叠的未取消结算单 → 拒绝生成
        await self._check_invoice_period_overlap(customer_id, period_start, period_end)

        # 生成结算单号：INV-生成日期-客户ID-4位随机码
        # 日期按 CST 业务日（与 routes/billing/invoices.py 的批量导入规则一致）：
        # datetime.now() 在 UTC 16:00 后带次日日期
        random_code = "".join(random.choices(string.ascii_uppercase + string.digits, k=4))
        invoice_no = f"INV-{cst_today().strftime('%Y%m%d')}-{customer_id}-{random_code}"

        # 计算总金额：优先使用 item 中的 subtotal 字段（支持递增模式），回退到 quantity × unit_price
        total_amount = sum(
            Decimal(str(item.get("subtotal", 0)))
            if item.get("subtotal") is not None
            else Decimal(str(item["quantity"])) * Decimal(str(item["unit_price"]))
            for item in items
        )

        # 创建结算单
        # 结算账户快照：生成时取客户当前配置，扣款以此为准（客户后续改配置不影响已生成单）
        customer = await self._get_customer(customer_id)
        if not customer:
            raise ValueError("客户不存在")
        invoice = Invoice(
            invoice_no=invoice_no,
            customer_id=customer_id,
            settlement_account_id=customer.settlement_account_id,
            period_start=period_start,
            period_end=period_end,
            total_amount=total_amount,
            discount_amount=Decimal(0),
            status="draft",
            is_auto_generated=is_auto_generated,
            created_by=created_by,
        )
        self.db.add(invoice)
        await self.db.flush()

        # 创建结算单项
        for item in items:
            # subtotal/order_count 落库（F3）：多层递增/阶梯/包年下 quantity×unit_price
            # 不等于真实小计；显式传入的 items 可能无这两键 → None，展示层 COALESCE 兜底
            item_subtotal = item.get("subtotal")
            item_order_count = item.get("order_count")
            # multi_floor_pricing_type/additional_floor_price 冻结落库：计费规则后续
            # 变更不漂移已生成单的明细验算与详情公式；无该两键（unified/包年/手工）→ None
            item_mfp_type = item.get("multi_floor_pricing_type")
            item_afp = item.get("additional_floor_price")
            # pricing_rule_id 冻结落库：详情页「计费类型/计费规则」两列、tiers、
            # 包年分量均经 item.pricing_rule 关系取值；漏传则全库恒 NULL、两列显示「—」。
            # 无此键（手工 items/导入）→ None，前端 formatRuleDetail 走「—」分支
            invoice_item = InvoiceItem(
                invoice_id=invoice.id,
                # 包年明细的 device_type 为 NULL（InvoiceItem.device_type 可空、注释同义）。
                # 前端 JSON 序列化会丢弃 null 的键（曾把 null 清成 undefined），故用 get
                # 兜底；硬取 item["device_type"] 会对包年客户生成结算单直接 500。
                device_type=item.get("device_type"),
                layer_type=item.get("layer_type"),
                quantity=Decimal(str(item["quantity"])),
                unit_price=Decimal(str(item["unit_price"])),
                subtotal=Decimal(str(item_subtotal)) if item_subtotal is not None else None,
                order_count=int(item_order_count) if item_order_count is not None else None,
                multi_floor_pricing_type=item_mfp_type,
                additional_floor_price=Decimal(str(item_afp)) if item_afp is not None else None,
                pricing_rule_id=item.get("pricing_rule_id"),
                # 计费类型冻结落库：扣款口径（包年段不扣余额）据此判定，规则
                # 事后改 pricing_type 不影响已生成单。手工/导入 items 无该键 → None
                pricing_type=item.get("pricing_type"),
            )
            self.db.add(invoice_item)

        await self.db.commit()
        await self.db.refresh(invoice)

        return invoice

    def _apply_invoice_filters(
        self,
        stmt: Any,
        *,
        customer_id: Optional[int] = None,
        keyword: Optional[str] = None,
        status: Optional[str] = None,
        period_start: Optional[datetime] = None,
        period_end: Optional[datetime] = None,
        period_month: Optional[date] = None,
        industry_type: Optional[str] = None,
        erp_system: Optional[str] = None,
        manager_id: Optional[int] = None,
        sales_manager_id: Optional[int] = None,
        mine_user_id: Optional[int] = None,
    ) -> Any:
        """把列表与导出共用的筛选条件追加到 stmt（调用方已 inner join Customer）。

        抽出单一入口，保证「列表看到的」与「导出的」永远同一口径：新增筛选
        条件只改这里，避免导出漏条件、出现筛选后仍导出全量的割裂。
        """
        if customer_id:
            stmt = stmt.where(Invoice.customer_id == customer_id)
        if keyword:
            stmt = stmt.where(Customer.name.ilike(f"%{keyword}%"))
        if status:
            stmt = stmt.where(Invoice.status == status)
        if erp_system:
            # ERP 系统筛选：Customer.erp_system 存 ErpSystem.value，精确匹配（Customer 已 inner join）
            stmt = stmt.where(Customer.erp_system == erp_system)
        if manager_id:
            # 运营经理筛选：Customer 已 inner join，直接按外键过滤
            stmt = stmt.where(Customer.manager_id == manager_id)
        if sales_manager_id:
            # 销售经理筛选：同上
            stmt = stmt.where(Customer.sales_manager_id == sales_manager_id)
        if industry_type:
            # 行业筛选：经 CustomerProfile.industry_type_id 外键按 IndustryType.name 匹配，
            # 镜像 customers.py 筛选范式；CustomerProfile.customer_id 唯一，outerjoin 不产生重复行
            stmt = stmt.outerjoin(CustomerProfile, Customer.id == CustomerProfile.customer_id)
            stmt = stmt.outerjoin(IndustryType, CustomerProfile.industry_type_id == IndustryType.id)
            stmt = stmt.where(IndustryType.name == industry_type)
        if period_start:
            stmt = stmt.where(Invoice.period_start >= period_start)
        if period_end:
            stmt = stmt.where(Invoice.period_end <= period_end)
        if period_month:
            # 月份筛选 = 周期开始日落在该 CST 自然月内（[月初, 次月初)）。
            # 与列表「周期」列左端一致；跨月账期只归属开始月，不会在两个月重复出现，
            # 导出统计因此不会重复计数。
            month_start_utc, next_month_utc = _month_utc_bounds(period_month)
            stmt = stmt.where(
                Invoice.period_start >= month_start_utc,
                Invoice.period_start < next_month_utc,
            )
        if mine_user_id:
            stmt = stmt.where(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )
        return stmt

    async def get_invoices(
        self,
        customer_id: Optional[int] = None,
        keyword: Optional[str] = None,
        status: Optional[str] = None,
        period_start: Optional[datetime] = None,
        period_end: Optional[datetime] = None,
        period_month: Optional[date] = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: str = "",
        sort_order: str = "desc",
        industry_type: Optional[str] = None,
        erp_system: Optional[str] = None,
        manager_id: Optional[int] = None,
        sales_manager_id: Optional[int] = None,
        mine_user_id: Optional[int] = None,
    ) -> Tuple[List[Invoice], int]:
        """获取结算单列表（支持服务端排序）

        mine_user_id: 数据可见性约束（服务端强制）。非 None 时仅返回该用户
        （作为运营经理或销售经理）负责客户的结算单。
        period_month: 按周期开始日所在 CST 自然月筛选（如 2026-11）。
        """
        stmt = (
            select(Invoice)
            .options(
                selectinload(Invoice.items),
                selectinload(Invoice.customer),
                selectinload(Invoice.settlement_account),
            )
            .join(Customer, Invoice.customer_id == Customer.id)
            .where(Invoice.deleted_at.is_(None), Customer.deleted_at.is_(None))
        )
        stmt = self._apply_invoice_filters(
            stmt,
            customer_id=customer_id,
            keyword=keyword,
            status=status,
            period_start=period_start,
            period_end=period_end,
            period_month=period_month,
            industry_type=industry_type,
            erp_system=erp_system,
            manager_id=manager_id,
            sales_manager_id=sales_manager_id,
            mine_user_id=mine_user_id,
        )

        # 总数
        count_stmt = select(func.count()).select_from(stmt.subquery())
        total = (await self.db.execute(count_stmt)).scalar()

        # 排序字段映射（前端字段 -> SQLAlchemy 列表达式）
        sort_field_map = {
            "invoice_no": Invoice.invoice_no,
            "total_amount": Invoice.total_amount,
            "final_amount": Invoice.total_amount - (Invoice.discount_amount or 0),
            "created_at": Invoice.created_at,
        }

        if sort_by and sort_by in sort_field_map:
            order_expr = sort_field_map[sort_by]
            if sort_order == "asc":
                stmt = stmt.order_by(order_expr.asc(), Invoice.id.asc())
            else:
                stmt = stmt.order_by(order_expr.desc(), Invoice.id.asc())
        else:
            # 默认排序：按创建时间降序
            stmt = stmt.order_by(Invoice.created_at.desc(), Invoice.id.asc())

        # 分页
        stmt = stmt.offset((page - 1) * page_size).limit(page_size)

        result = await self.db.execute(stmt)
        invoices = result.scalars().unique().all()

        return list(invoices), total  # pyright: ignore[reportReturnType]

    async def get_invoices_for_export(
        self,
        customer_id: Optional[int] = None,
        keyword: Optional[str] = None,
        status: Optional[str] = None,
        period_month: Optional[date] = None,
        industry_type: Optional[str] = None,
        erp_system: Optional[str] = None,
        manager_id: Optional[int] = None,
        sales_manager_id: Optional[int] = None,
        mine_user_id: Optional[int] = None,
    ) -> List[Invoice]:
        """导出用结算单全量查询（无分页），与列表共用同一筛选口径。"""
        stmt = (
            select(Invoice)
            .options(selectinload(Invoice.customer))
            .join(Customer, Invoice.customer_id == Customer.id)
            .where(Invoice.deleted_at.is_(None), Customer.deleted_at.is_(None))
        )
        stmt = self._apply_invoice_filters(
            stmt,
            customer_id=customer_id,
            keyword=keyword,
            status=status,
            period_month=period_month,
            industry_type=industry_type,
            erp_system=erp_system,
            manager_id=manager_id,
            sales_manager_id=sales_manager_id,
            mine_user_id=mine_user_id,
        )
        result = await self.db.execute(stmt.order_by(Invoice.created_at.desc()))
        return list(result.scalars().unique().all())

    async def get_invoice_by_id(self, invoice_id: int) -> Optional[Invoice]:
        """获取结算单详情

        items 关联的 pricing_rule 一并预加载（F4：详情组装改读冻结快照，
        async 下不显式加载 relationship 会触发 lazy load → MissingGreenlet）。
        """
        result = await self.db.execute(
            select(Invoice)
            .options(
                selectinload(Invoice.items).selectinload(InvoiceItem.pricing_rule),
                selectinload(Invoice.customer),
                selectinload(Invoice.settlement_account),
            )
            .where(
                Invoice.id == invoice_id,
                Invoice.deleted_at.is_(None),
            )
        )
        return result.scalar_one_or_none()

    async def apply_discount(
        self,
        invoice_id: int,
        discount_amount: Decimal,
        discount_reason: str,
        discount_attachment: Optional[str] = None,
        applied_by: Optional[int] = None,
    ) -> Tuple[bool, str]:
        """应用减免

        减免金额为正数时从总额中扣除，为负数时为加价。
        每次修改都会更新 discount_applied_at 为当前时间（精确到秒），
        同时在 invoice_discount_histories 表中插入一条历史记录。

        允许状态：draft / pending_ops / pending_sales / pending_discount_approval。
        客户确认后（pending_customer 及之后）不允许再改减免，否则会绕过减免审批。

        在审批节点（pending_discount_approval）重新提交申请视为「重新申请」：
        同步清空减免审批三字段（审批人/审批时间/审批意见），待审批人重新审批。
        """
        invoice = await self.get_invoice_by_id(invoice_id)

        if not invoice:
            return False, "结算单不存在"

        if invoice.status not in _INVOICE_DISCOUNT_EDITABLE_STATUSES:
            return False, f"当前状态不能修改减免：{invoice.status}"

        if discount_amount == 0:  # pyright: ignore[reportGeneralTypeIssues]
            return False, "减免金额不能为 0"

        # 减免金额允许为负值（加价），不校验上限

        # 精确到秒的时间戳
        now_str = cst_now().strftime("%Y-%m-%d %H:%M:%S")

        invoice.discount_amount = discount_amount  # pyright: ignore[reportAttributeAccessIssue]
        invoice.discount_reason = discount_reason  # pyright: ignore[reportAttributeAccessIssue]
        invoice.discount_attachment = discount_attachment  # pyright: ignore[reportAttributeAccessIssue]
        invoice.discount_applied_at = now_str  # pyright: ignore[reportAttributeAccessIssue]
        # 重新提交申请：清空历史审批痕迹（审批人/审批时间/审批意见）
        invoice.discount_approver_id = None  # pyright: ignore[reportAttributeAccessIssue]
        invoice.discount_approved_at = None  # pyright: ignore[reportAttributeAccessIssue]
        invoice.discount_approval_comment = None  # pyright: ignore[reportAttributeAccessIssue]

        # 写入历史记录
        history = InvoiceDiscountHistory(
            invoice_id=invoice_id,
            discount_amount=discount_amount,
            discount_reason=discount_reason,
            discount_attachment=discount_attachment,
            applied_at=now_str,
            applied_by=applied_by,
        )
        self.db.add(history)

        await self.db.commit()

        return True, "减免应用成功"

    async def remove_discount(
        self, invoice_id: int, applied_by: Optional[int] = None
    ) -> Tuple[bool, str]:
        """移除减免（清空减免与减免审批痕迹）

        允许状态与 apply_discount 一致（draft / pending_ops / pending_sales /
        pending_discount_approval）。在 pending_discount_approval 移除视为撤回
        减免申请：按正向分流对称地退回确认节点，避免审批节点空转。
        写入一条金额为 0 的历史记录，保留原减免金额与原因供追溯。
        """
        invoice = await self.get_invoice_by_id(invoice_id)

        if not invoice:
            return False, "结算单不存在"

        if invoice.status not in _INVOICE_DISCOUNT_EDITABLE_STATUSES:
            return False, f"当前状态不能移除减免：{invoice.status}"

        old_amount = invoice.discount_amount
        if not old_amount:
            return False, "当前无减免信息"

        old_reason = invoice.discount_reason or "无说明"

        # 减免审批中移除 = 撤回申请：退回点与 reject_discount 的正向分流对称
        if invoice.status == "pending_discount_approval":
            customer = await self._get_customer(invoice.customer_id)  # pyright: ignore[reportArgumentType]
            invoice.status = self._discount_reject_revert_status(customer)  # pyright: ignore[reportAttributeAccessIssue]

        now_str = cst_now().strftime("%Y-%m-%d %H:%M:%S")

        invoice.discount_amount = Decimal(0)  # pyright: ignore[reportAttributeAccessIssue]
        invoice.discount_reason = None  # pyright: ignore[reportAttributeAccessIssue]
        invoice.discount_attachment = None  # pyright: ignore[reportAttributeAccessIssue]
        invoice.discount_applied_at = None  # pyright: ignore[reportAttributeAccessIssue]
        invoice.discount_approver_id = None  # pyright: ignore[reportAttributeAccessIssue]
        invoice.discount_approved_at = None  # pyright: ignore[reportAttributeAccessIssue]
        invoice.discount_approval_comment = None  # pyright: ignore[reportAttributeAccessIssue]

        history = InvoiceDiscountHistory(
            invoice_id=invoice_id,
            discount_amount=Decimal(0),
            discount_reason=f"移除减免（原 ¥{Decimal(old_amount):.2f}：{old_reason}）",
            discount_attachment=None,
            applied_at=now_str,
            applied_by=applied_by,
        )
        self.db.add(history)

        await self.db.commit()

        return True, "减免已移除"

    async def update_settlement_account(
        self, invoice_id: int, settlement_account_id: Optional[int]
    ) -> Tuple[bool, str]:
        """修改结算单的结算账户（代扣余额对象）

        仅审批流中（draft/pending_ops/pending_sales/pending_discount_approval/
        pending_customer）可修改；客户确认后锁定（扣款以快照为准）。传 None 表示清空=用客户自身余额。

        Returns:
            (success, message)
        """
        invoice = await self.get_invoice_by_id(invoice_id)

        if not invoice:
            return False, "结算单不存在"

        if invoice.status not in (
            "draft",
            "pending_ops",
            "pending_sales",
            "pending_discount_approval",
            "pending_customer",
        ):
            return False, "客户确认后不可修改结算账户"

        # 自引用校验：结算账户不能为结算单所属客户自身（等价 null 但易误操作）
        if settlement_account_id is not None:
            if settlement_account_id == invoice.customer_id:
                return False, "结算账户不能为客户自身"
            account = await self._get_customer(settlement_account_id)
            if not account:
                return False, "结算账户客户不存在"

        invoice.settlement_account_id = settlement_account_id  # pyright: ignore[reportAttributeAccessIssue]
        await self.db.commit()

        return True, "结算账户修改成功"

    def _route_to_approval_or_customer(self, invoice: Invoice) -> None:
        """即将进入客户确认阶段：有减免申请则先进审批节点，否则直接待客户确认。"""
        target = (
            "pending_discount_approval"
            if invoice.discount_amount and invoice.discount_amount != 0  # pyright: ignore[reportGeneralTypeIssues]
            else "pending_customer"
        )
        invoice.status = target  # pyright: ignore[reportAttributeAccessIssue]

    def _discount_reject_revert_status(self, customer: Optional[Customer]) -> str:
        """驳回退回点：与 submit_invoice 正向分流对称。

        对账+有销售经理→pending_sales；对账仅有运营经理→pending_ops；
        其余（不对账/防御）→draft。
        """
        if customer is not None and customer.require_reconciliation is True:  # pyright: ignore[reportGeneralTypeIssues]
            if customer.sales_manager_id:  # pyright: ignore[reportGeneralTypeIssues]
                return "pending_sales"
            if customer.manager_id:  # pyright: ignore[reportGeneralTypeIssues]
                return "pending_ops"
        return "draft"

    async def approve_discount(
        self, invoice_id: int, user_id: int, comment: Optional[str] = None
    ) -> Tuple[bool, str]:
        """减免审批通过：pending_discount_approval → pending_customer。

        审批意见可选。审批通过后不再允许修改减免（apply_discount 收紧状态）。
        """
        invoice = await self.get_invoice_by_id(invoice_id)

        if not invoice:
            return False, "结算单不存在"

        if invoice.status != "pending_discount_approval":  # pyright: ignore[reportGeneralTypeIssues]
            return False, f"当前状态不能审批：{invoice.status}"

        invoice.status = "pending_customer"  # pyright: ignore[reportAttributeAccessIssue]
        invoice.discount_approver_id = user_id  # pyright: ignore[reportAttributeAccessIssue]
        invoice.discount_approved_at = cst_now().strftime("%Y-%m-%d %H:%M:%S")  # pyright: ignore[reportAttributeAccessIssue]
        if comment is not None:
            invoice.discount_approval_comment = comment  # pyright: ignore[reportAttributeAccessIssue]

        await self.db.commit()
        return True, "减免审批通过"

    async def reject_discount(
        self, invoice_id: int, user_id: int, comment: str
    ) -> Tuple[bool, str]:
        """减免审批驳回：pending_discount_approval → 退回点（默认 pending_sales）。

        驳回理由必填。退回点与 submit_invoice 正向分流对称：
        对账+有销售经理→pending_sales；对账仅有运营经理→pending_ops；其余→draft。
        """
        if not comment or not comment.strip():
            return False, "驳回必须填写理由"

        invoice = await self.get_invoice_by_id(invoice_id)

        if not invoice:
            return False, "结算单不存在"

        if invoice.status != "pending_discount_approval":  # pyright: ignore[reportGeneralTypeIssues]
            return False, f"当前状态不能驳回：{invoice.status}"

        customer = await self._get_customer(invoice.customer_id)  # pyright: ignore[reportArgumentType]
        revert = self._discount_reject_revert_status(customer)
        invoice.status = revert  # pyright: ignore[reportAttributeAccessIssue]
        invoice.discount_approver_id = user_id  # pyright: ignore[reportAttributeAccessIssue]
        invoice.discount_approved_at = cst_now().strftime("%Y-%m-%d %H:%M:%S")  # pyright: ignore[reportAttributeAccessIssue]
        invoice.discount_approval_comment = comment.strip()  # pyright: ignore[reportAttributeAccessIssue]

        await self.db.commit()
        return (
            True,
            f"减免已驳回，退回至{ {'pending_sales': '销售确认', 'pending_ops': '运营确认', 'draft': '草稿'}[revert] }",
        )

    async def submit_invoice(self, invoice_id: int, approver_id: int) -> Tuple[bool, str]:
        """提交结算单（进入确认阶段）

        新流程（按客户「是否对账」开关分流）：
        - 对账（require_reconciliation=True）：走完整确认流程
          - 有运营经理：draft → pending_ops
          - 无运营经理但有销售经理：draft → pending_sales（跳过运营确认）
          - 两者均无（防御，保存客户时已拦截）：draft → 客户确认前分流
        - 不对账（NULL/False，默认）：跳过运营/商务经理确认，
          draft → 客户确认前分流
        - 客户确认前分流（_route_to_approval_or_customer）：有减免申请
          （discount_amount ≠ 0）→ pending_discount_approval，否则 → pending_customer
        """
        invoice = await self.get_invoice_by_id(invoice_id)

        if not invoice:
            return False, "结算单不存在"

        if invoice.status != "draft":  # pyright: ignore[reportGeneralTypeIssues]
            return False, f"当前状态不能提交：{invoice.status}"

        # 查询客户的「是否对账」配置，作为跳过经理确认的显式开关
        customer = await self._get_customer(invoice.customer_id)  # pyright: ignore[reportArgumentType]
        require_recon = (  # pyright: ignore[reportGeneralTypeIssues]
            customer is not None and customer.require_reconciliation is True
        )
        if require_recon:
            # 走完整确认流程（开对账时经理非空已由客户保存校验保证）
            if customer and customer.manager_id:  # pyright: ignore[reportGeneralTypeIssues]
                invoice.status = "pending_ops"  # pyright: ignore[reportAttributeAccessIssue]
            elif customer and customer.sales_manager_id:  # pyright: ignore[reportGeneralTypeIssues]
                # 未指定运营经理，跳过运营确认直接待销售经理确认
                invoice.status = "pending_sales"  # pyright: ignore[reportAttributeAccessIssue]
            else:
                # 防御：开对账但经理被清空（不应发生，保存时已拦截）→ 降级直接待客户确认
                self._route_to_approval_or_customer(invoice)
        else:
            # 不对账：跳过运营/商务经理确认，直接待客户确认
            self._route_to_approval_or_customer(invoice)

        invoice.approver_id = approver_id  # pyright: ignore[reportAttributeAccessIssue]
        invoice.approved_at = cst_now().strftime("%Y-%m-%d %H:%M:%S")  # pyright: ignore[reportAttributeAccessIssue]

        await self.db.commit()

        return True, "提交成功"

    async def confirm_ops(self, invoice_id: int, user_id: int) -> Tuple[bool, str]:
        """运营经理确认（第一步）

        pending_ops → pending_sales（客户指定了销售经理时）
        pending_ops → pending_customer（客户未指定销售经理时，跳过销售确认）
        校验：操作人必须为该客户指定的运营经理（customer.manager_id）
        """
        invoice = await self.get_invoice_by_id(invoice_id)

        if not invoice:
            return False, "结算单不存在"

        if invoice.status != "pending_ops":  # pyright: ignore[reportGeneralTypeIssues]
            return False, f"当前状态不能进行运营经理确认：{invoice.status}"

        customer = await self._get_customer(invoice.customer_id)  # pyright: ignore[reportArgumentType]
        if not customer:
            return False, "客户不存在"

        if customer.manager_id != user_id:  # pyright: ignore[reportGeneralTypeIssues]
            return False, "您不是该客户指定的运营经理，无权确认"

        # 未指定销售经理的客户跳过销售确认，直接待客户确认
        if customer.sales_manager_id:  # pyright: ignore[reportGeneralTypeIssues]
            invoice.status = "pending_sales"  # pyright: ignore[reportAttributeAccessIssue]
        else:
            self._route_to_approval_or_customer(invoice)
        invoice.ops_confirmed_by = user_id  # pyright: ignore[reportAttributeAccessIssue]
        invoice.ops_confirmed_at = cst_now().strftime("%Y-%m-%d %H:%M:%S")  # pyright: ignore[reportAttributeAccessIssue]

        await self.db.commit()

        return True, "运营经理确认成功"

    async def confirm_sales(self, invoice_id: int, user_id: int) -> Tuple[bool, str]:
        """销售经理确认（第二步）

        pending_sales → pending_customer（无减免申请）
        pending_sales → pending_discount_approval（有减免申请，需先经减免审批）
        校验：操作人必须为该客户指定的销售经理（customer.sales_manager_id）
        """
        invoice = await self.get_invoice_by_id(invoice_id)

        if not invoice:
            return False, "结算单不存在"

        if invoice.status != "pending_sales":  # pyright: ignore[reportGeneralTypeIssues]
            return False, f"当前状态不能进行销售经理确认：{invoice.status}"

        customer = await self._get_customer(invoice.customer_id)  # pyright: ignore[reportArgumentType]
        if not customer:
            return False, "客户不存在"

        if customer.sales_manager_id != user_id:  # pyright: ignore[reportGeneralTypeIssues]
            return False, "您不是该客户指定的销售经理，无权确认"

        self._route_to_approval_or_customer(invoice)
        invoice.sales_confirmed_by = user_id  # pyright: ignore[reportAttributeAccessIssue]
        invoice.sales_confirmed_at = cst_now().strftime("%Y-%m-%d %H:%M:%S")  # pyright: ignore[reportAttributeAccessIssue]

        await self.db.commit()

        return True, "销售经理确认成功"

    async def rollback_invoice(
        self, invoice_id: int, user_id: int, comment: str
    ) -> Tuple[bool, str]:
        """回退至上一步审核（理由由路由层校验必填后传入）

        pending_ops → draft：操作人必须为该客户指定的运营经理；
        pending_sales → pending_ops：操作人必须为该客户指定的销售经理。
        仅改 status；ops_confirmed_*/sales_confirmed_* 等历史确认字段保留作审计轨迹。
        """
        invoice = await self.get_invoice_by_id(invoice_id)

        if not invoice:
            return False, "结算单不存在"

        target = _INVOICE_ROLLBACK_TARGETS.get(invoice.status)  # pyright: ignore[reportArgumentType]
        if target is None:
            return False, f"当前状态（{invoice.status}）不支持回退"

        customer = await self._get_customer(invoice.customer_id)  # pyright: ignore[reportArgumentType]
        if not customer:
            return False, "客户不存在"

        if invoice.status == "pending_ops":  # pyright: ignore[reportGeneralTypeIssues]
            if customer.manager_id != user_id:  # pyright: ignore[reportGeneralTypeIssues]
                return False, "您不是该客户指定的运营经理，无权回退"
        else:
            if customer.sales_manager_id != user_id:  # pyright: ignore[reportGeneralTypeIssues]
                return False, "您不是该客户指定的销售经理，无权回退"

        invoice.status = target  # pyright: ignore[reportAttributeAccessIssue]

        await self.db.commit()

        return True, "已回退至上一步"

    async def confirm_invoice(self, invoice_id: int, user_id: int) -> Tuple[bool, str]:
        """客户确认结算单（第三步，线下确认后线上录入）

        pending_customer → customer_confirmed → 自动扣款 → completed
        扣款失败时保持 customer_confirmed 状态，可调用 retry_deduction 重试
        """
        invoice = await self.get_invoice_by_id(invoice_id)

        if not invoice:
            return False, "结算单不存在"

        if invoice.status != "pending_customer":  # pyright: ignore[reportGeneralTypeIssues]
            return False, f"当前状态不能确认：{invoice.status}"

        invoice.status = "customer_confirmed"  # pyright: ignore[reportAttributeAccessIssue]
        invoice.customer_confirmed_at = cst_now().strftime("%Y-%m-%d %H:%M:%S")  # pyright: ignore[reportAttributeAccessIssue]
        invoice.customer_confirmed_by = user_id  # pyright: ignore[reportAttributeAccessIssue]
        # 先落库「客户已确认」再尝试扣款：扣款失败时该状态保留，可由 retry_deduction 重试
        await self.db.commit()

        # 自动执行扣款
        return await self._execute_deduction(invoice, user_id=user_id)

    async def retry_deduction(self, invoice_id: int, user_id: int = 1) -> Tuple[bool, str]:
        """重试扣款（扣款失败后手动重试）

        仅当状态为 customer_confirmed 时可执行
        """
        invoice = await self.get_invoice_by_id(invoice_id)

        if not invoice:
            return False, "结算单不存在"

        if invoice.status != "customer_confirmed":  # pyright: ignore[reportGeneralTypeIssues]
            return False, f"当前状态不能重试扣款：{invoice.status}"

        success, message = await self._execute_deduction(invoice, user_id=user_id)

        if success:
            return True, "重试扣款成功"
        else:
            # _execute_deduction 返回的 message 带有 "客户确认成功，但扣款失败：" 前缀
            # 对重试场景需要去掉该前缀
            clean_msg = message.replace("客户确认成功，但扣款失败：", "")
            return False, f"扣款失败：{clean_msg}"

    async def _execute_deduction(self, invoice: Invoice, user_id: int = 1) -> Tuple[bool, str]:
        """执行余额扣款（内部方法）

        customer_confirmed → completed（扣款成功）
        失败时保持 customer_confirmed
        """
        # 事务边界由 consume 自行收敛（见其实现），此处无需预先提交
        # B 口径：包年明细只作应收凭据、不扣余额；减免只冲抵应扣段
        deductible_amount, package_excluded_amount = _compute_deductible_amount(invoice)

        if deductible_amount <= 0:
            # 应扣为 0（纯包年单/减免覆盖应扣段）：不做结算账户校验、不写消费流水
            invoice.status = "completed"  # pyright: ignore[reportAttributeAccessIssue]
            invoice.completed_at = cst_now().strftime("%Y-%m-%d %H:%M:%S")  # pyright: ignore[reportAttributeAccessIssue]
            invoice.completed_by = user_id  # pyright: ignore[reportAttributeAccessIssue]
            await self.db.commit()
            if package_excluded_amount > 0:
                return True, f"客户确认成功，包年段 ¥{package_excluded_amount} 不扣余额，无需扣款"
            return True, "客户确认成功，应扣金额为 0，无需扣款"

        # 结算账户快照：生成/修改结算单时确定，扣款按快照执行；空=用自身余额
        deduct_customer_id = invoice.settlement_account_id or invoice.customer_id
        if invoice.settlement_account_id is not None:
            account = await self._get_customer(invoice.settlement_account_id)
            if not account:
                return False, "结算账户客户不存在"
        balance_service = BalanceService(BalanceRepository(self.db))
        try:
            success, message = await balance_service.consume(
                customer_id=deduct_customer_id,  # pyright: ignore[reportArgumentType]
                amount=deductible_amount,  # pyright: ignore[reportArgumentType]
                invoice_id=invoice.id,  # pyright: ignore[reportArgumentType]
            )
        except OperationalError:
            # 重试耗尽：consume 已记录诊断日志。此处降级为业务错误码，保持本方法的
            # Tuple[bool, str] 契约（不让数据库异常穿透成 500）；发票状态仍为
            # customer_confirmed，可由 retry_deduction 再次尝试
            return False, f"客户确认成功，但扣款失败：{_DB_BUSY_MESSAGE}"

        if not success:
            # 扣款失败，保持 customer_confirmed 状态
            return False, f"客户确认成功，但扣款失败：{message}"

        invoice.status = "completed"  # pyright: ignore[reportAttributeAccessIssue]
        invoice.completed_at = cst_now().strftime("%Y-%m-%d %H:%M:%S")  # pyright: ignore[reportAttributeAccessIssue]
        invoice.completed_by = user_id  # pyright: ignore[reportAttributeAccessIssue]
        await self.db.commit()

        return True, "客户确认成功，已自动完成扣款"

    async def _get_customer(self, customer_id: int) -> Optional[Customer]:
        """查询客户信息（内部方法）"""
        result = await self.db.execute(
            select(Customer).where(Customer.id == customer_id, Customer.deleted_at.is_(None))
        )
        return result.scalar_one_or_none()

    async def cancel_invoice(self, invoice_id: int, user_id: int) -> Tuple[bool, str]:
        """取消结算单"""
        invoice = await self.get_invoice_by_id(invoice_id)

        if not invoice:
            return False, "结算单不存在"

        # 草稿、待运营经理确认、待销售经理确认、待减免审批、待客户确认状态可以取消
        if invoice.status not in (
            "draft",
            "pending_ops",
            "pending_sales",
            "pending_discount_approval",
            "pending_customer",
        ):
            return False, f"当前状态不能取消：{invoice.status}"

        invoice.status = "cancelled"  # pyright: ignore[reportAttributeAccessIssue]
        invoice.cancelled_at = cst_now().strftime("%Y-%m-%d %H:%M:%S")  # pyright: ignore[reportAttributeAccessIssue]
        invoice.cancelled_by = user_id  # pyright: ignore[reportAttributeAccessIssue]

        await self.db.commit()

        return True, "取消成功"

    async def delete_invoice(self, invoice_id: int) -> bool:
        """删除结算单（软删除）"""
        invoice = await self.get_invoice_by_id(invoice_id)

        if not invoice:
            return False

        invoice.deleted_at = func.now()  # pyright: ignore[reportAttributeAccessIssue]
        await self.db.commit()

        return True

    async def batch_submit(
        self, invoice_ids: List[int], approver_id: int, scope_user_id: Optional[int] = None
    ) -> Dict[str, Any]:
        """批量提交结算单（draft → 按经理配置进入对应确认阶段）

        与 submit_invoice 的差别：逐条处理、单次事务提交、越权/状态不符的
        计入 skipped 而不中断。状态转移逻辑与 submit_invoice 保持一致
        （有运营经理→pending_ops；无运营有销售→pending_sales；都无→pending_customer）。

        Args:
            scope_user_id: 数据可见性约束（服务端强制）。非 None 时，非本人负责
                客户的结算单计入 skipped（reason="无权访问该结算单"）。

        Returns:
            {"success_count": int, "success_ids": [...], "skipped": [{"id": int, "reason": str}]}
        """
        success_ids: List[int] = []
        skipped: List[Dict[str, Any]] = []

        # 收敛调用方可能残留的 autobegin 事务（如 get_invoice_by_id 的 SELECT），
        # 否则 db.begin() 抛 InvalidRequestError（同 consume 的处理，见 :246）
        if self.db.in_transaction():
            await self.db.commit()

        async with self.db.begin():
            for invoice_id in invoice_ids:
                invoice = await self.get_invoice_by_id(invoice_id)
                if not invoice:
                    skipped.append({"id": invoice_id, "reason": "结算单不存在"})
                    continue
                if scope_user_id is not None and not (
                    invoice.customer
                    and (
                        invoice.customer.manager_id == scope_user_id
                        or invoice.customer.sales_manager_id == scope_user_id
                    )
                ):
                    skipped.append({"id": invoice_id, "reason": "无权访问该结算单"})
                    continue
                if invoice.status != "draft":  # pyright: ignore[reportGeneralTypeIssues]
                    skipped.append(
                        {"id": invoice_id, "reason": f"当前状态不可提交：{invoice.status}"}
                    )
                    continue

                customer = await self._get_customer(invoice.customer_id)  # pyright: ignore[reportArgumentType]
                if customer and customer.manager_id:  # pyright: ignore[reportGeneralTypeIssues]
                    invoice.status = "pending_ops"  # pyright: ignore[reportAttributeAccessIssue]
                elif customer and customer.sales_manager_id:  # pyright: ignore[reportGeneralTypeIssues]
                    invoice.status = "pending_sales"  # pyright: ignore[reportAttributeAccessIssue]
                else:
                    self._route_to_approval_or_customer(invoice)

                invoice.approver_id = approver_id  # pyright: ignore[reportAttributeAccessIssue]
                invoice.approved_at = cst_now().strftime("%Y-%m-%d %H:%M:%S")  # pyright: ignore[reportAttributeAccessIssue]
                success_ids.append(invoice_id)

        return {
            "success_count": len(success_ids),
            "success_ids": success_ids,
            "skipped": skipped,
        }

    async def batch_cancel(
        self, invoice_ids: List[int], user_id: int, scope_user_id: Optional[int] = None
    ) -> Dict[str, Any]:
        """批量取消结算单（draft/pending_* → cancelled）

        仅 draft/pending_ops/pending_sales/pending_discount_approval/pending_customer
        状态可取消，其余计入 skipped。单次事务提交，逐条 try/except 不中断。
        """
        success_ids: List[int] = []
        skipped: List[Dict[str, Any]] = []

        # 收敛调用方可能残留的 autobegin 事务（同 batch_submit）
        if self.db.in_transaction():
            await self.db.commit()

        async with self.db.begin():
            for invoice_id in invoice_ids:
                invoice = await self.get_invoice_by_id(invoice_id)
                if not invoice:
                    skipped.append({"id": invoice_id, "reason": "结算单不存在"})
                    continue
                if scope_user_id is not None and not (
                    invoice.customer
                    and (
                        invoice.customer.manager_id == scope_user_id
                        or invoice.customer.sales_manager_id == scope_user_id
                    )
                ):
                    skipped.append({"id": invoice_id, "reason": "无权访问该结算单"})
                    continue
                if invoice.status not in (  # pyright: ignore[reportGeneralTypeIssues]
                    "draft",
                    "pending_ops",
                    "pending_sales",
                    "pending_discount_approval",
                    "pending_customer",
                ):
                    skipped.append(
                        {"id": invoice_id, "reason": f"当前状态不可取消：{invoice.status}"}
                    )
                    continue

                invoice.status = "cancelled"  # pyright: ignore[reportAttributeAccessIssue]
                invoice.cancelled_at = cst_now().strftime("%Y-%m-%d %H:%M:%S")  # pyright: ignore[reportAttributeAccessIssue]
                invoice.cancelled_by = user_id  # pyright: ignore[reportAttributeAccessIssue]
                success_ids.append(invoice_id)

        return {
            "success_count": len(success_ids),
            "success_ids": success_ids,
            "skipped": skipped,
        }

    async def batch_delete(
        self, invoice_ids: List[int], scope_user_id: Optional[int] = None
    ) -> Dict[str, Any]:
        """批量删除结算单（软删除，无状态限制）

        单次事务提交，逐条 try/except 不中断。
        """
        success_ids: List[int] = []
        skipped: List[Dict[str, Any]] = []

        # 收敛调用方可能残留的 autobegin 事务（同 batch_submit）
        if self.db.in_transaction():
            await self.db.commit()

        async with self.db.begin():
            for invoice_id in invoice_ids:
                invoice = await self.get_invoice_by_id(invoice_id)
                if not invoice:
                    skipped.append({"id": invoice_id, "reason": "结算单不存在"})
                    continue
                if scope_user_id is not None and not (
                    invoice.customer
                    and (
                        invoice.customer.manager_id == scope_user_id
                        or invoice.customer.sales_manager_id == scope_user_id
                    )
                ):
                    skipped.append({"id": invoice_id, "reason": "无权访问该结算单"})
                    continue

                invoice.deleted_at = func.now()  # pyright: ignore[reportAttributeAccessIssue]
                success_ids.append(invoice_id)

        return {
            "success_count": len(success_ids),
            "success_ids": success_ids,
            "skipped": skipped,
        }

    async def get_customers_for_batch(
        self,
        pricing_type: Optional[str] = None,
        industry_type_ids: Optional[List[int]] = None,
        scale_levels: Optional[List[str]] = None,
        consume_levels: Optional[List[str]] = None,
        is_real_estate: Optional[bool] = None,
        mine_user_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """按条件查询匹配的客户列表（用于批量生成结算单预览）

        Args:
            pricing_type: 计费类型（fixed/tiered/package），通过 PricingRule 关联
            industry_type_ids: 行业类型 ID 列表
            scale_levels: 规模等级列表（S/A/B/C/D/E）
            consume_levels: 消费等级列表（C1-C6）
            is_real_estate: 是否房产客户
            mine_user_id: 数据可见性约束（服务端强制），非空时仅返回该用户负责的客户

        Returns:
            客户列表 [{ id, name, company_id, manager_id, sales_manager_id }]
        """
        from ..models.customers import CustomerProfile

        stmt = select(
            Customer.id,
            Customer.name,
            Customer.company_id,
            Customer.manager_id,
            Customer.sales_manager_id,
        ).where(Customer.deleted_at.is_(None), Customer.is_disabled.is_(False))

        if mine_user_id is not None:
            stmt = stmt.where(
                or_(
                    Customer.manager_id == mine_user_id,
                    Customer.sales_manager_id == mine_user_id,
                )
            )

        # 通过 PricingRule 关联筛选计费类型
        if pricing_type:
            stmt = stmt.where(
                Customer.id.in_(
                    select(PricingRule.customer_id).where(
                        PricingRule.deleted_at.is_(None),
                        PricingRule.pricing_type == pricing_type,
                    )
                )
            )

        # 是否房产客户
        if is_real_estate is not None:
            stmt = stmt.where(Customer.is_real_estate.is_(is_real_estate))

        # 通过 CustomerProfile 关联筛选行业/规模/消费等级
        needs_profile_join = any([industry_type_ids, scale_levels, consume_levels])
        if needs_profile_join:
            stmt = stmt.outerjoin(CustomerProfile, Customer.id == CustomerProfile.customer_id)
            if industry_type_ids:
                stmt = stmt.where(CustomerProfile.industry_type_id.in_(industry_type_ids))
            if scale_levels:
                stmt = stmt.where(CustomerProfile.scale_level.in_(scale_levels))
            if consume_levels:
                stmt = stmt.where(CustomerProfile.consume_level.in_(consume_levels))

        result = await self.db.execute(stmt)
        rows = result.all()

        return [
            {
                "id": row.id,
                "name": row.name,
                "company_id": row.company_id,
                "manager_id": row.manager_id,
                "sales_manager_id": row.sales_manager_id,
            }
            for row in rows
        ]

    async def generate_invoices_batch(
        self,
        pricing_type: Optional[str] = None,
        industry_type_ids: Optional[List[int]] = None,
        scale_levels: Optional[List[str]] = None,
        consume_levels: Optional[List[str]] = None,
        is_real_estate: Optional[bool] = None,
        period_start: Optional[datetime] = None,
        period_end: Optional[datetime] = None,
        created_by: int = 1,
        mine_user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """批量生成结算单

        为每个匹配的客户独立生成一张结算单（状态 draft）。
        跳过无用量数据/无计费规则的客户（未指定经理的客户正常生成，
        提交时自动跳过缺失经理的确认步骤）。

        Args:
            mine_user_id: 数据可见性约束（服务端强制），非空时仅生成该用户负责客户的结算单

        Returns:
            {
                "success_count": int,
                "skipped": [{"customer_id": int, "name": str, "reason": str}],
                "generated": [{"customer_id": int, "name": str, "invoice_id": int, "invoice_no": str, "total_amount": float}]
            }
        """
        customers = await self.get_customers_for_batch(
            pricing_type=pricing_type,
            industry_type_ids=industry_type_ids,
            scale_levels=scale_levels,
            consume_levels=consume_levels,
            is_real_estate=is_real_estate,
            mine_user_id=mine_user_id,
        )

        generated: List[Dict[str, Any]] = []
        skipped: List[Dict[str, Any]] = []

        for cust in customers:
            # 计算结算明细
            items: List[Dict[str, Any]] = []
            total_amount = Decimal(0)
            calc_error: Optional[str] = None
            try:
                items, total_amount = await self.calculate_items_from_rules(
                    customer_id=cust["id"],
                    period_start=period_start,  # pyright: ignore[reportArgumentType]
                    period_end=period_end,  # pyright: ignore[reportArgumentType]
                )
            except Exception as e:
                calc_error = str(e) or e.__class__.__name__

            if not items:
                reason = await self._diagnose_batch_skip_reason(
                    customer_id=cust["id"],
                    period_start=period_start,  # pyright: ignore[reportArgumentType]
                    period_end=period_end,  # pyright: ignore[reportArgumentType]
                    error=calc_error,
                )
                skipped.append(
                    {
                        "customer_id": cust["id"],
                        "name": cust["name"],
                        "reason": reason,
                    }
                )
                continue

            # 生成结算单（状态 draft）
            # 周期去重（F5）在 generate_invoice 内执行，抛错时转为 skipped
            # （不阻断其它客户）
            try:
                invoice = await self.generate_invoice(
                    customer_id=cust["id"],
                    period_start=period_start,  # pyright: ignore[reportArgumentType]
                    period_end=period_end,  # pyright: ignore[reportArgumentType]
                    items=items,
                    created_by=created_by,
                    is_auto_generated=True,
                )
            except ValueError as e:
                skipped.append(
                    {
                        "customer_id": cust["id"],
                        "name": cust["name"],
                        "reason": str(e),
                    }
                )
                continue

            generated.append(
                {
                    "customer_id": cust["id"],
                    "name": cust["name"],
                    "invoice_id": invoice.id,
                    "invoice_no": invoice.invoice_no,
                    "total_amount": float(total_amount),
                }
            )

        return {
            "success_count": len(generated),
            "skipped": skipped,
            "generated": generated,
        }

    async def _diagnose_batch_skip_reason(
        self,
        customer_id: int,
        period_start: datetime,
        period_end: datetime,
        error: Optional[str] = None,
    ) -> str:
        """诊断批量生成跳过某客户的具体原因

        仅在 calculate_items_from_rules 返回空 items（或抛异常）时调用。
        过滤条件严格镜像 calculate_items_from_rules 内部的用量查询与规则查询，
        避免诊断口径与实际计算口径漂移。

        Args:
            customer_id: 客户 ID
            period_start: 结算周期开始
            period_end: 结算周期结束
            error: calculate_items_from_rules 抛出的异常信息（如有）

        Returns:
            具体跳过原因文案（计算异常 / 无用量 / 无生效规则 / 设备楼层类型不匹配）
        """
        from sqlalchemy import func as sa_func

        try:
            if error:
                return f"计费明细计算异常：{error}"

            # 1. 周期内是否有用量数据（镜像 calculate_items_from_rules 用量查询条件）
            usage_count = await self.db.scalar(
                select(sa_func.count())
                .select_from(DailyConsumption)
                .where(
                    DailyConsumption.customer_id == customer_id,
                    DailyConsumption.consumption_date >= period_start,
                    DailyConsumption.consumption_date <= period_end,
                )
            )
            if not usage_count:
                return "本周期内无用量数据"

            # 2. 周期内是否有生效的计费规则（镜像规则查询条件，含软删过滤）
            rule_count = await self.db.scalar(
                select(sa_func.count())
                .select_from(PricingRule)
                .where(
                    PricingRule.customer_id == customer_id,
                    PricingRule.effective_date <= period_end,
                    (PricingRule.expiry_date.is_(None)) | (PricingRule.expiry_date >= period_start),
                    PricingRule.deleted_at.is_(None),
                )
            )
            if not rule_count:
                return "本周期内无生效的计费规则（规则已过期或尚未生效）"

            # 3. 有用量且有生效规则但明细仍为空：设备/楼层类型无匹配规则
            return "有用量但设备/楼层类型无匹配的计费规则"
        except Exception as e:
            logger.warning(f"批量跳过原因诊断失败（customer_id={customer_id}）：{e}")
            return "跳过原因诊断失败"
