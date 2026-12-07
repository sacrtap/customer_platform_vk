"""Billing Service 单元测试 - 余额扣款与定价规则"""

import logging
import time
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from freezegun import freeze_time
from sqlalchemy.exc import OperationalError

from app.models.billing import (
    CustomerBalance,
    Invoice,
    InvoiceItem,
    PricingRule,
    RechargeRecord,
)
from app.models.customers import Customer
from app.services.billing import (
    BalanceService,
    InvoiceService,
    PricingService,
    _compute_deductible_amount,
)
from app.utils.timezone import (
    local_date_range_to_utc,
    local_date_to_utc_end,
    local_date_to_utc_start,
)

# ==================== Fixtures ====================


@pytest.fixture
def mock_db_session():
    """Mock 数据库会话"""
    session = MagicMock()
    session.execute = AsyncMock()
    # 默认查询结果：无同期结算单（F5 周期去重默认放行；需要命中的测试自行覆盖）
    _default_result = MagicMock()
    _default_result.first.return_value = None
    session.execute.return_value = _default_result
    session.add = MagicMock()
    session.flush = AsyncMock()
    session.commit = AsyncMock()
    session.refresh = AsyncMock()
    session.scalar = AsyncMock()
    # 默认无残留事务（调用方已自行提交的常规路径）；
    # consume 对残留事务的收敛行为由 TestBalanceService_ConsumeFailureRecovery 锁定
    session.in_transaction = MagicMock(return_value=False)
    return session


@pytest.fixture
def balance_service(mock_db_session):
    """创建 BalanceService 实例"""
    from unittest.mock import AsyncMock, MagicMock

    from app.repository import BalanceRepository

    mock_repo = MagicMock(spec=BalanceRepository)
    mock_repo.db = mock_db_session
    mock_repo.get_by_customer_id = AsyncMock(return_value=None)
    mock_repo.get_or_create = AsyncMock(return_value=None)
    return BalanceService(balance_repo=mock_repo)


@pytest.fixture
def pricing_service(mock_db_session):
    """创建 PricingService 实例"""
    from unittest.mock import MagicMock

    from app.repository import PricingRepository

    mock_repo = MagicMock(spec=PricingRepository)
    mock_repo.db = mock_db_session
    return PricingService(pricing_repo=mock_repo)


# ==================== Test BalanceService - Recharge ====================


class TestBalanceService_Recharge:
    """充值测试"""

    @pytest.mark.asyncio
    async def test_recharge_success(self, balance_service, mock_db_session):
        """测试充值成功"""
        # Mock 现有余额
        existing_balance = CustomerBalance(
            id=1,
            customer_id=100,
            real_amount=Decimal("1000.00"),
            bonus_amount=Decimal("200.00"),
            total_amount=Decimal("1200.00"),
        )
        mock_db_session.in_transaction = MagicMock(return_value=True)
        # 锁序 Customer → 余额行：第一次 scalar 取客户行锁，第二次取余额行锁
        mock_db_session.scalar.side_effect = [100, existing_balance]

        # 执行充值
        result = await balance_service.recharge(
            customer_id=100,
            real_amount=Decimal("500.00"),
            bonus_amount=Decimal("100.00"),
            operator_id=1,
            payment_proof="proof.pdf",
            remark="测试充值",
        )

        # 验证结果
        assert result is not None
        assert isinstance(result, RechargeRecord)
        assert result.real_amount == Decimal("500.00")
        assert result.bonus_amount == Decimal("100.00")
        # 业务归期默认取 CST 今天
        assert result.recharge_date is not None
        assert result.crm_payment_id is None

        # 验证余额更新
        assert existing_balance.real_amount == Decimal("1500.00")
        assert existing_balance.bonus_amount == Decimal("300.00")
        assert existing_balance.total_amount == Decimal("1800.00")

        # 事务由调用方持有：recharge 只 flush，不提交
        mock_db_session.flush.assert_awaited()
        mock_db_session.commit.assert_not_called()

    @pytest.mark.asyncio
    async def test_recharge_recalculates_total_amount(self, balance_service, mock_db_session):
        """测试充值后 total_amount 通过重算得到（而非累加），修正数据不一致场景"""
        # 模拟 total_amount 与 real+bonus 不一致（如历史脏数据）
        existing_balance = CustomerBalance(
            id=1,
            customer_id=100,
            real_amount=Decimal("1000.00"),
            bonus_amount=Decimal("200.00"),
            total_amount=Decimal("9999.00"),  # 脏数据：不等于 1000+200=1200
        )
        mock_db_session.in_transaction = MagicMock(return_value=True)
        mock_db_session.scalar.side_effect = [100, existing_balance]

        # 充值 500 实充 + 100 赠金
        result = await balance_service.recharge(
            customer_id=100,
            real_amount=Decimal("500.00"),
            bonus_amount=Decimal("100.00"),
            operator_id=1,
        )

        assert result is not None
        # real_amount = 1000 + 500 = 1500
        assert existing_balance.real_amount == Decimal("1500.00")
        # bonus_amount = 200 + 100 = 300
        assert existing_balance.bonus_amount == Decimal("300.00")
        # total_amount = 重算(1500 + 300) = 1800，而非脏数据累加(9999 + 500 + 100 = 10599)
        assert existing_balance.total_amount == Decimal("1800.00")

    @pytest.mark.asyncio
    async def test_recharge_creates_balance_if_not_exists(self, balance_service, mock_db_session):
        """测试充值时如果余额不存在则自动创建"""
        # Mock 返回新创建的余额
        new_balance = CustomerBalance(
            id=1,
            customer_id=200,
            real_amount=Decimal("0.00"),
            bonus_amount=Decimal("0.00"),
            total_amount=Decimal("0.00"),
        )
        mock_db_session.in_transaction = MagicMock(return_value=True)
        mock_db_session.scalar.side_effect = [200, new_balance]

        # 执行充值
        result = await balance_service.recharge(
            customer_id=200,
            real_amount=Decimal("1000.00"),
            bonus_amount=Decimal("0.00"),
            operator_id=1,
        )

        # 验证结果
        assert result is not None
        assert result.real_amount == Decimal("1000.00")
        # 余额行不存在时先做 ON CONFLICT 兜底插入，再对余额行加锁
        assert mock_db_session.execute.await_count == 1
        assert new_balance.total_amount == Decimal("1000.00")
        mock_db_session.commit.assert_not_called()

    @pytest.mark.asyncio
    async def test_recharge_zero_real_with_bonus(self, balance_service, mock_db_session):
        """测试实充为 0、仅赠送金额的充值（允许 real_amount=0）"""
        existing_balance = CustomerBalance(
            id=1,
            customer_id=100,
            real_amount=Decimal("500.00"),
            bonus_amount=Decimal("100.00"),
            total_amount=Decimal("600.00"),
        )
        mock_db_session.in_transaction = MagicMock(return_value=True)
        mock_db_session.scalar.side_effect = [100, existing_balance]

        result = await balance_service.recharge(
            customer_id=100,
            real_amount=Decimal("0"),  # 实充为 0
            bonus_amount=Decimal("200.00"),  # 仅赠送
            operator_id=1,
        )

        assert result is not None
        assert result.real_amount == Decimal("0.00")
        assert result.bonus_amount == Decimal("200.00")
        # 余额不变实充，赠金增加
        assert existing_balance.real_amount == Decimal("500.00")
        assert existing_balance.bonus_amount == Decimal("300.00")
        assert existing_balance.total_amount == Decimal("800.00")  # 500 + 300


# ==================== Test BalanceService - Recalculate ====================


class TestBalanceService_Recalculate:
    """余额重算测试"""

    @pytest.mark.asyncio
    async def test_recalculate_fixes_inconsistent_total(self, balance_service, mock_db_session):
        """测试重算修正不一致的 total_amount"""
        balance = CustomerBalance(
            id=1,
            customer_id=100,
            real_amount=Decimal("1000.00"),
            bonus_amount=Decimal("200.00"),
            total_amount=Decimal("9999.00"),  # 脏数据
        )
        balance_service.balance_repo.get_by_customer_id.return_value = balance

        result = await balance_service.recalculate_balance(100)

        assert result is not None
        assert result.total_amount == Decimal("1200.00")  # 1000 + 200
        mock_db_session.commit.assert_called()

    @pytest.mark.asyncio
    async def test_recalculate_no_change_when_consistent(self, balance_service, mock_db_session):
        """测试重算时数据已一致，不触发 commit"""
        balance = CustomerBalance(
            id=1,
            customer_id=100,
            real_amount=Decimal("1000.00"),
            bonus_amount=Decimal("200.00"),
            total_amount=Decimal("1200.00"),  # 已一致
        )
        balance_service.balance_repo.get_by_customer_id.return_value = balance

        result = await balance_service.recalculate_balance(100)

        assert result is not None
        assert result.total_amount == Decimal("1200.00")
        # 数据一致时不应该 commit
        mock_db_session.commit.assert_not_called()

    @pytest.mark.asyncio
    async def test_recalculate_balance_not_found(self, balance_service, mock_db_session):
        """测试余额不存在时返回 None"""
        balance_service.balance_repo.get_by_customer_id.return_value = None

        result = await balance_service.recalculate_balance(999)

        assert result is None

    @pytest.mark.asyncio
    async def test_recalculate_negative_balance(self, balance_service, mock_db_session):
        """测试重算负余额场景"""
        balance = CustomerBalance(
            id=1,
            customer_id=100,
            real_amount=Decimal("-500.00"),
            bonus_amount=Decimal("0.00"),
            total_amount=Decimal("0.00"),  # 脏数据：不等于 -500
        )
        balance_service.balance_repo.get_by_customer_id.return_value = balance

        result = await balance_service.recalculate_balance(100)

        assert result is not None
        assert result.total_amount == Decimal("-500.00")  # -500 + 0
        mock_db_session.commit.assert_called()


# ==================== Test BalanceService - Consume ====================


class TestBalanceService_Consume:
    """消费扣款测试"""

    @pytest.mark.asyncio
    async def test_consume_success_bonus_first(self, balance_service, mock_db_session):
        """测试消费扣款成功 - 先扣赠金"""
        # Mock 余额：有赠金
        balance = CustomerBalance(
            id=1,
            customer_id=100,
            real_amount=Decimal("1000.00"),
            bonus_amount=Decimal("500.00"),
            total_amount=Decimal("1500.00"),
            used_total=Decimal("0.00"),
            used_bonus=Decimal("0.00"),
            used_real=Decimal("0.00"),
        )

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = balance
        mock_db_session.execute.return_value = mock_result

        # Mock 事务上下文
        mock_db_context = AsyncMock()
        mock_db_context.__aenter__ = AsyncMock(return_value=None)
        mock_db_context.__aexit__ = AsyncMock(return_value=None)
        mock_db_session.begin.return_value = mock_db_context

        # 执行消费
        success, message = await balance_service.consume(
            customer_id=100,
            amount=Decimal("300.00"),
            invoice_id=1,
        )

        # 验证结果
        assert success is True
        assert message == "扣款成功"

        # 验证先扣赠金
        assert balance.bonus_amount == Decimal("200.00")  # 500 - 300
        assert balance.real_amount == Decimal("1000.00")  # 未动
        assert balance.used_bonus == Decimal("300.00")
        assert balance.used_real == Decimal("0.00")
        assert balance.used_total == Decimal("300.00")

    @pytest.mark.asyncio
    async def test_consume_exhaust_bonus_then_real(self, balance_service, mock_db_session):
        """测试消费扣款 - 赠金不足时扣实充"""
        balance = CustomerBalance(
            id=1,
            customer_id=100,
            real_amount=Decimal("1000.00"),
            bonus_amount=Decimal("100.00"),
            total_amount=Decimal("1100.00"),
        )

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = balance
        mock_db_session.execute.return_value = mock_result

        mock_db_context = AsyncMock()
        mock_db_context.__aenter__ = AsyncMock(return_value=None)
        mock_db_context.__aexit__ = AsyncMock(return_value=None)
        mock_db_session.begin.return_value = mock_db_context

        # 消费 500，先扣 100 赠金，再扣 400 实充
        success, message = await balance_service.consume(
            customer_id=100,
            amount=Decimal("500.00"),
        )

        assert success is True
        assert balance.bonus_amount == Decimal("0.00")
        assert balance.real_amount == Decimal("600.00")  # 1000 - 400
        assert balance.used_bonus == Decimal("100.00")
        assert balance.used_real == Decimal("400.00")

    @pytest.mark.asyncio
    async def test_consume_insufficient_balance_allows_negative(
        self, balance_service, mock_db_session
    ):
        """测试余额不足时允许扣款（欠费模式）— real_amount 变为负数"""
        balance = CustomerBalance(
            id=1,
            customer_id=100,
            real_amount=Decimal("100.00"),
            bonus_amount=Decimal("50.00"),
            total_amount=Decimal("150.00"),
        )

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = balance
        mock_db_session.execute.return_value = mock_result

        mock_db_context = AsyncMock()
        mock_db_context.__aenter__ = AsyncMock(return_value=None)
        mock_db_context.__aexit__ = AsyncMock(return_value=None)
        mock_db_session.begin.return_value = mock_db_context

        # 消费 200，超过余额 150
        success, message = await balance_service.consume(
            customer_id=100,
            amount=Decimal("200.00"),
        )

        # 余额不足时仍允许扣款，不再拦截
        assert success is True
        assert message == "扣款成功"

        # 赠金全部耗尽
        assert balance.bonus_amount == Decimal("0.00")
        # 实充变为负数（欠费 50）
        assert balance.real_amount == Decimal("-50.00")
        # 总余额为负
        assert balance.total_amount == Decimal("-50.00")
        assert balance.used_total == Decimal("200.00")
        assert balance.used_bonus == Decimal("50.00")
        assert balance.used_real == Decimal("150.00")

    @pytest.mark.asyncio
    async def test_consume_balance_not_found(self, balance_service, mock_db_session):
        """测试余额账户不存在"""
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_db_session.execute.return_value = mock_result

        mock_db_context = AsyncMock()
        mock_db_context.__aenter__ = AsyncMock(return_value=None)
        mock_db_context.__aexit__ = AsyncMock(return_value=None)
        mock_db_session.begin.return_value = mock_db_context

        success, message = await balance_service.consume(
            customer_id=999,
            amount=Decimal("100.00"),
        )

        assert success is False
        assert "不存在" in message

    @pytest.mark.asyncio
    async def test_consume_zero_balance_goes_negative(self, balance_service, mock_db_session):
        """测试余额为零时扣款 — 全部变为负数"""
        balance = CustomerBalance(
            id=1,
            customer_id=100,
            real_amount=Decimal("0.00"),
            bonus_amount=Decimal("0.00"),
            total_amount=Decimal("0.00"),
        )

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = balance
        mock_db_session.execute.return_value = mock_result

        mock_db_context = AsyncMock()
        mock_db_context.__aenter__ = AsyncMock(return_value=None)
        mock_db_context.__aexit__ = AsyncMock(return_value=None)
        mock_db_session.begin.return_value = mock_db_context

        success, message = await balance_service.consume(
            customer_id=100,
            amount=Decimal("500.00"),
        )

        assert success is True
        assert message == "扣款成功"
        assert balance.bonus_amount == Decimal("0.00")
        assert balance.real_amount == Decimal("-500.00")
        assert balance.total_amount == Decimal("-500.00")
        assert balance.used_real == Decimal("500.00")

    @pytest.mark.asyncio
    async def test_consume_bonus_covers_full_amount(self, balance_service, mock_db_session):
        """测试赠金完全覆盖消费 — 实充不动"""
        balance = CustomerBalance(
            id=1,
            customer_id=100,
            real_amount=Decimal("1000.00"),
            bonus_amount=Decimal("500.00"),
            total_amount=Decimal("1500.00"),
        )

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = balance
        mock_db_session.execute.return_value = mock_result

        mock_db_context = AsyncMock()
        mock_db_context.__aenter__ = AsyncMock(return_value=None)
        mock_db_context.__aexit__ = AsyncMock(return_value=None)
        mock_db_session.begin.return_value = mock_db_context

        success, message = await balance_service.consume(
            customer_id=100,
            amount=Decimal("300.00"),
        )

        assert success is True
        # 赠金扣 300，实充不动
        assert balance.bonus_amount == Decimal("200.00")
        assert balance.real_amount == Decimal("1000.00")
        assert balance.used_bonus == Decimal("300.00")
        assert balance.used_real == Decimal("0.00")


class TestBalanceService_ConsumeFailureRecovery:
    """消费扣款失败恢复路径测试

    consume 使用 AsyncRetrying 包装死锁恢复：最多 3 次尝试、仅对 OperationalError
    重试、每次尝试在独立的 db.begin() 事务边界内重放写入、重试耗尽后按原契约抛出。
    以下用例为该恢复路径提供测试锚点。
    """

    @staticmethod
    def _tx_context() -> AsyncMock:
        """构造一次独立事务的 begin() 上下文"""
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=None)
        ctx.__aexit__ = AsyncMock(return_value=None)
        return ctx

    @staticmethod
    def _operational_error(statement: str = "SELECT ... FOR UPDATE") -> OperationalError:
        """构造死锁类 OperationalError（statement, params, orig）"""
        return OperationalError(statement, {}, Exception("deadlock detected"))

    @pytest.mark.asyncio
    async def test_consume_retry_exhausted_raises_with_fresh_transaction_per_attempt(
        self, balance_service, mock_db_session, caplog
    ):
        """重试耗尽：OperationalError 持续触发直至放弃

        每次尝试都必须开启新的 begin() 事务边界；全部失败后抛出 OperationalError
        （而非返回失败元组），不留任何提交与消费记录，并记录诊断上下文。
        """
        mock_db_session.execute = AsyncMock(side_effect=self._operational_error())
        mock_db_session.begin = MagicMock(side_effect=[self._tx_context() for _ in range(3)])

        started = time.monotonic()
        with caplog.at_level(logging.ERROR):
            with pytest.raises(OperationalError):
                await balance_service.consume(
                    customer_id=100,
                    amount=Decimal("300.00"),
                    invoice_id=1,
                )
        elapsed = time.monotonic() - started

        # 重试有限：stop_after_attempt(3) → 3 次尝试后放弃，不会无限重试
        assert mock_db_session.execute.await_count == 3
        # 事务边界：每次重试都开启独立事务，不存在跨尝试复用的事务上下文
        assert mock_db_session.begin.call_count == 3
        # 并发安全语义：重试期间的每次读取都必须带行级锁，
        # 否则重试仍可能基于过期余额扣款（丢失更新）
        for call in mock_db_session.execute.await_args_list:
            assert "FOR UPDATE" in str(call.args[0])
        # 退避重试而非忙等：尝试之间存在真实等待（wait_exponential 下限 0.1s）
        assert elapsed >= 0.1
        # 不变量：失败路径不产生任何部分提交
        mock_db_session.commit.assert_not_called()
        # 不变量：放弃时不留下消费记录（所有写入随事务作废）
        mock_db_session.add.assert_not_called()
        # 错误契约：抛出原异常而非返回失败元组，并留下诊断上下文
        assert any("重试耗尽" in record.getMessage() for record in caplog.records)

    @pytest.mark.asyncio
    async def test_consume_recovers_after_transient_error_without_double_deduction(
        self, balance_service, mock_db_session
    ):
        """瞬时死锁恢复：首次尝试失败后在新事务边界内重试成功

        首次 SELECT FOR UPDATE 抛错时尚未进入写入阶段，重试重新读取余额并完成扣款；
        断言余额只被扣减一次，失败尝试不得留下写入痕迹。
        """
        balance = CustomerBalance(
            id=1,
            customer_id=100,
            real_amount=Decimal("1000.00"),
            bonus_amount=Decimal("500.00"),
            total_amount=Decimal("1500.00"),
        )
        ok_result = MagicMock()
        ok_result.scalar_one_or_none.return_value = balance

        mock_db_session.execute = AsyncMock(side_effect=[self._operational_error(), ok_result])
        mock_db_session.begin = MagicMock(side_effect=[self._tx_context() for _ in range(2)])

        success, message = await balance_service.consume(customer_id=100, amount=Decimal("300.00"))

        assert success is True
        assert message == "扣款成功"
        # 幂等：失败尝试未进入写入阶段，恢复后余额只被扣减一次
        assert balance.bonus_amount == Decimal("200.00")  # 500 - 300
        assert balance.real_amount == Decimal("1000.00")  # 未动
        assert balance.used_total == Decimal("300.00")
        assert mock_db_session.add.call_count == 1
        # 最终一致：恢复后恰好提交一次事务
        assert mock_db_session.commit.await_count == 1
        # 事务边界：2 次尝试 = 2 个独立事务，重试不复用已失败的事务
        assert mock_db_session.begin.call_count == 2
        assert mock_db_session.execute.await_count == 2

    @pytest.mark.asyncio
    async def test_consume_commit_failure_replays_write_in_fresh_transaction(
        self, balance_service, mock_db_session
    ):
        """部分写入路径：提交阶段失败后在新事务边界重放写入

        SELECT 与内存改写已完成、commit 抛 OperationalError 时整个事务作废；
        重试须在新的 begin() 边界内重新读取余额（此处模拟已回滚的初始值）并重建
        消费记录，不得把作废事务中的余额对象当作最终结果。
        """
        initial = Decimal("1000.00")
        initial_bonus = Decimal("500.00")
        rolled_back = CustomerBalance(
            id=1,
            customer_id=100,
            real_amount=initial,
            bonus_amount=initial_bonus,
            total_amount=Decimal("1500.00"),
        )
        # 第二次 SELECT 读到的是首次尝试已回滚后的数据
        reread = CustomerBalance(
            id=1,
            customer_id=100,
            real_amount=initial,
            bonus_amount=initial_bonus,
            total_amount=Decimal("1500.00"),
        )
        first_result, second_result = MagicMock(), MagicMock()
        first_result.scalar_one_or_none.return_value = rolled_back
        second_result.scalar_one_or_none.return_value = reread

        mock_db_session.execute = AsyncMock(side_effect=[first_result, second_result])
        mock_db_session.commit = AsyncMock(side_effect=[self._operational_error("COMMIT"), None])
        mock_db_session.begin = MagicMock(side_effect=[self._tx_context() for _ in range(2)])

        success, message = await balance_service.consume(customer_id=100, amount=Decimal("300.00"))

        assert success is True
        assert message == "扣款成功"
        # 不泄漏：最终结果来自重试事务重新读取的余额，而非作废事务中的对象
        assert reread.bonus_amount == Decimal("200.00")
        assert reread.real_amount == initial
        assert reread.used_total == Decimal("300.00")
        assert rolled_back is not reread
        # 每次尝试各重建一条消费记录：首次随事务作废，重试成功的那条才是最终结果
        assert mock_db_session.add.call_count == 2
        # 最终一致：首次提交失败、重试成功
        assert mock_db_session.commit.await_count == 2
        # 事务边界：首次提交失败后重试开启独立事务
        assert mock_db_session.begin.call_count == 2

    @pytest.mark.asyncio
    async def test_consume_settles_pending_transaction_before_opening_its_own(
        self, balance_service, mock_db_session
    ):
        """残留事务收敛：调用方遗留的 autobegin 事务不再触发 InvalidRequestError

        调用方（如 complete_invoice）常先执行 SELECT 而留下 autobegin 事务，此时
        db.begin() 会抛 InvalidRequestError —— 它不属于 OperationalError，既不会被
        重试也不会被降级，会直接穿透成 500。consume 必须先收敛该事务再开自己的事务。
        """
        order: list[str] = []
        balance = CustomerBalance(
            id=1,
            customer_id=100,
            real_amount=Decimal("1000.00"),
            bonus_amount=Decimal("0.00"),
            total_amount=Decimal("1000.00"),
        )
        ok_result = MagicMock()
        ok_result.scalar_one_or_none.return_value = balance

        def _begin():
            order.append("begin")
            return self._tx_context()

        mock_db_session.in_transaction = MagicMock(return_value=True)
        mock_db_session.execute = AsyncMock(return_value=ok_result)
        mock_db_session.commit = AsyncMock(side_effect=lambda *_: order.append("commit"))
        mock_db_session.begin = MagicMock(side_effect=_begin)

        success, message = await balance_service.consume(customer_id=100, amount=Decimal("300.00"))

        assert success is True
        assert message == "扣款成功"
        # 先收敛残留事务、再开启重试事务，最后提交扣款
        assert order == ["commit", "begin", "commit"]

    @pytest.mark.asyncio
    async def test_consume_opens_transaction_directly_when_nothing_pending(
        self, balance_service, mock_db_session
    ):
        """无残留事务时不产生多余的收敛提交（调用方已自行 commit 的常规路径）"""
        order: list[str] = []
        balance = CustomerBalance(
            id=1,
            customer_id=100,
            real_amount=Decimal("1000.00"),
            bonus_amount=Decimal("0.00"),
            total_amount=Decimal("1000.00"),
        )
        ok_result = MagicMock()
        ok_result.scalar_one_or_none.return_value = balance

        def _begin():
            order.append("begin")
            return self._tx_context()

        mock_db_session.in_transaction = MagicMock(return_value=False)
        mock_db_session.execute = AsyncMock(return_value=ok_result)
        mock_db_session.commit = AsyncMock(side_effect=lambda *_: order.append("commit"))
        mock_db_session.begin = MagicMock(side_effect=_begin)

        success, _ = await balance_service.consume(customer_id=100, amount=Decimal("300.00"))

        assert success is True
        # 直接开启事务，不再有额外提交
        assert order == ["begin", "commit"]


# ==================== Test BalanceService - Get Balance ====================


class TestBalanceService_GetBalance:
    """获取余额测试"""

    @pytest.mark.asyncio
    async def test_get_balance_by_customer_id(self, balance_service, mock_db_session):
        """测试获取客户余额"""
        balance = CustomerBalance(
            id=1,
            customer_id=100,
            total_amount=Decimal("5000.00"),
        )
        balance_service.balance_repo.get_by_customer_id.return_value = balance

        result = await balance_service.get_balance_by_customer_id(100)

        assert result is not None
        assert result.customer_id == 100
        assert result.total_amount == Decimal("5000.00")

    @pytest.mark.asyncio
    async def test_get_balance_not_found(self, balance_service, mock_db_session):
        """测试获取不存在的余额"""
        balance_service.balance_repo.get_by_customer_id.return_value = None

        result = await balance_service.get_balance_by_customer_id(999)

        assert result is None

    @pytest.mark.asyncio
    async def test_get_or_create_balance_existing(self, balance_service, mock_db_session):
        """测试获取或创建余额 - 已存在"""
        balance = CustomerBalance(id=1, customer_id=100, total_amount=Decimal("1000.00"))
        balance_service.balance_repo.get_or_create.return_value = balance

        result = await balance_service.get_or_create_balance(100)

        assert result is not None
        assert result.customer_id == 100

    @pytest.mark.asyncio
    async def test_get_or_create_balance_creates_new(self, balance_service, mock_db_session):
        """测试获取或创建余额 - 不存在时创建"""
        balance = CustomerBalance(id=1, customer_id=100, total_amount=Decimal("0.00"))
        balance_service.balance_repo.get_or_create.return_value = balance

        result = await balance_service.get_or_create_balance(100)

        assert result is not None
        assert result.customer_id == 100


# ==================== Test PricingService - Create Rule ====================


class TestPricingService_CreatePricingRule:
    """创建定价规则测试"""

    @pytest.mark.asyncio
    async def test_create_pricing_rule_success(self, pricing_service, mock_db_session):
        """测试创建定价规则成功"""
        # Mock 无冲突
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_db_session.execute.return_value = mock_result

        rule_data = {
            "customer_id": 100,
            "device_type": "camera",
            "layer_type": "living_room",
            "pricing_type": "fixed",
            "unit_price": Decimal("10.00"),
            "effective_date": local_date_to_utc_start("2026-01-01"),
            "expiry_date": local_date_to_utc_end("2026-12-31"),
            "created_by": 1,
        }

        result = await pricing_service.create_pricing_rule(rule_data)

        assert result is not None
        assert isinstance(result, PricingRule)
        assert result.customer_id == 100
        assert result.device_type == "camera"
        assert result.unit_price == Decimal("10.00")
        mock_db_session.commit.assert_called()

    @pytest.mark.asyncio
    async def test_create_pricing_rule_overlap_conflict(self, pricing_service, mock_db_session):
        """测试创建定价规则 - 有效期冲突"""
        existing_rule = PricingRule(
            id=1,
            customer_id=100,
            device_type="camera",
            layer_type="living_room",
            effective_date=local_date_to_utc_start("2026-01-01"),
            expiry_date=local_date_to_utc_end("2026-12-31"),
        )

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [existing_rule]
        mock_db_session.execute.return_value = mock_result

        rule_data = {
            "customer_id": 100,
            "device_type": "camera",
            "layer_type": "living_room",
            "pricing_type": "fixed",
            "unit_price": Decimal("10.00"),
            "effective_date": local_date_to_utc_start("2026-06-01"),  # 与现有规则重叠
            "expiry_date": local_date_to_utc_end("2027-06-30"),
            "created_by": 1,
        }

        with pytest.raises(ValueError, match="有效期存在重叠"):
            await pricing_service.create_pricing_rule(rule_data)

    @pytest.mark.asyncio
    async def test_create_pricing_rule_no_overlap_different_device(
        self, pricing_service, mock_db_session
    ):
        """测试创建定价规则 - 不同设备类型不冲突"""
        existing_rule = PricingRule(
            id=1,
            customer_id=100,
            device_type="camera",
            layer_type="living_room",
            effective_date=local_date_to_utc_start("2026-01-01"),
            expiry_date=local_date_to_utc_end("2026-12-31"),
        )

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [existing_rule]
        mock_db_session.execute.return_value = mock_result

        _rule_data = {  # noqa: F841
            "customer_id": 100,
            "device_type": "sensor",  # 不同设备
            "layer_type": "living_room",
            "pricing_type": "fixed",
            "unit_price": Decimal("5.00"),
            "effective_date": local_date_to_utc_start("2026-06-01"),
            "expiry_date": local_date_to_utc_end("2027-06-30"),
            "created_by": 1,
        }

        # 不会抛出异常，因为设备类型不同（实际逻辑会过滤）
        # 这里测试的是 overlap 检查逻辑本身
        # 由于 mock 返回了 existing_rule，但 device_type 不同
        # 实际代码中会先查询再检查，这里直接测试 _check_overlap
        pass  # 需要更精细的 mock

    @pytest.mark.asyncio
    async def test_create_package_rule_without_device_type(self, pricing_service, mock_db_session):
        """测试创建包年结算规则 - 不传 device_type/layer_type"""
        # Mock 无冲突
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        # Mock PackagePlan 查询返回 None（不填充 package_limits）
        mock_plan_result = MagicMock()
        mock_plan_result.scalar_one_or_none.return_value = None
        mock_db_session.execute.side_effect = [mock_result, mock_plan_result]

        rule_data = {
            "customer_id": 100,
            "pricing_type": "package",
            "package_type": "A",
            "effective_date": local_date_to_utc_start("2026-01-01"),
            "expiry_date": local_date_to_utc_end("2026-12-31"),
            "created_by": 1,
        }

        result = await pricing_service.create_pricing_rule(rule_data)

        assert result is not None
        assert isinstance(result, PricingRule)
        assert result.pricing_type == "package"
        assert result.package_type == "A"
        assert result.device_type is None
        assert result.layer_type is None
        mock_db_session.commit.assert_called()

    @pytest.mark.asyncio
    async def test_create_package_rule_overlap_conflict(self, pricing_service, mock_db_session):
        """测试创建包年结算规则 - 同一客户已有包年规则则冲突"""
        existing_package = PricingRule(
            id=2,
            customer_id=100,
            device_type=None,
            layer_type=None,
            pricing_type="package",
            package_type="A",
            effective_date=local_date_to_utc_start("2026-01-01"),
            expiry_date=local_date_to_utc_end("2026-12-31"),
        )

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [existing_package]
        mock_db_session.execute.return_value = mock_result

        rule_data = {
            "customer_id": 100,
            "pricing_type": "package",
            "package_type": "B",
            "effective_date": local_date_to_utc_start("2026-06-01"),  # 与现有包年规则重叠
            "expiry_date": local_date_to_utc_end("2027-06-30"),
            "created_by": 1,
        }

        with pytest.raises(ValueError, match="包年结算规则"):
            await pricing_service.create_pricing_rule(rule_data)


# ==================== Test PricingService - Update Rule ====================


class TestPricingService_UpdatePricingRule:
    """更新定价规则测试"""

    @pytest.mark.asyncio
    async def test_update_pricing_rule_success(self, pricing_service, mock_db_session):
        """测试更新定价规则成功"""
        existing_rule = PricingRule(
            id=1,
            customer_id=100,
            device_type="camera",
            layer_type="living_room",
            pricing_type="fixed",
            unit_price=Decimal("10.00"),
            effective_date=local_date_to_utc_start("2026-01-01"),
            expiry_date=local_date_to_utc_end("2026-12-31"),
        )

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = existing_rule
        # 第二次调用返回空（无冲突）
        mock_result.scalars.return_value.all.return_value = []
        mock_db_session.execute.return_value = mock_result

        update_data = {
            "unit_price": Decimal("15.00"),
        }

        result = await pricing_service.update_pricing_rule(1, update_data)

        assert result is not None
        assert result.unit_price == Decimal("15.00")
        mock_db_session.commit.assert_called()

    @pytest.mark.asyncio
    async def test_update_pricing_rule_not_found(self, pricing_service, mock_db_session):
        """测试更新不存在的定价规则"""
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_db_session.execute.return_value = mock_result

        result = await pricing_service.update_pricing_rule(999, {"unit_price": Decimal("15.00")})

        assert result is None
        mock_db_session.commit.assert_not_called()


# ==================== Test PricingService - Get Rules ====================


class TestPricingService_GetPricingRules:
    """获取定价规则列表测试"""

    @pytest.mark.asyncio
    async def test_get_pricing_rules_with_filters(self, pricing_service, mock_db_session):
        """测试获取定价规则 - 带筛选条件"""
        rules = [
            PricingRule(id=1, customer_id=100, device_type="camera", pricing_type="fixed"),
            PricingRule(id=2, customer_id=100, device_type="sensor", pricing_type="tiered"),
        ]

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = rules
        mock_result.scalar.return_value = 2  # count
        mock_db_session.execute.return_value = mock_result

        result_rules, total = await pricing_service.get_pricing_rules(
            customer_id=100,
            device_type="camera",
            page=1,
            page_size=20,
        )

        assert len(result_rules) == 2
        assert total == 2

    @pytest.mark.asyncio
    async def test_get_pricing_rules_empty(self, pricing_service, mock_db_session):
        """测试获取定价规则 - 无结果"""
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_result.scalar.return_value = 0
        mock_db_session.execute.return_value = mock_result

        result_rules, total = await pricing_service.get_pricing_rules(
            customer_id=999,
        )

        assert len(result_rules) == 0
        assert total == 0


# ==================== Test PricingService - Check Conflict ====================


class TestPricingService_CheckConflict:
    """定价规则冲突检查测试"""

    @pytest.mark.asyncio
    async def test_check_pricing_rule_conflict_has_conflict(self, pricing_service, mock_db_session):
        """测试检查定价规则冲突 - 存在冲突"""
        existing_rule = PricingRule(
            id=1,
            customer_id=100,
            device_type="camera",
            layer_type="living_room",
            effective_date=local_date_to_utc_start("2026-01-01"),
            expiry_date=local_date_to_utc_end("2026-12-31"),
        )

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [existing_rule]
        mock_db_session.execute.return_value = mock_result

        conflicts = await pricing_service.check_pricing_rule_conflict(
            customer_id=100,
            pricing_type="fixed",
            device_type="camera",
            layer_type="living_room",
            effective_date=local_date_to_utc_start("2026-06-01"),
            expiry_date=local_date_to_utc_end("2027-06-30"),
        )

        assert len(conflicts) == 1
        assert conflicts[0].id == 1

    @pytest.mark.asyncio
    async def test_check_pricing_rule_conflict_no_conflict(self, pricing_service, mock_db_session):
        """测试检查定价规则冲突 - 无冲突"""
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_db_session.execute.return_value = mock_result

        conflicts = await pricing_service.check_pricing_rule_conflict(
            customer_id=100,
            pricing_type="fixed",
            device_type="camera",
            layer_type="living_room",
            effective_date=local_date_to_utc_start("2027-01-01"),  # 在现有规则之后
            expiry_date=local_date_to_utc_end("2027-12-31"),
        )

        assert len(conflicts) == 0

    @pytest.mark.asyncio
    async def test_check_conflict_single_and_multi_has_conflict(
        self, pricing_service, mock_db_session
    ):
        """测试检查冲突 - single_and_multi 模式下存在冲突"""
        existing_single = PricingRule(
            id=1,
            customer_id=100,
            device_type="L",
            layer_type="single",
            effective_date=local_date_to_utc_start("2026-01-01"),
            expiry_date=local_date_to_utc_end("2026-12-31"),
        )

        # 第一次调用返回 single 冲突，第二次返回空（multi 无冲突）
        mock_result_single = MagicMock()
        mock_result_single.scalars.return_value.all.return_value = [existing_single]
        mock_result_multi = MagicMock()
        mock_result_multi.scalars.return_value.all.return_value = []

        mock_db_session.execute.side_effect = [mock_result_single, mock_result_multi]

        conflicts = await pricing_service.check_pricing_rule_conflict(
            customer_id=100,
            pricing_type="fixed",
            device_type="L",
            layer_type="single_and_multi",
            effective_date=local_date_to_utc_start("2026-06-01"),
            expiry_date=local_date_to_utc_end("2027-06-30"),
        )

        assert len(conflicts) == 1
        assert conflicts[0].id == 1

    @pytest.mark.asyncio
    async def test_check_conflict_single_and_multi_no_conflict(
        self, pricing_service, mock_db_session
    ):
        """测试检查冲突 - single_and_multi 模式下无冲突"""
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_db_session.execute.return_value = mock_result

        conflicts = await pricing_service.check_pricing_rule_conflict(
            customer_id=100,
            pricing_type="fixed",
            device_type="L",
            layer_type="single_and_multi",
            effective_date=local_date_to_utc_start("2027-01-01"),
            expiry_date=local_date_to_utc_end("2027-12-31"),
        )

        assert len(conflicts) == 0

    @pytest.mark.asyncio
    async def test_check_conflict_package_has_conflict(self, pricing_service, mock_db_session):
        """测试检查冲突 - 包年结算存在冲突（忽略设备/楼层类型）"""
        existing_package = PricingRule(
            id=9,
            customer_id=100,
            device_type=None,
            layer_type=None,
            pricing_type="package",
            package_type="A",
            effective_date=local_date_to_utc_start("2026-01-01"),
            expiry_date=local_date_to_utc_end("2026-12-31"),
        )

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [existing_package]
        mock_db_session.execute.return_value = mock_result

        # 包年结算冲突检查：只按 customer_id + pricing_type='package' + 有效期判断，
        # 不传 device_type 和 layer_type
        conflicts = await pricing_service.check_pricing_rule_conflict(
            customer_id=100,
            pricing_type="package",
            effective_date=local_date_to_utc_start("2026-06-01"),
            expiry_date=local_date_to_utc_end("2027-06-30"),
        )

        assert len(conflicts) == 1
        assert conflicts[0].id == 9

    @pytest.mark.asyncio
    async def test_check_conflict_package_no_conflict(self, pricing_service, mock_db_session):
        """测试检查冲突 - 包年结算无冲突（时间不重叠）"""
        existing_package = PricingRule(
            id=10,
            customer_id=100,
            device_type=None,
            layer_type=None,
            pricing_type="package",
            package_type="B",
            effective_date=local_date_to_utc_start("2026-01-01"),
            expiry_date=local_date_to_utc_end("2026-06-30"),
        )

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [existing_package]
        mock_db_session.execute.return_value = mock_result

        conflicts = await pricing_service.check_pricing_rule_conflict(
            customer_id=100,
            pricing_type="package",
            effective_date=local_date_to_utc_start("2027-01-01"),  # 在现有规则之后，无重叠
            expiry_date=local_date_to_utc_end("2027-12-31"),
        )

        assert len(conflicts) == 0


# ==================== Test PricingService - Create single_and_multi ====================


class TestPricingService_CreateSingleAndMulti:
    """创建单层+多层组合规则测试"""

    @pytest.mark.asyncio
    async def test_create_single_and_multi_success(self, pricing_service, mock_db_session):
        """测试创建 single_and_multi 规则 - 成功拆分为两条"""
        # Mock 无冲突
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_db_session.execute.return_value = mock_result

        rule_data = {
            "customer_id": 100,
            "device_type": "L",
            "layer_type": "single_and_multi",
            "pricing_type": "fixed",
            "unit_price": Decimal("10.00"),
            "effective_date": local_date_to_utc_start("2026-01-01"),
            "expiry_date": local_date_to_utc_end("2026-12-31"),
            "created_by": 1,
        }

        result = await pricing_service.create_pricing_rule(rule_data)

        assert result is not None
        assert isinstance(result, PricingRule)
        assert result.layer_type == "multi"
        assert result.multi_floor_pricing_type == "unified"
        # 应该 commit 两次（single + multi）
        assert mock_db_session.commit.call_count == 2
        # 应该 add 两次
        assert mock_db_session.add.call_count == 2

    @pytest.mark.asyncio
    async def test_create_single_and_multi_with_incremental_fields(
        self, pricing_service, mock_db_session
    ):
        """测试创建 multi + incremental 规则"""
        # Mock 无冲突
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_db_session.execute.return_value = mock_result

        rule_data = {
            "customer_id": 100,
            "device_type": "L",
            "layer_type": "multi",
            "pricing_type": "fixed",
            "unit_price": Decimal("5.00"),
            "multi_floor_pricing_type": "incremental",
            "additional_floor_price": Decimal("6.00"),
            "effective_date": local_date_to_utc_start("2026-01-01"),
            "expiry_date": local_date_to_utc_end("2026-12-31"),
            "created_by": 1,
        }

        result = await pricing_service.create_pricing_rule(rule_data)

        assert result is not None
        assert result.layer_type == "multi"
        assert result.multi_floor_pricing_type == "incremental"
        assert result.additional_floor_price == Decimal("6.00")
        mock_db_session.commit.assert_called()


# ==================== Test InvoiceService - Calculate Items with Incremental ====================


def _build_rule(
    rule_id,
    pricing_type,
    *,
    device_type=None,
    layer_type=None,
    effective_date="2026-01-01",
    expiry_date=None,
    created_at=datetime(2026, 1, 1),
    **fields,
):
    """构造带有效期/创建时间的规则 mock（分段计费依赖这三列）"""
    rule = MagicMock(spec=PricingRule)
    rule.id = rule_id
    rule.pricing_type = pricing_type
    rule.device_type = device_type
    rule.layer_type = layer_type
    rule.effective_date = local_date_to_utc_start(effective_date)
    rule.expiry_date = local_date_to_utc_end(expiry_date) if expiry_date else None
    rule.created_at = created_at
    for key, value in fields.items():
        setattr(rule, key, value)
    return rule


def _usage_row(device_type, layer_type, order_count, floor_count=None):
    """构造段内用量行（列名与 SQL 聚合别名一致）"""
    row = MagicMock()
    row.device_type = device_type
    row.layer_type = layer_type
    row.total_quantity = order_count
    row.total_floor_count = floor_count if floor_count is not None else order_count
    return row


def _usage_result(rows):
    """构造用量查询结果"""
    result = MagicMock()
    result.all.return_value = rows
    return result


def _rules_result(rules):
    """构造规则查询结果"""
    result = MagicMock()
    result.scalars.return_value.all.return_value = rules
    return result


class TestInvoiceService_CalculateItemsIncremental:
    """结算单明细计算测试 - 递增模式"""

    @pytest.fixture
    def invoice_service(self, mock_db_session):
        """创建 InvoiceService 实例"""
        from unittest.mock import MagicMock

        from app.repository import InvoiceRepository, PricingRepository

        mock_invoice_repo = MagicMock(spec=InvoiceRepository)
        mock_invoice_repo.db = mock_db_session
        mock_pricing_repo = MagicMock(spec=PricingRepository)
        mock_pricing_repo.db = mock_db_session
        from app.services.billing import InvoiceService

        return InvoiceService(
            invoice_repo=mock_invoice_repo,
            pricing_repo=mock_pricing_repo,
        )

    @pytest.mark.asyncio
    async def test_calculate_items_fixed_incremental(self, invoice_service, mock_db_session):
        """测试结算明细计算 - 递增模式

        3层房源1套，单价5，其他层单价6 → 5×1 + 6×2 = 17
        """

        # Mock 用量查询结果
        usage_row = MagicMock()
        usage_row.device_type = "L"
        usage_row.layer_type = "multi"
        usage_row.total_quantity = 1  # order_count
        usage_row.total_floor_count = 3

        usage_result = MagicMock()
        usage_result.all.return_value = [usage_row]

        # Mock 规则查询结果
        mock_rule = MagicMock(spec=PricingRule)
        # 分段选规则依赖有效期/创建时间：单段（覆盖整期）路径需要真实日期
        mock_rule.effective_date = local_date_to_utc_start("2026-01-01")
        mock_rule.expiry_date = None
        mock_rule.created_at = datetime(2026, 1, 1)
        mock_rule.id = 1
        mock_rule.device_type = "L"
        mock_rule.layer_type = "multi"
        mock_rule.pricing_type = "fixed"
        mock_rule.unit_price = Decimal("5")
        mock_rule.multi_floor_pricing_type = "incremental"
        mock_rule.additional_floor_price = Decimal("6")

        rules_result = MagicMock()
        rules_result.scalars.return_value.all.return_value = [mock_rule]

        # execute 第一次返回用量，第二次返回规则
        mock_db_session.execute.side_effect = [usage_result, rules_result]

        items, total_amount = await invoice_service.calculate_items_from_rules(
            customer_id=100,
            period_start=local_date_range_to_utc("2026-01-01", "2026-01-31")[0],
            period_end=local_date_range_to_utc("2026-01-01", "2026-01-31")[1],
        )

        assert len(items) == 1
        item = items[0]
        assert item["multi_floor_pricing_type"] == "incremental"
        assert item["unit_price"] == Decimal("5")
        assert item["additional_floor_price"] == Decimal("6")
        assert item["subtotal"] == Decimal("17")
        assert item["quantity"] == Decimal("3")  # 楼层数（计价基准）
        assert item["order_count"] == Decimal("1")  # 单数
        assert total_amount == Decimal("17")

    @pytest.mark.asyncio
    async def test_calculate_items_fixed_unified_multi(self, invoice_service, mock_db_session):
        """测试结算明细计算 - 多层统一模式

        统一模式：按订单数量 × 单价（不区分楼层）
        订单数 2，总楼层数 6，单价 10 → 2 × 10 = 20
        """
        usage_row = MagicMock()
        usage_row.device_type = "L"
        usage_row.layer_type = "multi"
        usage_row.total_quantity = 2
        usage_row.total_floor_count = 6

        usage_result = MagicMock()
        usage_result.all.return_value = [usage_row]

        mock_rule = MagicMock(spec=PricingRule)
        # 分段选规则依赖有效期/创建时间：单段（覆盖整期）路径需要真实日期
        mock_rule.effective_date = local_date_to_utc_start("2026-01-01")
        mock_rule.expiry_date = None
        mock_rule.created_at = datetime(2026, 1, 1)
        mock_rule.id = 1
        mock_rule.device_type = "L"
        mock_rule.layer_type = "multi"
        mock_rule.pricing_type = "fixed"
        mock_rule.unit_price = Decimal("10")
        mock_rule.multi_floor_pricing_type = "unified"
        mock_rule.additional_floor_price = None

        rules_result = MagicMock()
        rules_result.scalars.return_value.all.return_value = [mock_rule]

        mock_db_session.execute.side_effect = [usage_result, rules_result]

        items, total_amount = await invoice_service.calculate_items_from_rules(
            customer_id=100,
            period_start=local_date_range_to_utc("2026-01-01", "2026-01-31")[0],
            period_end=local_date_range_to_utc("2026-01-01", "2026-01-31")[1],
        )

        assert len(items) == 1
        assert items[0]["subtotal"] == Decimal("20")
        assert items[0]["quantity"] == Decimal("2")  # 按订单数
        assert items[0]["order_count"] == Decimal("2")  # 统一模式 quantity 即单数
        assert total_amount == Decimal("20")

    @pytest.mark.asyncio
    async def test_calculate_items_tiered_has_order_count(self, invoice_service, mock_db_session):
        """测试结算明细计算 - 阶梯模式 item 同时带 order_count（单数）与 quantity（楼层数）

        order_count=150（单数），total_floor_count=200（楼层数，计价基准）
        tiers: 0-100 → 10, 101+ → 8 → 101×10 + 99×8 = 1802
        """
        usage_row = MagicMock()
        usage_row.device_type = "L"
        usage_row.layer_type = "multi"
        usage_row.total_quantity = 150  # order_count
        usage_row.total_floor_count = 200

        usage_result = MagicMock()
        usage_result.all.return_value = [usage_row]

        mock_rule = MagicMock(spec=PricingRule)
        # 分段选规则依赖有效期/创建时间：单段（覆盖整期）路径需要真实日期
        mock_rule.effective_date = local_date_to_utc_start("2026-01-01")
        mock_rule.expiry_date = None
        mock_rule.created_at = datetime(2026, 1, 1)
        mock_rule.id = 1
        mock_rule.device_type = "L"
        mock_rule.layer_type = "multi"
        mock_rule.pricing_type = "tiered"
        mock_rule.tiers = [
            {"min": 0, "max": 100, "price": 10},
            {"min": 101, "max": None, "price": 8},
        ]

        rules_result = MagicMock()
        rules_result.scalars.return_value.all.return_value = [mock_rule]

        mock_db_session.execute.side_effect = [usage_result, rules_result]

        items, total_amount = await invoice_service.calculate_items_from_rules(
            customer_id=100,
            period_start=local_date_range_to_utc("2026-01-01", "2026-01-31")[0],
            period_end=local_date_range_to_utc("2026-01-01", "2026-01-31")[1],
        )

        assert len(items) == 1
        item = items[0]
        assert item["order_count"] == Decimal("150")  # 单数
        assert item["quantity"] == Decimal("200")  # 楼层数（计价基准不变）
        assert item["subtotal"] == Decimal("1802")
        assert total_amount == Decimal("1802")

    @pytest.mark.asyncio
    async def test_calculate_items_package_rule(self, invoice_service, mock_db_session):
        """测试结算明细计算 - 限量包年规则（按用量计收 + 超量费用）

        base_fee=10000, limit_count=100, over_limit_unit_price=100
        total_quantity=5 (未超量)
        → usage_cost = 5 × (10000/100) = 5 × 100 = 500
        → over_limit_cost = 0
        → subtotal = 500
        """
        usage_row = MagicMock()
        usage_row.device_type = "X"
        usage_row.layer_type = "single"
        usage_row.total_quantity = 5
        usage_row.total_floor_count = 5

        usage_result = MagicMock()
        usage_result.all.return_value = [usage_row]

        mock_package = MagicMock(spec=PricingRule)
        # 分段选规则依赖有效期/创建时间：单段（覆盖整期）路径需要真实日期
        mock_package.effective_date = local_date_to_utc_start("2026-01-01")
        mock_package.expiry_date = None
        mock_package.created_at = datetime(2026, 1, 1)
        mock_package.id = 9
        mock_package.device_type = None
        mock_package.layer_type = None
        mock_package.pricing_type = "package"
        mock_package.package_type = "A"
        mock_package.package_limits = {
            "base_fee": 10000,
            "is_unlimited": False,
            "limit_count": 100,
            "over_limit_unit_price": 100,
        }
        mock_package.unit_price = None

        rules_result = MagicMock()
        rules_result.scalars.return_value.all.return_value = [mock_package]

        mock_db_session.execute.side_effect = [usage_result, rules_result]

        items, total_amount = await invoice_service.calculate_items_from_rules(
            customer_id=100,
            period_start=local_date_range_to_utc("2026-01-01", "2026-01-31")[0],
            period_end=local_date_range_to_utc("2026-01-01", "2026-01-31")[1],
        )

        assert len(items) == 1
        assert items[0]["pricing_rule_id"] == 9
        assert items[0]["device_type"] is None
        assert items[0]["layer_type"] is None
        assert items[0]["subtotal"] == Decimal("500")  # 5 × (10000/100) = 500
        assert items[0]["package_type"] == "limited"
        assert items[0]["limit_count"] == 100
        assert items[0]["over_limit_quantity"] == 0
        assert total_amount == Decimal("500")

    @pytest.mark.asyncio
    async def test_calculate_items_package_rule_priority_over_fixed(
        self, invoice_service, mock_db_session
    ):
        """测试结算明细计算 - 包年规则优先于固定规则

        限量套餐：base_fee=5000, limit_count=50, over_limit_unit_price=100
        total_quantity=3 (未超量)
        → usage_cost = 3 × (5000/50) = 3 × 100 = 300
        → over_limit_cost = 0
        → subtotal = 300
        """
        usage_row = MagicMock()
        usage_row.device_type = "L"
        usage_row.layer_type = "single"
        usage_row.total_quantity = 3
        usage_row.total_floor_count = 3

        usage_result = MagicMock()
        usage_result.all.return_value = [usage_row]

        mock_fixed = MagicMock(spec=PricingRule)
        # 分段选规则依赖有效期/创建时间：单段（覆盖整期）路径需要真实日期
        mock_fixed.effective_date = local_date_to_utc_start("2026-01-01")
        mock_fixed.expiry_date = None
        mock_fixed.created_at = datetime(2026, 1, 1)
        mock_fixed.id = 1
        mock_fixed.device_type = "L"
        mock_fixed.layer_type = "single"
        mock_fixed.pricing_type = "fixed"
        mock_fixed.unit_price = Decimal("10")

        mock_package = MagicMock(spec=PricingRule)
        # 分段选规则依赖有效期/创建时间：单段（覆盖整期）路径需要真实日期
        mock_package.effective_date = local_date_to_utc_start("2026-01-01")
        mock_package.expiry_date = None
        mock_package.created_at = datetime(2026, 1, 1)
        mock_package.id = 9
        mock_package.device_type = None
        mock_package.layer_type = None
        mock_package.pricing_type = "package"
        mock_package.package_type = "A"
        mock_package.package_limits = {
            "base_fee": 5000,
            "is_unlimited": False,
            "limit_count": 50,
            "over_limit_unit_price": 100,
        }
        mock_package.unit_price = None

        rules_result = MagicMock()
        rules_result.scalars.return_value.all.return_value = [mock_fixed, mock_package]

        mock_db_session.execute.side_effect = [usage_result, rules_result]

        items, total_amount = await invoice_service.calculate_items_from_rules(
            customer_id=100,
            period_start=local_date_range_to_utc("2026-01-01", "2026-01-31")[0],
            period_end=local_date_range_to_utc("2026-01-01", "2026-01-31")[1],
        )

        # 只生成一条包年明细，固定规则不参与计算
        assert len(items) == 1
        assert items[0]["pricing_rule_id"] == 9
        assert total_amount == Decimal("300")  # 3 × (5000/50) = 300

    @pytest.mark.asyncio
    async def test_calculate_items_package_rule_over_limit(self, invoice_service, mock_db_session):
        """测试结算明细计算 - 限量套餐超额场景（双重计费修复验证）

        base_fee=10000, limit_count=100, over_limit_unit_price=100
        total_quantity=120 (超出 20)
        → in_package_quantity = min(120, 100) = 100
        → usage_cost = 100 × (10000/100) = 100 × 100 = 10000
        → over_limit_quantity = 120 - 100 = 20
        → over_limit_cost = 20 × 100 = 2000
        → subtotal = 10000 + 2000 = 12000

        修复前（bug）：usage_cost = 120 × 100 = 12000，subtotal = 12000 + 2000 = 14000（多收 2000）
        """
        usage_row = MagicMock()
        usage_row.device_type = "X"
        usage_row.layer_type = "single"
        usage_row.total_quantity = 120
        usage_row.total_floor_count = 120

        usage_result = MagicMock()
        usage_result.all.return_value = [usage_row]

        mock_package = MagicMock(spec=PricingRule)
        # 分段选规则依赖有效期/创建时间：单段（覆盖整期）路径需要真实日期
        mock_package.effective_date = local_date_to_utc_start("2026-01-01")
        mock_package.expiry_date = None
        mock_package.created_at = datetime(2026, 1, 1)
        mock_package.id = 9
        mock_package.device_type = None
        mock_package.layer_type = None
        mock_package.pricing_type = "package"
        mock_package.package_type = "A"
        mock_package.package_limits = {
            "base_fee": 10000,
            "is_unlimited": False,
            "limit_count": 100,
            "over_limit_unit_price": 100,
        }
        mock_package.unit_price = None

        rules_result = MagicMock()
        rules_result.scalars.return_value.all.return_value = [mock_package]

        mock_db_session.execute.side_effect = [usage_result, rules_result]

        items, total_amount = await invoice_service.calculate_items_from_rules(
            customer_id=100,
            period_start=local_date_range_to_utc("2026-01-01", "2026-01-31")[0],
            period_end=local_date_range_to_utc("2026-01-01", "2026-01-31")[1],
        )

        assert len(items) == 1
        item = items[0]
        assert item["pricing_rule_id"] == 9
        assert item["package_type"] == "limited"
        assert item["in_package_quantity"] == 100
        assert item["over_limit_quantity"] == 20
        assert item["usage_cost"] == Decimal("10000")
        assert item["over_limit_cost"] == Decimal("2000")
        assert item["subtotal"] == Decimal("12000")
        assert total_amount == Decimal("12000")

    @pytest.mark.asyncio
    async def test_calculate_items_package_null_over_limit_price(
        self, invoice_service, mock_db_session
    ):
        """测试结算明细计算 - 超额单价为 NULL 时自动按 base_fee/limit_count 计算

        base_fee=10000, limit_count=100, over_limit_unit_price=None (自动)
        total_quantity=120 (超出 20)
        → over_limit_unit_price = 10000/100 = 100 (自动计算)
        → in_package_quantity = min(120, 100) = 100
        → usage_cost = 100 × 100 = 10000
        → over_limit_cost = 20 × 100 = 2000
        → subtotal = 10000 + 2000 = 12000
        """
        usage_row = MagicMock()
        usage_row.device_type = "X"
        usage_row.layer_type = "single"
        usage_row.total_quantity = 120
        usage_row.total_floor_count = 120

        usage_result = MagicMock()
        usage_result.all.return_value = [usage_row]

        mock_package = MagicMock(spec=PricingRule)
        # 分段选规则依赖有效期/创建时间：单段（覆盖整期）路径需要真实日期
        mock_package.effective_date = local_date_to_utc_start("2026-01-01")
        mock_package.expiry_date = None
        mock_package.created_at = datetime(2026, 1, 1)
        mock_package.id = 9
        mock_package.device_type = None
        mock_package.layer_type = None
        mock_package.pricing_type = "package"
        mock_package.package_type = "A"
        mock_package.package_limits = {
            "base_fee": 10000,
            "is_unlimited": False,
            "limit_count": 100,
            "over_limit_unit_price": None,  # NULL = 自动计算
        }
        mock_package.unit_price = None

        rules_result = MagicMock()
        rules_result.scalars.return_value.all.return_value = [mock_package]

        mock_db_session.execute.side_effect = [usage_result, rules_result]

        items, total_amount = await invoice_service.calculate_items_from_rules(
            customer_id=100,
            period_start=local_date_range_to_utc("2026-01-01", "2026-01-31")[0],
            period_end=local_date_range_to_utc("2026-01-01", "2026-01-31")[1],
        )

        assert len(items) == 1
        item = items[0]
        assert item["over_limit_unit_price"] == Decimal("100")  # 自动计算 = base_fee/limit_count
        assert item["over_limit_cost"] == Decimal("2000")
        assert item["subtotal"] == Decimal("12000")
        assert total_amount == Decimal("12000")

    @pytest.mark.asyncio
    async def test_calculate_items_package_expired_mid_period(
        self, invoice_service, mock_db_session
    ):
        """包年到期日落在账期内：包年段 + 后续定价段分别计费（哈尔滨舜嘉 1352 场景）

        包年 9980/年 有效至 CST 2026-11-20，定价 L 18/单 自 CST 2026-11-21 生效。
        11-01~11-20 包年 20 天 → 27.34 × 20 = 546.80
        11-21~11-30 定价 L/single 14 单 → 252、L/multi 1 单 2 层 → 18
        合计 816.80（修复前整期按包年 30 天 = 820.20）
        """
        package_rule = _build_rule(
            178,
            "package",
            effective_date="2025-11-21",
            expiry_date="2026-11-20",
            package_limits={"base_fee": 9980, "is_unlimited": True},
            unit_price=None,
        )
        fixed_single = _build_rule(
            302,
            "fixed",
            device_type="L",
            layer_type="single",
            effective_date="2026-11-21",
            unit_price=Decimal("18"),
            multi_floor_pricing_type="unified",
            additional_floor_price=None,
        )
        fixed_multi = _build_rule(
            303,
            "fixed",
            device_type="L",
            layer_type="multi",
            effective_date="2026-11-21",
            unit_price=Decimal("18"),
            multi_floor_pricing_type="unified",
            additional_floor_price=None,
        )

        mock_db_session.execute.side_effect = [
            _usage_result([_usage_row("L", "single", 19)]),  # 整期用量（非空即过）
            _rules_result([package_rule, fixed_single, fixed_multi]),
            # 段 1（11-01~11-20）：包年规则活跃，含包年占位行的 0 单
            _usage_result([_usage_row("L", "single", 19), _usage_row("package", "package", 0)]),
            # 段 2（11-21~11-30）：定价规则活跃
            _usage_result([_usage_row("L", "single", 14), _usage_row("L", "multi", 1, 2)]),
        ]

        items, total_amount = await invoice_service.calculate_items_from_rules(
            customer_id=1352,
            period_start=local_date_range_to_utc("2026-11-01", "2026-11-30")[0],
            period_end=local_date_range_to_utc("2026-11-01", "2026-11-30")[1],
        )

        assert len(items) == 3
        assert items[0]["pricing_rule_id"] == 178  # 包年明细排在最前
        by_rule = {item["pricing_rule_id"]: item for item in items}
        assert by_rule[178]["package_type"] == "unlimited"
        assert by_rule[178]["period_days"] == 20
        assert by_rule[178]["unit_price"] == Decimal("27.34")
        assert by_rule[178]["subtotal"] == Decimal("546.80")
        assert by_rule[302]["subtotal"] == Decimal("252")
        assert by_rule[303]["subtotal"] == Decimal("18")
        assert total_amount == Decimal("816.80")

    @pytest.mark.asyncio
    async def test_calculate_items_expired_package_excluded(self, invoice_service, mock_db_session):
        """完全过期的包年规则不参与计费：仅按定价规则生成一条明细

        包年 2026-10-31 到期（与 11 月账期无重叠，被重叠条件排除），
        定价规则自 2026-11-01 生效 → 单段、只需 2 次 execute（整期用量 + 规则）。
        """
        fixed_rule = _build_rule(
            1,
            "fixed",
            device_type="L",
            layer_type="single",
            effective_date="2026-11-01",
            unit_price=Decimal("18"),
            multi_floor_pricing_type="unified",
            additional_floor_price=None,
        )

        mock_db_session.execute.side_effect = [
            _usage_result([_usage_row("L", "single", 10)]),
            _rules_result([fixed_rule]),
        ]

        items, total_amount = await invoice_service.calculate_items_from_rules(
            customer_id=100,
            period_start=local_date_range_to_utc("2026-11-01", "2026-11-30")[0],
            period_end=local_date_range_to_utc("2026-11-01", "2026-11-30")[1],
        )

        assert len(items) == 1
        assert items[0]["pricing_type"] == "fixed"
        assert items[0]["subtotal"] == Decimal("180")
        assert total_amount == Decimal("180")

    @pytest.mark.asyncio
    async def test_calculate_items_limited_package_straddle(self, invoice_service, mock_db_session):
        """限量包年跨期：套餐额度只套包年段用量，后续段按定价规则计费

        base_fee=10000, limit_count=100, over_limit_unit_price=100，包年覆盖 11-01~11-20
        段 1 X/single 120 单 → usage_cost=10000、over_limit_cost=2000、subtotal=12000
        段 2 L/single 14 单 × 18 → 252；合计 12252
        """
        package_rule = _build_rule(
            9,
            "package",
            effective_date="2025-11-01",
            expiry_date="2026-11-20",
            package_limits={
                "base_fee": 10000,
                "is_unlimited": False,
                "limit_count": 100,
                "over_limit_unit_price": 100,
            },
            unit_price=None,
        )
        fixed_rule = _build_rule(
            1,
            "fixed",
            device_type="L",
            layer_type="single",
            effective_date="2026-11-21",
            unit_price=Decimal("18"),
            multi_floor_pricing_type="unified",
            additional_floor_price=None,
        )

        mock_db_session.execute.side_effect = [
            _usage_result([_usage_row("X", "single", 120)]),
            _rules_result([package_rule, fixed_rule]),
            _usage_result([_usage_row("X", "single", 120)]),
            _usage_result([_usage_row("L", "single", 14)]),
        ]

        items, total_amount = await invoice_service.calculate_items_from_rules(
            customer_id=100,
            period_start=local_date_range_to_utc("2026-11-01", "2026-11-30")[0],
            period_end=local_date_range_to_utc("2026-11-01", "2026-11-30")[1],
        )

        assert len(items) == 2
        by_rule = {item["pricing_rule_id"]: item for item in items}
        assert by_rule[9]["package_type"] == "limited"
        assert by_rule[9]["in_package_quantity"] == 100
        assert by_rule[9]["over_limit_quantity"] == 20
        assert by_rule[9]["usage_cost"] == 10000.0
        assert by_rule[9]["over_limit_cost"] == 2000.0
        assert by_rule[9]["subtotal"] == Decimal("12000")
        assert by_rule[1]["subtotal"] == Decimal("252")
        assert total_amount == Decimal("12252")

    @pytest.mark.asyncio
    async def test_calculate_items_tiered_aggregated_across_segments(
        self, invoice_service, mock_db_session
    ):
        """阶梯规则跨段：先按规则聚合用量再套阶梯公式（分段各算会多收）

        L 阶梯 0-99@10、100+@8 全期有效；N 定价 10/单 于 11-15 到期制造段边界。
        段 1 L 50 单 60 层 + N 5 单；段 2 L 50 单 60 层。
        L 聚合 100 单 120 层 → 100×10 + 20×8 = 1160（分段各算为 600+600=1200）
        """
        tiered_rule = _build_rule(
            5,
            "tiered",
            device_type="L",
            layer_type="single",
            effective_date="2026-11-01",
            tiers=[
                {"min": 0, "max": 99, "price": 10},
                {"min": 100, "max": None, "price": 8},
            ],
        )
        n_fixed = _build_rule(
            6,
            "fixed",
            device_type="N",
            layer_type="single",
            effective_date="2026-11-01",
            expiry_date="2026-11-15",
            unit_price=Decimal("10"),
            multi_floor_pricing_type="unified",
            additional_floor_price=None,
        )

        mock_db_session.execute.side_effect = [
            _usage_result([_usage_row("L", "single", 100, 120), _usage_row("N", "single", 5)]),
            _rules_result([tiered_rule, n_fixed]),
            _usage_result([_usage_row("L", "single", 50, 60), _usage_row("N", "single", 5)]),
            _usage_result([_usage_row("L", "single", 50, 60)]),
        ]

        items, total_amount = await invoice_service.calculate_items_from_rules(
            customer_id=100,
            period_start=local_date_range_to_utc("2026-11-01", "2026-11-30")[0],
            period_end=local_date_range_to_utc("2026-11-01", "2026-11-30")[1],
        )

        assert len(items) == 2
        by_rule = {item["pricing_rule_id"]: item for item in items}
        assert by_rule[5]["quantity"] == Decimal("120")  # 楼层数（计价基准）
        assert by_rule[5]["order_count"] == Decimal("100")  # 单数
        assert by_rule[5]["subtotal"] == Decimal("1160")
        assert by_rule[6]["subtotal"] == Decimal("50")
        assert total_amount == Decimal("1210")

    @pytest.mark.asyncio
    async def test_generate_invoice_uses_subtotal(self, invoice_service, mock_db_session):
        """测试生成结算单 - 使用 subtotal 字段计算总金额"""
        items = [
            {
                "device_type": "L",
                "layer_type": "multi",
                "quantity": 3,
                "unit_price": Decimal("5"),
                "additional_floor_price": Decimal("6"),
                "subtotal": Decimal("17"),  # 递增模式的 subtotal
                "pricing_rule_id": 1,
            }
        ]

        customer = Customer(id=100, company_id=100, name="客户100")
        with patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)):
            result = await invoice_service.generate_invoice(
                customer_id=100,
                period_start=date(2026, 1, 1),
                period_end=date(2026, 1, 31),
                items=items,
                created_by=1,
            )

        assert result is not None
        assert result.total_amount == Decimal("17")  # 使用 subtotal 而非 quantity × unit_price

    @pytest.mark.asyncio
    async def test_generate_invoice_freezes_multi_floor_fields(
        self, invoice_service, mock_db_session
    ):
        """测试生成结算单 - 多层计费两字段冻结落库（规则后续变更不漂移）"""
        items = [
            {
                "device_type": "L",
                "layer_type": "multi",
                "quantity": 78,
                "unit_price": Decimal("14"),
                "additional_floor_price": Decimal("11"),
                "multi_floor_pricing_type": "incremental",
                "order_count": 36,
                "subtotal": Decimal("966"),
                "pricing_rule_id": 1,
            }
        ]

        customer = Customer(id=100, company_id=100, name="客户100")
        with patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)):
            result = await invoice_service.generate_invoice(
                customer_id=100,
                period_start=date(2026, 1, 1),
                period_end=date(2026, 1, 31),
                items=items,
                created_by=1,
            )

        assert result is not None
        assert result.total_amount == Decimal("966")  # 36×14 + 42×11

        added_items = [
            call.args[0]
            for call in mock_db_session.add.call_args_list
            if isinstance(call.args[0], InvoiceItem)
        ]
        assert len(added_items) == 1
        assert added_items[0].multi_floor_pricing_type == "incremental"
        assert added_items[0].additional_floor_price == Decimal("11")

        # 无该两键的 items（unified/包年/手工）→ 冻结列为 None
        mock_db_session.add.reset_mock()
        items_without_keys = [
            {
                "device_type": "X",
                "layer_type": "single",
                "quantity": 10,
                "unit_price": Decimal("5"),
                "subtotal": Decimal("50"),
                "pricing_rule_id": 2,
            }
        ]
        with patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)):
            await invoice_service.generate_invoice(
                customer_id=100,
                period_start=date(2026, 2, 1),
                period_end=date(2026, 2, 28),
                items=items_without_keys,
                created_by=1,
            )

        added_items = [
            call.args[0]
            for call in mock_db_session.add.call_args_list
            if isinstance(call.args[0], InvoiceItem)
        ]
        assert len(added_items) == 1
        assert added_items[0].multi_floor_pricing_type is None
        assert added_items[0].additional_floor_price is None

    @pytest.mark.asyncio
    async def test_generate_invoice_freezes_pricing_rule_id(self, invoice_service, mock_db_session):
        """测试生成结算单 - pricing_rule_id 冻结落库（详情页两列的数据来源）

        回归：generate_invoice 曾漏传该键，全库 invoice_items.pricing_rule_id 恒
        NULL，详情 API 的 pricing_type/tiers 取不到值，前端「计费类型」「计费规则」
        两列恒显示「—」。
        """
        items = [
            {
                "device_type": "L",
                "layer_type": "multi",
                "quantity": 78,
                "unit_price": Decimal("14"),
                "subtotal": Decimal("966"),
                "order_count": 36,
                "pricing_rule_id": 1,
            }
        ]

        customer = Customer(id=100, company_id=100, name="客户100")
        with patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)):
            await invoice_service.generate_invoice(
                customer_id=100,
                period_start=date(2026, 1, 1),
                period_end=date(2026, 1, 31),
                items=items,
                created_by=1,
            )

        added_items = [
            call.args[0]
            for call in mock_db_session.add.call_args_list
            if isinstance(call.args[0], InvoiceItem)
        ]
        assert len(added_items) == 1
        assert added_items[0].pricing_rule_id == 1

        # 手工 items 无该键 → None（前端 formatRuleDetail 走「—」分支）
        mock_db_session.add.reset_mock()
        items_without_rule = [
            {
                "device_type": "X",
                "layer_type": "single",
                "quantity": 10,
                "unit_price": Decimal("5"),
                "subtotal": Decimal("50"),
            }
        ]
        with patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)):
            await invoice_service.generate_invoice(
                customer_id=100,
                period_start=date(2026, 2, 1),
                period_end=date(2026, 2, 28),
                items=items_without_rule,
                created_by=1,
            )

        added_items = [
            call.args[0]
            for call in mock_db_session.add.call_args_list
            if isinstance(call.args[0], InvoiceItem)
        ]
        assert len(added_items) == 1
        assert added_items[0].pricing_rule_id is None


class TestInvoiceService_DeductionFailureDowngrade:
    """扣款失败降级测试

    consume 在死锁重试耗尽时抛 OperationalError（其 docstring 与 reraise=True 定义的
    契约）。调用点必须把它降级为 Tuple[bool, str] 业务错误码——否则数据库异常会穿透
    业务方法变成 500，而这些方法声明的返回类型是错误码元组。
    """

    @pytest.fixture
    def invoice_service(self, mock_db_session):
        """创建 InvoiceService 实例"""
        from app.repository import InvoiceRepository, PricingRepository
        from app.services.billing import InvoiceService

        mock_invoice_repo = MagicMock(spec=InvoiceRepository)
        mock_invoice_repo.db = mock_db_session
        mock_pricing_repo = MagicMock(spec=PricingRepository)
        mock_pricing_repo.db = mock_db_session
        return InvoiceService(invoice_repo=mock_invoice_repo, pricing_repo=mock_pricing_repo)

    @staticmethod
    def _invoice(status: str) -> Invoice:
        return Invoice(
            id=1,
            customer_id=100,
            status=status,
            total_amount=Decimal("1000.00"),
            discount_amount=Decimal("0.00"),
        )

    @staticmethod
    def _exhausted_retry() -> OperationalError:
        """构造重试耗尽时 consume 抛出的异常"""
        return OperationalError("SELECT ... FOR UPDATE", {}, Exception("deadlock detected"))

    @pytest.mark.asyncio
    async def test_confirm_invoice_downgrades_and_keeps_customer_confirmed(
        self, invoice_service, mock_db_session
    ):
        """客户确认自动扣款：重试耗尽时返回业务错误码，状态停在 customer_confirmed 可重试"""
        invoice = self._invoice("pending_customer")

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(BalanceService, "consume", AsyncMock(side_effect=self._exhausted_retry())),
        ):
            success, message = await invoice_service.confirm_invoice(invoice_id=1, user_id=7)

        assert success is False
        assert message == "客户确认成功，但扣款失败：数据库繁忙，请稍后重试"
        # 未被推进为 completed，retry_deduction 仍可执行
        assert invoice.status == "customer_confirmed"

    @pytest.mark.asyncio
    async def test_retry_deduction_downgrades_without_duplicated_prefix(
        self, invoice_service, mock_db_session
    ):
        """手动重试扣款：降级消息经前缀剥离后不出现重复的「扣款失败：」"""
        invoice = self._invoice("customer_confirmed")

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(BalanceService, "consume", AsyncMock(side_effect=self._exhausted_retry())),
        ):
            success, message = await invoice_service.retry_deduction(invoice_id=1, user_id=7)

        assert success is False
        assert message == "扣款失败：数据库繁忙，请稍后重试"
        assert invoice.status == "customer_confirmed"


# ==================== Test InvoiceService - Settlement Account (代扣余额) ====================


class TestInvoiceService_SettlementAccount:
    """结算账户（代扣余额）测试

    核心契约：
    - generate_invoice 生成时把客户当前 settlement_account_id 快照到结算单
    - 扣款（_execute_deduction / complete_invoice）按快照执行，空=用客户自身余额
    - 结算账户客户不存在时扣款失败，状态保持可重试
    - update_settlement_account 仅在审批流中可改，禁止自引用
    """

    @pytest.fixture
    def invoice_service(self, mock_db_session):
        from app.repository import InvoiceRepository, PricingRepository

        mock_invoice_repo = MagicMock(spec=InvoiceRepository)
        mock_invoice_repo.db = mock_db_session
        mock_pricing_repo = MagicMock(spec=PricingRepository)
        mock_pricing_repo.db = mock_db_session
        return InvoiceService(invoice_repo=mock_invoice_repo, pricing_repo=mock_pricing_repo)

    @staticmethod
    def _customer(customer_id: int, settlement_account_id=None) -> Customer:
        customer = Customer(
            id=customer_id,
            company_id=customer_id,
            name=f"客户{customer_id}",
        )
        customer.settlement_account_id = settlement_account_id
        return customer

    @staticmethod
    def _invoice(
        status: str,
        customer_id: int = 100,
        settlement_account_id=None,
    ) -> Invoice:
        invoice = Invoice(
            id=1,
            customer_id=customer_id,
            status=status,
            total_amount=Decimal("300.00"),
            discount_amount=Decimal("0.00"),
        )
        invoice.settlement_account_id = settlement_account_id
        return invoice

    @pytest.mark.asyncio
    async def test_generate_invoice_snapshots_customer_settlement_account(
        self, invoice_service, mock_db_session
    ):
        """生成结算单：快照客户当前结算账户配置到结算单"""
        customer = self._customer(customer_id=100, settlement_account_id=200)
        mock_db_session.execute = AsyncMock(
            return_value=MagicMock(
                scalar_one_or_none=MagicMock(return_value=customer),
                first=MagicMock(return_value=None),  # F5 周期去重查询默认无重叠
            )
        )

        invoice = await invoice_service.generate_invoice(
            customer_id=100,
            period_start=date(2026, 1, 1),
            period_end=date(2026, 1, 31),
            items=[{"device_type": "L", "layer_type": "single", "quantity": 3, "unit_price": 100}],
            created_by=1,
        )

        assert invoice.settlement_account_id == 200

    @pytest.mark.asyncio
    async def test_generate_invoice_null_settlement_account_stays_null(
        self, invoice_service, mock_db_session
    ):
        """生成结算单：客户未配置结算账户时快照为 NULL（用自身余额）"""
        customer = self._customer(customer_id=100, settlement_account_id=None)
        mock_db_session.execute = AsyncMock(
            return_value=MagicMock(
                scalar_one_or_none=MagicMock(return_value=customer),
                first=MagicMock(return_value=None),  # F5 周期去重查询默认无重叠
            )
        )

        invoice = await invoice_service.generate_invoice(
            customer_id=100,
            period_start=date(2026, 1, 1),
            period_end=date(2026, 1, 31),
            items=[{"device_type": "L", "layer_type": "single", "quantity": 3, "unit_price": 100}],
            created_by=1,
        )

        assert invoice.settlement_account_id is None

    @pytest.mark.asyncio
    async def test_execute_deduction_consumes_settlement_account_balance(
        self, invoice_service, mock_db_session
    ):
        """自动扣款：结算账户非空时扣该客户余额（confirm_invoice 路径）"""
        invoice = self._invoice("pending_customer", customer_id=100, settlement_account_id=200)
        account = self._customer(customer_id=200)

        consume_mock = AsyncMock(return_value=(True, "ok"))
        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=account)),
            patch.object(BalanceService, "consume", consume_mock),
        ):
            success, _ = await invoice_service.confirm_invoice(invoice_id=1, user_id=7)

        assert success is True
        assert invoice.status == "completed"
        # 扣款 customer_id 是结算账户客户，而非结算单所属客户
        assert consume_mock.await_args.kwargs["customer_id"] == 200

    @pytest.mark.asyncio
    async def test_deduction_without_settlement_account_uses_customer_self(
        self, invoice_service, mock_db_session
    ):
        """未配置结算账户：扣款仍走客户自身余额（回归保护）"""
        invoice = self._invoice("pending_customer", customer_id=100, settlement_account_id=None)

        consume_mock = AsyncMock(return_value=(True, "ok"))
        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(BalanceService, "consume", consume_mock),
        ):
            success, _ = await invoice_service.confirm_invoice(invoice_id=1, user_id=7)

        assert success is True
        assert consume_mock.await_args.kwargs["customer_id"] == 100

    @pytest.mark.asyncio
    async def test_deduction_fails_when_settlement_account_customer_missing(
        self, invoice_service, mock_db_session
    ):
        """结算账户客户被软删：扣款失败返回明确错误，状态保持 customer_confirmed 可改账户后重试"""
        invoice = self._invoice("pending_customer", customer_id=100, settlement_account_id=200)

        consume_mock = AsyncMock(return_value=(True, "ok"))
        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=None)),
            patch.object(BalanceService, "consume", consume_mock),
        ):
            success, message = await invoice_service.confirm_invoice(invoice_id=1, user_id=7)

        assert success is False
        assert message == "结算账户客户不存在"
        assert invoice.status == "customer_confirmed"
        consume_mock.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_update_settlement_account_success_in_approval_flow(
        self, invoice_service, mock_db_session
    ):
        """审批流中修改结算账户成功"""
        invoice = self._invoice("pending_ops", customer_id=100)
        account = self._customer(customer_id=300)

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=account)),
        ):
            success, message = await invoice_service.update_settlement_account(
                invoice_id=1, settlement_account_id=300
            )

        assert success is True
        assert invoice.settlement_account_id == 300

    @pytest.mark.asyncio
    async def test_update_settlement_account_clear_to_null(self, invoice_service, mock_db_session):
        """清空结算账户（null=用客户自身余额）"""
        invoice = self._invoice("draft", customer_id=100, settlement_account_id=200)

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
        ):
            success, _ = await invoice_service.update_settlement_account(
                invoice_id=1, settlement_account_id=None
            )

        assert success is True
        assert invoice.settlement_account_id is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", ["customer_confirmed", "completed", "cancelled"])
    async def test_update_settlement_account_locked_after_customer_confirmed(
        self, invoice_service, mock_db_session, status
    ):
        """客户确认后（及之后状态）锁定结算账户，不可修改"""
        invoice = self._invoice(status, customer_id=100)

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
        ):
            success, message = await invoice_service.update_settlement_account(
                invoice_id=1, settlement_account_id=200
            )

        assert success is False
        assert message == "客户确认后不可修改结算账户"
        assert invoice.settlement_account_id is None

    @pytest.mark.asyncio
    async def test_update_settlement_account_rejects_self_reference(
        self, invoice_service, mock_db_session
    ):
        """自引用拒绝：结算账户不能为结算单所属客户自身"""
        invoice = self._invoice("draft", customer_id=100)

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
        ):
            success, message = await invoice_service.update_settlement_account(
                invoice_id=1, settlement_account_id=100
            )

        assert success is False
        assert message == "结算账户不能为客户自身"

    @pytest.mark.asyncio
    async def test_update_settlement_account_rejects_missing_customer(
        self, invoice_service, mock_db_session
    ):
        """目标客户不存在（含软删）时拒绝"""
        invoice = self._invoice("draft", customer_id=100)

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=None)),
        ):
            success, message = await invoice_service.update_settlement_account(
                invoice_id=1, settlement_account_id=999
            )

        assert success is False
        assert message == "结算账户客户不存在"


class TestInvoiceService_ManagerFiltersAndSkip:
    """结算单经理筛选 / 无经理流程跳过 / 批量操作测试

    核心契约（docs/specs/2026-10-21-settlement-management-page-plan.md）：
    - get_invoices 支持 manager_id / sales_manager_id 过滤
    - 批量生成不再跳过未指定经理的客户
    - submit_invoice 按客户「是否对账」开关分流：不对账（默认）直达 pending_customer；
      对账=是走完整流程（有运营经理→pending_ops，仅销售→pending_sales）
    - batch_submit / batch_cancel / batch_delete 混合状态逐条处理计入 skipped
    """

    @pytest.fixture
    def invoice_service(self, mock_db_session):
        from unittest.mock import MagicMock

        from app.repository import InvoiceRepository, PricingRepository

        mock_invoice_repo = MagicMock(spec=InvoiceRepository)
        mock_invoice_repo.db = mock_db_session
        mock_pricing_repo = MagicMock(spec=PricingRepository)
        mock_pricing_repo.db = mock_db_session
        return InvoiceService(invoice_repo=mock_invoice_repo, pricing_repo=mock_pricing_repo)

    @staticmethod
    def _customer(
        customer_id: int,
        manager_id=None,
        sales_manager_id=None,
        require_reconciliation=False,
    ) -> Customer:
        customer = Customer(
            id=customer_id,
            company_id=customer_id,
            name=f"客户{customer_id}",
            require_reconciliation=require_reconciliation,
        )
        customer.manager_id = manager_id
        customer.sales_manager_id = sales_manager_id
        return customer

    @staticmethod
    def _invoice(
        status: str,
        invoice_id: int,
        customer_id: int = 100,
        discount_amount: Decimal = Decimal("0.00"),
    ) -> Invoice:
        return Invoice(
            id=invoice_id,
            customer_id=customer_id,
            status=status,
            total_amount=Decimal("300.00"),
            discount_amount=discount_amount,
        )

    # ===== A. 经理筛选 =====

    @pytest.mark.asyncio
    async def test_get_invoices_filter_by_manager(self, invoice_service, mock_db_session):
        """get_invoices(manager_id=X) 的查询条件包含 Customer.manager_id 过滤"""
        count_result = MagicMock(scalar=MagicMock(return_value=0))
        list_result = MagicMock(
            scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
        )
        mock_db_session.execute = AsyncMock(side_effect=[count_result, list_result])

        await invoice_service.get_invoices(manager_id=7)

        stmt = mock_db_session.execute.call_args_list[0].args[0]
        compiled = str(stmt.compile())
        assert "customers.manager_id" in compiled
        assert ":manager_id_1" in compiled or "manager_id = " in compiled

    @pytest.mark.asyncio
    async def test_get_invoices_filter_by_sales_manager(self, invoice_service, mock_db_session):
        """get_invoices(sales_manager_id=Y) 的查询条件包含 Customer.sales_manager_id 过滤"""
        count_result = MagicMock(scalar=MagicMock(return_value=0))
        list_result = MagicMock(
            scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
        )
        mock_db_session.execute = AsyncMock(side_effect=[count_result, list_result])

        await invoice_service.get_invoices(sales_manager_id=9)

        stmt = mock_db_session.execute.call_args_list[0].args[0]
        compiled = str(stmt.compile())
        assert "customers.sales_manager_id" in compiled

    # ===== B. 无经理流程 =====

    @pytest.mark.asyncio
    async def test_generate_batch_no_manager_not_skipped(self, invoice_service):
        """无经理客户不再被 skip，出现在 generated"""
        customers = [
            {
                "id": 100,
                "name": "无运营经理客户",
                "manager_id": None,
                "sales_manager_id": None,
            }
        ]
        with (
            patch.object(
                InvoiceService,
                "get_customers_for_batch",
                AsyncMock(return_value=customers),
            ),
            patch.object(
                InvoiceService,
                "calculate_items_from_rules",
                AsyncMock(return_value=([{"device_type": "L"}], Decimal("100.00"))),
            ),
            patch.object(
                InvoiceService,
                "generate_invoice",
                AsyncMock(return_value=MagicMock(id=1, invoice_no="INV-001")),
            ),
        ):
            result = await invoice_service.generate_invoices_batch(pricing_type="fixed")

        assert result["skipped"] == []
        assert result["success_count"] == 1
        assert result["generated"][0]["customer_id"] == 100

    @pytest.mark.asyncio
    async def test_generate_batch_no_usage_still_skipped(self, invoice_service, mock_db_session):
        """有规则但本周期无用量的客户仍被 skip（无可结算）"""
        customers = [{"id": 100, "name": "无用量的客户", "manager_id": 1, "sales_manager_id": 2}]
        mock_db_session.scalar = AsyncMock(return_value=0)
        with (
            patch.object(
                InvoiceService,
                "get_customers_for_batch",
                AsyncMock(return_value=customers),
            ),
            patch.object(
                InvoiceService,
                "calculate_items_from_rules",
                AsyncMock(return_value=([], Decimal("0"))),
            ),
        ):
            result = await invoice_service.generate_invoices_batch(
                pricing_type="fixed",
                period_start=datetime(2026, 1, 1),
                period_end=datetime(2026, 1, 31),
            )

        assert result["success_count"] == 0
        assert len(result["skipped"]) == 1
        assert "无用量" in result["skipped"][0]["reason"]

    @pytest.mark.asyncio
    async def test_generate_batch_skip_reason_no_effective_rule(self, invoice_service):
        """跳过原因为细化文案：本周期内无生效的计费规则"""
        customers = [{"id": 100, "name": "规则过期客户", "manager_id": 1, "sales_manager_id": 2}]
        with (
            patch.object(
                InvoiceService,
                "get_customers_for_batch",
                AsyncMock(return_value=customers),
            ),
            patch.object(
                InvoiceService,
                "calculate_items_from_rules",
                AsyncMock(return_value=([], Decimal("0"))),
            ),
            patch.object(
                InvoiceService,
                "_diagnose_batch_skip_reason",
                AsyncMock(return_value="本周期内无生效的计费规则（规则已过期或尚未生效）"),
            ) as mock_diagnose,
        ):
            result = await invoice_service.generate_invoices_batch(pricing_type="fixed")

        assert result["success_count"] == 0
        assert "无生效的计费规则" in result["skipped"][0]["reason"]
        mock_diagnose.assert_awaited_once()
        assert mock_diagnose.await_args.kwargs["customer_id"] == 100
        assert mock_diagnose.await_args.kwargs["error"] is None

    @pytest.mark.asyncio
    async def test_generate_batch_skip_reason_type_mismatch(self, invoice_service):
        """跳过原因为细化文案：设备/楼层类型无匹配的计费规则"""
        customers = [{"id": 100, "name": "类型不匹配客户", "manager_id": 1, "sales_manager_id": 2}]
        with (
            patch.object(
                InvoiceService,
                "get_customers_for_batch",
                AsyncMock(return_value=customers),
            ),
            patch.object(
                InvoiceService,
                "calculate_items_from_rules",
                AsyncMock(return_value=([], Decimal("0"))),
            ),
            patch.object(
                InvoiceService,
                "_diagnose_batch_skip_reason",
                AsyncMock(return_value="有用量但设备/楼层类型无匹配的计费规则"),
            ),
        ):
            result = await invoice_service.generate_invoices_batch(pricing_type="fixed")

        assert "设备/楼层类型无匹配" in result["skipped"][0]["reason"]

    @pytest.mark.asyncio
    async def test_generate_batch_skip_reason_calc_error(self, invoice_service):
        """计算抛异常时：诊断方法收到 error 原文，reason 含计算异常"""
        customers = [{"id": 100, "name": "计算异常客户", "manager_id": 1, "sales_manager_id": 2}]
        with (
            patch.object(
                InvoiceService,
                "get_customers_for_batch",
                AsyncMock(return_value=customers),
            ),
            patch.object(
                InvoiceService,
                "calculate_items_from_rules",
                AsyncMock(side_effect=ValueError("bad tiers")),
            ),
            patch.object(
                InvoiceService,
                "_diagnose_batch_skip_reason",
                AsyncMock(return_value="计费明细计算异常：bad tiers"),
            ) as mock_diagnose,
        ):
            result = await invoice_service.generate_invoices_batch(pricing_type="fixed")

        assert result["success_count"] == 0
        assert "计费明细计算异常" in result["skipped"][0]["reason"]
        assert mock_diagnose.await_args.kwargs["error"] == "bad tiers"

    # ===== C. 跳过原因诊断 =====

    @pytest.mark.asyncio
    async def test_diagnose_batch_skip_reason_calc_error(self, invoice_service):
        """诊断直测：error 非空直接返回计算异常文案（不发查询）"""
        reason = await invoice_service._diagnose_batch_skip_reason(
            customer_id=100,
            period_start=datetime(2026, 1, 1),
            period_end=datetime(2026, 1, 31),
            error="boom",
        )

        assert reason == "计费明细计算异常：boom"
        invoice_service.db.scalar.assert_not_called()

    @pytest.mark.asyncio
    async def test_diagnose_batch_skip_reason_no_usage(self, invoice_service, mock_db_session):
        """诊断直测：用量计数为 0 → 无用量数据（不再查规则）"""
        mock_db_session.scalar = AsyncMock(return_value=0)

        reason = await invoice_service._diagnose_batch_skip_reason(
            customer_id=100,
            period_start=datetime(2026, 1, 1),
            period_end=datetime(2026, 1, 31),
        )

        assert reason == "本周期内无用量数据"
        assert mock_db_session.scalar.await_count == 1
        stmt = mock_db_session.scalar.await_args.args[0]
        compiled = str(stmt.compile())
        assert "daily_consumptions" in compiled
        assert "consumption_date" in compiled

    @pytest.mark.asyncio
    async def test_diagnose_batch_skip_reason_no_effective_rule(
        self, invoice_service, mock_db_session
    ):
        """诊断直测：有用量但规则计数为 0 → 无生效规则"""
        mock_db_session.scalar = AsyncMock(side_effect=[3, 0])

        reason = await invoice_service._diagnose_batch_skip_reason(
            customer_id=100,
            period_start=datetime(2026, 1, 1),
            period_end=datetime(2026, 1, 31),
        )

        assert "无生效的计费规则" in reason
        assert mock_db_session.scalar.await_count == 2
        rule_stmt = mock_db_session.scalar.await_args_list[1].args[0]
        compiled = str(rule_stmt.compile())
        assert "pricing_rules" in compiled
        assert "effective_date" in compiled
        assert "expiry_date" in compiled

    @pytest.mark.asyncio
    async def test_diagnose_batch_skip_reason_type_mismatch(self, invoice_service, mock_db_session):
        """诊断直测：有用量且有规则 → 设备/楼层类型不匹配"""
        mock_db_session.scalar = AsyncMock(side_effect=[3, 2])

        reason = await invoice_service._diagnose_batch_skip_reason(
            customer_id=100,
            period_start=datetime(2026, 1, 1),
            period_end=datetime(2026, 1, 31),
        )

        assert reason == "有用量但设备/楼层类型无匹配的计费规则"

    @pytest.mark.asyncio
    async def test_diagnose_batch_skip_reason_query_failure_fallback(
        self, invoice_service, mock_db_session
    ):
        """诊断直测：诊断自身查询异常 → 兜底文案，不向上抛"""
        mock_db_session.scalar = AsyncMock(
            side_effect=OperationalError("stmt", {}, Exception("db down"))
        )

        reason = await invoice_service._diagnose_batch_skip_reason(
            customer_id=100,
            period_start=datetime(2026, 1, 1),
            period_end=datetime(2026, 1, 31),
        )

        assert reason == "跳过原因诊断失败"

    @pytest.mark.asyncio
    async def test_submit_both_managers_goes_to_pending_ops(self, invoice_service):
        """有运营经理：submit → pending_ops（对账=是，走完整流程）"""
        invoice = self._invoice("draft", invoice_id=1)
        customer = self._customer(
            100, manager_id=1, sales_manager_id=2, require_reconciliation=True
        )

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, _ = await invoice_service.submit_invoice(invoice_id=1, approver_id=1)

        assert success is True
        assert invoice.status == "pending_ops"

    @pytest.mark.asyncio
    async def test_submit_sales_only_customer_goes_to_pending_sales(self, invoice_service):
        """仅销售经理：对账=是时 submit 跳过运营确认直接 pending_sales"""
        invoice = self._invoice("draft", invoice_id=1)
        customer = self._customer(
            100, manager_id=None, sales_manager_id=2, require_reconciliation=True
        )

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, _ = await invoice_service.submit_invoice(invoice_id=1, approver_id=1)

        assert success is True
        assert invoice.status == "pending_sales"

    @pytest.mark.asyncio
    async def test_submit_no_manager_goes_to_pending_customer(self, invoice_service):
        """两者均无：submit 直接 pending_customer"""
        invoice = self._invoice("draft", invoice_id=1)
        customer = self._customer(100, manager_id=None, sales_manager_id=None)

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, _ = await invoice_service.submit_invoice(invoice_id=1, approver_id=1)

        assert success is True
        assert invoice.status == "pending_customer"

    @pytest.mark.asyncio
    async def test_submit_with_discount_routes_to_approval(self, invoice_service):
        """有减免（discount_amount≠0）+ 对账无经理：submit → pending_discount_approval"""
        invoice = self._invoice("draft", invoice_id=1, discount_amount=Decimal("100.00"))
        customer = self._customer(100, manager_id=None, sales_manager_id=None)

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, _ = await invoice_service.submit_invoice(invoice_id=1, approver_id=1)

        assert success is True
        assert invoice.status == "pending_discount_approval"

    @pytest.mark.asyncio
    async def test_submit_with_discount_no_reconciliation_routes_to_approval(self, invoice_service):
        """有减免 + 不对账（直提路径）：submit → pending_discount_approval（不进审批节点的只有无减免单）"""
        invoice = self._invoice("draft", invoice_id=1, discount_amount=Decimal("50.00"))
        customer = self._customer(
            100, manager_id=1, sales_manager_id=2, require_reconciliation=False
        )

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, _ = await invoice_service.submit_invoice(invoice_id=1, approver_id=1)

        assert success is True
        assert invoice.status == "pending_discount_approval"

    @pytest.mark.asyncio
    async def test_submit_no_reconciliation_skips_managers(self, invoice_service):
        """不对账（默认否）：即使有经理，submit 也直接 pending_customer"""
        invoice = self._invoice("draft", invoice_id=1)
        customer = self._customer(
            100, manager_id=1, sales_manager_id=2, require_reconciliation=False
        )

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, _ = await invoice_service.submit_invoice(invoice_id=1, approver_id=1)

        assert success is True
        assert invoice.status == "pending_customer"

    @pytest.mark.asyncio
    async def test_submit_reconciliation_goes_to_pending_ops(self, invoice_service):
        """对账=是 + 有运营经理：submit → pending_ops（完整流程）"""
        invoice = self._invoice("draft", invoice_id=1)
        customer = self._customer(
            100, manager_id=1, sales_manager_id=2, require_reconciliation=True
        )

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, _ = await invoice_service.submit_invoice(invoice_id=1, approver_id=1)

        assert success is True
        assert invoice.status == "pending_ops"

    @pytest.mark.asyncio
    async def test_submit_reconciliation_sales_only_goes_to_pending_sales(self, invoice_service):
        """对账=是 + 仅销售经理：submit → pending_sales"""
        invoice = self._invoice("draft", invoice_id=1)
        customer = self._customer(
            100, manager_id=None, sales_manager_id=2, require_reconciliation=True
        )

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, _ = await invoice_service.submit_invoice(invoice_id=1, approver_id=1)

        assert success is True
        assert invoice.status == "pending_sales"

    @pytest.mark.asyncio
    async def test_confirm_ops_no_sales_jumps_to_customer(self, invoice_service):
        """有运营无销售：confirm_ops 跳过销售直达 pending_customer"""
        invoice = self._invoice("pending_ops", invoice_id=1)
        customer = self._customer(100, manager_id=1, sales_manager_id=None)

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, _ = await invoice_service.confirm_ops(invoice_id=1, user_id=1)

        assert success is True
        assert invoice.status == "pending_customer"

    @pytest.mark.asyncio
    async def test_confirm_ops_with_discount_routes_to_approval(self, invoice_service):
        """有减免 + 有运营无销售：confirm_ops 跳过销售直达 pending_discount_approval"""
        invoice = self._invoice("pending_ops", invoice_id=1, discount_amount=Decimal("100.00"))
        customer = self._customer(100, manager_id=1, sales_manager_id=None)

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, _ = await invoice_service.confirm_ops(invoice_id=1, user_id=1)

        assert success is True
        assert invoice.status == "pending_discount_approval"

    @pytest.mark.asyncio
    async def test_confirm_ops_with_sales_goes_to_pending_sales(self, invoice_service):
        """有销售经理：confirm_ops → pending_sales（原有流程不变）"""
        invoice = self._invoice("pending_ops", invoice_id=1)
        customer = self._customer(100, manager_id=1, sales_manager_id=2)

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, _ = await invoice_service.confirm_ops(invoice_id=1, user_id=1)

        assert success is True
        assert invoice.status == "pending_sales"

    @pytest.mark.asyncio
    async def test_confirm_sales_goes_to_pending_customer(self, invoice_service):
        """无减免：confirm_sales → pending_customer"""
        invoice = self._invoice("pending_sales", invoice_id=1)
        customer = self._customer(100, manager_id=1, sales_manager_id=2)

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, _ = await invoice_service.confirm_sales(invoice_id=1, user_id=2)

        assert success is True
        assert invoice.status == "pending_customer"

    @pytest.mark.asyncio
    async def test_confirm_sales_with_discount_goes_to_approval(self, invoice_service):
        """有减免：confirm_sales → pending_discount_approval（核心新行为）"""
        invoice = self._invoice("pending_sales", invoice_id=1, discount_amount=Decimal("100.00"))
        customer = self._customer(100, manager_id=1, sales_manager_id=2)

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, _ = await invoice_service.confirm_sales(invoice_id=1, user_id=2)

        assert success is True
        assert invoice.status == "pending_discount_approval"

    # ===== 回退至上一步 =====

    @pytest.mark.asyncio
    async def test_rollback_pending_ops_to_draft(self, invoice_service):
        """pending_ops → draft：指定运营经理可回退"""
        invoice = self._invoice("pending_ops", invoice_id=1)
        customer = self._customer(100, manager_id=1, sales_manager_id=2)

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, message = await invoice_service.rollback_invoice(
                invoice_id=1, user_id=1, comment="信息有误"
            )

        assert success is True
        assert message == "已回退至上一步"
        assert invoice.status == "draft"

    @pytest.mark.asyncio
    async def test_rollback_pending_sales_to_pending_ops(self, invoice_service):
        """pending_sales → pending_ops：指定销售经理可回退"""
        invoice = self._invoice("pending_sales", invoice_id=1)
        customer = self._customer(100, manager_id=1, sales_manager_id=2)

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, _ = await invoice_service.rollback_invoice(
                invoice_id=1, user_id=2, comment="信息有误"
            )

        assert success is True
        assert invoice.status == "pending_ops"

    @pytest.mark.asyncio
    async def test_rollback_pending_customer_to_pending_sales(self, invoice_service):
        """pending_customer → pending_sales：客户确认节点打回销售确认

        权限口径与 confirm_invoice 一致（路由 billing:confirm + 数据可见性），
        不校验客户指定销售身份，故任意通过路由鉴权的操作人都可回退。
        """
        invoice = self._invoice("pending_customer", invoice_id=1)
        customer = self._customer(100, manager_id=1, sales_manager_id=2)

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, message = await invoice_service.rollback_invoice(
                invoice_id=1, user_id=99, comment="客户要求重新核对减免"
            )

        assert success is True
        assert message == "已回退至上一步"
        assert invoice.status == "pending_sales"

    @pytest.mark.asyncio
    async def test_rollback_rejects_non_manager(self, invoice_service):
        """非客户指定运营经理 → 身份校验拒绝"""
        invoice = self._invoice("pending_ops", invoice_id=1)
        customer = self._customer(100, manager_id=1, sales_manager_id=2)

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, message = await invoice_service.rollback_invoice(
                invoice_id=1, user_id=99, comment="信息有误"
            )

        assert success is False
        assert message == "您不是该客户指定的运营经理，无权回退"
        assert invoice.status == "pending_ops"

    @pytest.mark.asyncio
    async def test_rollback_rejects_unsupported_status(self, invoice_service):
        """draft 等非审批节点 → 不支持回退"""
        invoice = self._invoice("draft", invoice_id=1)

        with patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)):
            success, message = await invoice_service.rollback_invoice(
                invoice_id=1, user_id=1, comment="信息有误"
            )

        assert success is False
        assert message == "当前状态（draft）不支持回退"
        assert invoice.status == "draft"

    @pytest.mark.asyncio
    async def test_batch_submit_with_discount_routes_to_approval(self, invoice_service):
        """有减免 + 批量提交无经理：else 分支同样分流到 pending_discount_approval"""
        invoice = self._invoice("draft", invoice_id=1, discount_amount=Decimal("100.00"))
        customer = self._customer(100, manager_id=None, sales_manager_id=None)

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            result = await invoice_service.batch_submit([1], approver_id=1)

        assert result["success_count"] == 1
        assert invoice.status == "pending_discount_approval"

    @pytest.mark.asyncio
    async def test_batch_submit_no_reconciliation_skips_managers(self, invoice_service):
        """不对账 + 有运营/销售：批量提交与单张一致，直达 pending_customer"""
        invoice = self._invoice("draft", invoice_id=1)
        customer = self._customer(
            100, manager_id=1, sales_manager_id=2, require_reconciliation=False
        )

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            result = await invoice_service.batch_submit([1], approver_id=1)

        assert result["success_count"] == 1
        assert invoice.status == "pending_customer"

    @pytest.mark.asyncio
    async def test_batch_submit_reconciliation_goes_to_pending_ops(self, invoice_service):
        """对账=是 + 有运营：批量提交进入 pending_ops（与单张一致）"""
        invoice = self._invoice("draft", invoice_id=1)
        customer = self._customer(
            100, manager_id=1, sales_manager_id=2, require_reconciliation=True
        )

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            result = await invoice_service.batch_submit([1], approver_id=1)

        assert result["success_count"] == 1
        assert invoice.status == "pending_ops"

    @pytest.mark.asyncio
    async def test_batch_submit_reconciliation_sales_only_goes_to_pending_sales(
        self, invoice_service
    ):
        """对账=是 + 仅销售：批量提交进入 pending_sales（与单张一致）"""
        invoice = self._invoice("draft", invoice_id=1)
        customer = self._customer(
            100, manager_id=None, sales_manager_id=2, require_reconciliation=True
        )

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            result = await invoice_service.batch_submit([1], approver_id=1)

        assert result["success_count"] == 1
        assert invoice.status == "pending_sales"

    # ===== D. 批量操作 =====

    @pytest.mark.asyncio
    async def test_batch_submit_partial(self, invoice_service):
        """混合状态批量提交：[draft, pending_ops, draft] → 2 success + 1 skipped"""
        invoices = {
            1: self._invoice("draft", invoice_id=1),
            2: self._invoice("pending_ops", invoice_id=2),
            3: self._invoice("draft", invoice_id=3),
        }
        customer = self._customer(100, manager_id=1, sales_manager_id=2)

        async def fake_get(invoice_id):
            return invoices[invoice_id]

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(side_effect=fake_get)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            result = await invoice_service.batch_submit([1, 2, 3], approver_id=1)

        assert result["success_count"] == 2
        assert sorted(result["success_ids"]) == [1, 3]
        assert len(result["skipped"]) == 1
        assert result["skipped"][0]["id"] == 2
        assert "不可提交" in result["skipped"][0]["reason"]

    @pytest.mark.asyncio
    async def test_batch_submit_missing_invoice_skipped(self, invoice_service):
        """结算单不存在计入 skipped，不影响其余"""

        async def fake_get(invoice_id):
            return None if invoice_id == 2 else self._invoice("draft", invoice_id=invoice_id)

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(side_effect=fake_get)),
            patch.object(
                InvoiceService, "_get_customer", AsyncMock(return_value=self._customer(100, 1, 2))
            ),
        ):
            result = await invoice_service.batch_submit([1, 2], approver_id=1)

        assert result["success_count"] == 1
        assert result["skipped"][0] == {"id": 2, "reason": "结算单不存在"}

    @pytest.mark.asyncio
    async def test_batch_submit_out_of_scope_skipped(self, invoice_service):
        """越权单条（非本人负责客户）计入 skipped"""
        invoice = self._invoice("draft", invoice_id=1)
        invoice.customer = self._customer(100, manager_id=99, sales_manager_id=98)

        with patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)):
            result = await invoice_service.batch_submit([1], approver_id=1, scope_user_id=7)

        assert result["success_count"] == 0
        assert result["skipped"][0]["reason"] == "无权访问该结算单"

    @pytest.mark.asyncio
    async def test_batch_cancel_mixed(self, invoice_service):
        """混合状态批量取消：可取消的成功，不可取消的 skip"""
        invoices = {
            1: self._invoice("draft", invoice_id=1),
            2: self._invoice("completed", invoice_id=2),
            3: self._invoice("pending_customer", invoice_id=3),
        }

        async def fake_get(invoice_id):
            return invoices[invoice_id]

        with patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(side_effect=fake_get)):
            result = await invoice_service.batch_cancel([1, 2, 3], user_id=1)

        assert result["success_count"] == 2
        assert sorted(result["success_ids"]) == [1, 3]
        assert result["skipped"][0]["id"] == 2
        assert "不可取消" in result["skipped"][0]["reason"]
        assert invoices[1].status == "cancelled"

    @pytest.mark.asyncio
    async def test_batch_delete(self, invoice_service):
        """批量软删除：无状态限制，全部成功"""
        invoices = {
            1: self._invoice("draft", invoice_id=1),
            2: self._invoice("completed", invoice_id=2),
        }

        async def fake_get(invoice_id):
            return invoices[invoice_id]

        with patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(side_effect=fake_get)):
            result = await invoice_service.batch_delete([1, 2])

        assert result["success_count"] == 2
        assert result["skipped"] == []
        assert invoices[1].deleted_at is not None
        assert invoices[2].deleted_at is not None


class TestInvoiceService_DiscountApproval:
    """减免审批节点测试

    核心契约（减免审批节点_PLAN.md）：
    - 有减免单经销售确认后进入 pending_discount_approval，无减免单直达 pending_customer
    - approve_discount：pending_discount_approval → pending_customer，记录审批人/时间/意见
    - reject_discount：理由必填；退回点与 submit_invoice 正向分流对称
      （对账+销售经理→pending_sales；对账仅运营经理→pending_ops；不对账→draft）
    - apply_discount 收紧：pending_customer 不再允许改减免（防绕过审批）
    """

    @pytest.fixture
    def invoice_service(self, mock_db_session):
        from unittest.mock import MagicMock

        from app.repository import InvoiceRepository, PricingRepository

        mock_invoice_repo = MagicMock(spec=InvoiceRepository)
        mock_invoice_repo.db = mock_db_session
        mock_pricing_repo = MagicMock(spec=PricingRepository)
        mock_pricing_repo.db = mock_db_session
        return InvoiceService(invoice_repo=mock_invoice_repo, pricing_repo=mock_pricing_repo)

    @staticmethod
    def _customer(
        customer_id: int,
        manager_id=None,
        sales_manager_id=None,
        require_reconciliation=False,
    ) -> Customer:
        customer = Customer(
            id=customer_id,
            company_id=customer_id,
            name=f"客户{customer_id}",
            require_reconciliation=require_reconciliation,
        )
        customer.manager_id = manager_id
        customer.sales_manager_id = sales_manager_id
        return customer

    @staticmethod
    def _invoice(
        status: str,
        invoice_id: int,
        customer_id: int = 100,
        discount_amount: Decimal = Decimal("0.00"),
    ) -> Invoice:
        return Invoice(
            id=invoice_id,
            customer_id=customer_id,
            status=status,
            total_amount=Decimal("300.00"),
            discount_amount=discount_amount,
        )

    @pytest.mark.asyncio
    async def test_approve_discount_success(self, invoice_service):
        """审批通过：pending_discount_approval → pending_customer，记录审批人/时间/意见"""
        invoice = self._invoice("pending_discount_approval", invoice_id=1)

        with patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)):
            success, message = await invoice_service.approve_discount(
                invoice_id=1, user_id=9, comment="同意减免"
            )

        assert success is True
        assert message == "减免审批通过"
        assert invoice.status == "pending_customer"
        assert invoice.discount_approver_id == 9
        assert invoice.discount_approved_at is not None
        assert invoice.discount_approval_comment == "同意减免"

    @pytest.mark.asyncio
    async def test_approve_discount_without_comment(self, invoice_service):
        """审批通过：意见可选（不传则不写审批意见字段）"""
        invoice = self._invoice("pending_discount_approval", invoice_id=1)

        with patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)):
            success, _ = await invoice_service.approve_discount(invoice_id=1, user_id=9)

        assert success is True
        assert invoice.status == "pending_customer"
        assert invoice.discount_approval_comment is None

    @pytest.mark.asyncio
    async def test_approve_discount_wrong_status(self, invoice_service):
        """非审批状态调用审批 → 失败"""
        invoice = self._invoice("pending_customer", invoice_id=1)

        with patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)):
            success, message = await invoice_service.approve_discount(invoice_id=1, user_id=9)

        assert success is False
        assert "不能审批" in message
        assert invoice.status == "pending_customer"

    @pytest.mark.asyncio
    async def test_reject_discount_requires_comment(self, invoice_service):
        """驳回必须填写理由：空/纯空白 → 失败且不改状态"""
        invoice = self._invoice("pending_discount_approval", invoice_id=1)

        with patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)):
            success, message = await invoice_service.reject_discount(
                invoice_id=1, user_id=9, comment="   "
            )

        assert success is False
        assert message == "驳回必须填写理由"
        assert invoice.status == "pending_discount_approval"

    @pytest.mark.asyncio
    async def test_reject_discount_reverts_to_pending_sales(self, invoice_service):
        """对账+有销售经理：驳回 → pending_sales"""
        invoice = self._invoice("pending_discount_approval", invoice_id=1)
        customer = self._customer(
            100, manager_id=1, sales_manager_id=2, require_reconciliation=True
        )

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, message = await invoice_service.reject_discount(
                invoice_id=1, user_id=9, comment="超出授权范围"
            )

        assert success is True
        assert invoice.status == "pending_sales"
        assert invoice.discount_approval_comment == "超出授权范围"
        assert "销售确认" in message

    @pytest.mark.asyncio
    async def test_reject_discount_reverts_to_pending_ops(self, invoice_service):
        """对账无销售经理（仅有运营经理）：驳回 → pending_ops"""
        invoice = self._invoice("pending_discount_approval", invoice_id=1)
        customer = self._customer(
            100, manager_id=1, sales_manager_id=None, require_reconciliation=True
        )

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, message = await invoice_service.reject_discount(
                invoice_id=1, user_id=9, comment="需重新核对"
            )

        assert success is True
        assert invoice.status == "pending_ops"
        assert "运营确认" in message

    @pytest.mark.asyncio
    async def test_reject_discount_reverts_to_draft(self, invoice_service):
        """不对账（直提路径）：驳回 → draft"""
        invoice = self._invoice("pending_discount_approval", invoice_id=1)
        customer = self._customer(
            100, manager_id=1, sales_manager_id=2, require_reconciliation=False
        )

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, message = await invoice_service.reject_discount(
                invoice_id=1, user_id=9, comment="重新提交"
            )

        assert success is True
        assert invoice.status == "draft"
        assert "草稿" in message

    @pytest.mark.asyncio
    async def test_reject_discount_wrong_status(self, invoice_service):
        """非审批状态调用驳回 → 失败"""
        invoice = self._invoice("pending_sales", invoice_id=1)
        customer = self._customer(100, manager_id=1, sales_manager_id=2)

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, message = await invoice_service.reject_discount(
                invoice_id=1, user_id=9, comment="驳回"
            )

        assert success is False
        assert "不能驳回" in message
        assert invoice.status == "pending_sales"

    @pytest.mark.asyncio
    async def test_apply_discount_rejects_pending_customer(self, invoice_service, mock_db_session):
        """审批通过后（pending_customer）不允许改减免，防止绕过审批"""
        invoice = self._invoice("pending_customer", invoice_id=1)
        invoice.id = 1

        with patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)):
            success, message = await invoice_service.apply_discount(
                invoice_id=1,
                discount_amount=Decimal("100.00"),
                discount_reason="绕过审批",
            )

        assert success is False
        assert "不能修改减免" in message
        assert invoice.discount_amount == Decimal("0.00")

    @pytest.mark.asyncio
    async def test_apply_discount_reapply_at_approval_node_clears_fields(self, invoice_service):
        """审批节点重新提交申请：允许改写，并清空审批三字段（视为重新申请）"""
        invoice = self._invoice("pending_discount_approval", invoice_id=1)
        invoice.discount_approver_id = 7
        invoice.discount_approved_at = "2026-11-04 10:00:00"
        invoice.discount_approval_comment = "同意"

        with patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)):
            success, _ = await invoice_service.apply_discount(
                invoice_id=1,
                discount_amount=Decimal("100.00"),
                discount_reason="重新申请",
            )

        assert success is True
        assert invoice.discount_amount == Decimal("100.00")
        assert invoice.discount_approver_id is None
        assert invoice.discount_approved_at is None
        assert invoice.discount_approval_comment is None

    @pytest.mark.asyncio
    async def test_apply_discount_allowed_in_pending_sales(self, invoice_service):
        """pending_sales 仍可修改减免（原有行为保留）"""
        invoice = self._invoice("pending_sales", invoice_id=1)

        with patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)):
            success, _ = await invoice_service.apply_discount(
                invoice_id=1,
                discount_amount=Decimal("100.00"),
                discount_reason="大客户优惠",
            )

        assert success is True
        assert invoice.discount_amount == Decimal("100.00")
        assert invoice.discount_applied_at is not None

    @pytest.mark.asyncio
    async def test_cancel_allowed_in_approval_node(self, invoice_service):
        """待减免审批状态可取消（前端放开取消按钮，后端同步放开）"""
        invoice = self._invoice("pending_discount_approval", invoice_id=1)

        with patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)):
            success, _ = await invoice_service.cancel_invoice(invoice_id=1, user_id=1)

        assert success is True
        assert invoice.status == "cancelled"

    @pytest.mark.asyncio
    async def test_update_settlement_account_allowed_in_approval_node(self, invoice_service):
        """待减免审批状态仍可调整结算账户"""
        invoice = self._invoice("pending_discount_approval", invoice_id=1)

        with patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)):
            success, _ = await invoice_service.update_settlement_account(
                invoice_id=1, settlement_account_id=None
            )

        assert success is True

    @pytest.mark.asyncio
    @freeze_time("2026-10-23 17:00:00")  # UTC 17:00 = CST 次日 01:00
    async def test_cancel_invoice_cancelled_at_uses_cst(self, invoice_service):
        """cancel_invoice 写 cancelled_at 用 cst_now，记 CST 墙钟而非 UTC

        invoice.*_at 全为 String(50) 列，是 executed_at(2026-10-23) 修复的同类隐患：
        datetime.now() 在 UTC 进程下退化为 UTC。freeze 到 UTC 17:00（bug 现象时刻），
        断言 cancelled_at == CST 次日 01:00。
        """
        invoice = self._invoice("pending_discount_approval", invoice_id=1)

        with patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)):
            success, _ = await invoice_service.cancel_invoice(invoice_id=1, user_id=1)

        assert success is True
        assert invoice.status == "cancelled"
        # cst_now() → CST 01:00；若退回 datetime.now() 则为 UTC 17:00（bug 复发）
        assert invoice.cancelled_at == "2026-10-24 01:00:00", (
            "cancelled_at 应记 CST 墙钟 01:00；若为 17:00 说明又退回 datetime.now()"
        )

    @pytest.mark.asyncio
    async def test_remove_discount_clears_fields_and_writes_history(
        self, invoice_service, mock_db_session
    ):
        """移除减免：清空减免与审批七字段，状态不变，写 0 金额历史"""
        invoice = self._invoice("pending_sales", invoice_id=1, discount_amount=Decimal("100.00"))
        invoice.discount_reason = "大客户优惠"
        invoice.discount_attachment = "/uploads/a.pdf"
        invoice.discount_applied_at = "2026-11-01 10:00:00"
        invoice.discount_approver_id = 7
        invoice.discount_approved_at = "2026-11-02 10:00:00"
        invoice.discount_approval_comment = "同意"

        with patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)):
            success, message = await invoice_service.remove_discount(invoice_id=1, applied_by=9)

        assert success is True
        assert message == "减免已移除"
        assert invoice.discount_amount == Decimal(0)
        assert invoice.discount_reason is None
        assert invoice.discount_attachment is None
        assert invoice.discount_applied_at is None
        assert invoice.discount_approver_id is None
        assert invoice.discount_approved_at is None
        assert invoice.discount_approval_comment is None
        assert invoice.status == "pending_sales"
        history = mock_db_session.add.call_args[0][0]
        assert history.discount_amount == Decimal(0)
        assert "移除减免" in history.discount_reason
        assert history.applied_by == 9

    @pytest.mark.asyncio
    async def test_remove_discount_at_approval_node_reverts_to_pending_sales(self, invoice_service):
        """减免审批中移除视为撤回申请：对账+销售经理 → pending_sales"""
        invoice = self._invoice(
            "pending_discount_approval", invoice_id=1, discount_amount=Decimal("100.00")
        )
        customer = self._customer(
            100, manager_id=1, sales_manager_id=2, require_reconciliation=True
        )

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, _ = await invoice_service.remove_discount(invoice_id=1)

        assert success is True
        assert invoice.status == "pending_sales"
        assert invoice.discount_amount == Decimal(0)

    @pytest.mark.asyncio
    async def test_remove_discount_at_approval_node_reverts_to_draft(self, invoice_service):
        """减免审批中移除：不对账单按正向分流退回 draft"""
        invoice = self._invoice(
            "pending_discount_approval", invoice_id=1, discount_amount=Decimal("100.00")
        )
        customer = self._customer(
            100, manager_id=1, sales_manager_id=2, require_reconciliation=False
        )

        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=customer)),
        ):
            success, _ = await invoice_service.remove_discount(invoice_id=1)

        assert success is True
        assert invoice.status == "draft"

    @pytest.mark.asyncio
    async def test_remove_discount_rejects_pending_customer(self, invoice_service, mock_db_session):
        """客户确认后锁定：不允许移除减免，字段保持不变"""
        invoice = self._invoice("pending_customer", invoice_id=1, discount_amount=Decimal("100.00"))

        with patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)):
            success, message = await invoice_service.remove_discount(invoice_id=1)

        assert success is False
        assert "不能移除减免" in message
        assert invoice.discount_amount == Decimal("100.00")
        mock_db_session.add.assert_not_called()

    @pytest.mark.asyncio
    async def test_remove_discount_rejects_without_discount(self, invoice_service, mock_db_session):
        """无减免时移除 → 失败且不写历史"""
        invoice = self._invoice("draft", invoice_id=1, discount_amount=Decimal("0.00"))

        with patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)):
            success, message = await invoice_service.remove_discount(invoice_id=1)

        assert success is False
        assert message == "当前无减免信息"
        mock_db_session.add.assert_not_called()


# ==================== 扣款口径（B 口径：包年段不扣余额） ====================


def _make_item(
    subtotal,
    pricing_type=None,
    quantity=Decimal("1"),
    unit_price=Decimal("0"),
    rule=None,
):
    """构造结算明细（transient，不落库）"""
    item = InvoiceItem(
        quantity=Decimal(str(quantity)),
        unit_price=Decimal(str(unit_price)),
        subtotal=None if subtotal is None else Decimal(str(subtotal)),
        pricing_type=pricing_type,
    )
    if rule is not None:
        item.pricing_rule = rule
    return item


def _make_invoice(items, total_amount, discount_amount=Decimal("0")):
    """构造结算单（transient），items 直接挂关系"""
    invoice = Invoice(
        id=1,
        customer_id=100,
        status="pending_customer",
        total_amount=Decimal(str(total_amount)),
        discount_amount=Decimal(str(discount_amount)),
    )
    invoice.items = items
    return invoice


class TestComputeDeductibleAmount:
    """应扣金额口径：包年明细不扣余额，减免只冲抵应扣段"""

    def test_mixed_items_deducts_only_non_package(self):
        invoice = _make_invoice(
            [_make_item("546.80", "package"), _make_item("270.00", "fixed")],
            total_amount="816.80",
        )
        assert _compute_deductible_amount(invoice) == (
            Decimal("270.00"),
            Decimal("546.80"),
        )

    def test_discount_offsets_deductible_segment(self):
        invoice = _make_invoice(
            [_make_item("546.80", "package"), _make_item("270.00", "fixed")],
            total_amount="816.80",
            discount_amount="100.00",
        )
        assert _compute_deductible_amount(invoice) == (
            Decimal("170.00"),
            Decimal("546.80"),
        )

    def test_discount_exceeding_deductible_clamps_to_zero(self):
        invoice = _make_invoice(
            [_make_item("546.80", "package"), _make_item("270.00", "fixed")],
            total_amount="816.80",
            discount_amount="300.00",
        )
        assert _compute_deductible_amount(invoice) == (Decimal("0"), Decimal("546.80"))

    def test_negative_discount_surcharge_adds_to_deductible(self):
        invoice = _make_invoice(
            [_make_item("546.80", "package"), _make_item("270.00", "fixed")],
            total_amount="816.80",
            discount_amount="-50.00",
        )
        assert _compute_deductible_amount(invoice) == (
            Decimal("320.00"),
            Decimal("546.80"),
        )

    def test_pure_package_invoice_deducts_zero(self):
        invoice = _make_invoice([_make_item("546.80", "package")], total_amount="546.80")
        assert _compute_deductible_amount(invoice) == (Decimal("0"), Decimal("546.80"))

    def test_invoice_without_items_falls_back_to_total(self):
        """Excel 导入单（只建单头）/历史异常单：保持整单扣款旧行为"""
        invoice = _make_invoice([], total_amount="816.80")
        assert _compute_deductible_amount(invoice) == (Decimal("816.80"), Decimal("0"))

    def test_invoice_without_items_discount_clamps_to_zero(self):
        invoice = _make_invoice([], total_amount="816.80", discount_amount="900.00")
        assert _compute_deductible_amount(invoice) == (Decimal("0"), Decimal("0"))

    def test_item_without_subtotal_falls_back_to_quantity_price(self):
        invoice = _make_invoice(
            [_make_item(None, "fixed", quantity=3, unit_price=90)],
            total_amount="270.00",
        )
        assert _compute_deductible_amount(invoice) == (Decimal("270.00"), Decimal("0"))

    def test_history_item_without_frozen_type_falls_back_to_rule(self):
        """历史行 pricing_type 为 NULL：回退规则当前类型（迁移前行为）"""
        rule = PricingRule(pricing_type="package")
        invoice = _make_invoice(
            [_make_item("546.80", None, rule=rule)],
            total_amount="546.80",
        )
        assert _compute_deductible_amount(invoice) == (Decimal("0"), Decimal("546.80"))

    def test_frozen_type_wins_over_rule_change(self):
        """规则事后改类型：冻结列优先，不漂移扣款口径"""
        rule = PricingRule(pricing_type="package")
        invoice = _make_invoice(
            [_make_item("270.00", "fixed", rule=rule)],
            total_amount="270.00",
        )
        assert _compute_deductible_amount(invoice) == (Decimal("270.00"), Decimal("0"))


class TestDeductionAmountPolicy:
    """客户确认扣款：_execute_deduction 按应扣口径执行"""

    @pytest.fixture
    def invoice_service(self, mock_db_session):
        from app.repository import InvoiceRepository, PricingRepository

        mock_invoice_repo = MagicMock(spec=InvoiceRepository)
        mock_invoice_repo.db = mock_db_session
        mock_pricing_repo = MagicMock(spec=PricingRepository)
        mock_pricing_repo.db = mock_db_session
        return InvoiceService(invoice_repo=mock_invoice_repo, pricing_repo=mock_pricing_repo)

    @pytest.mark.asyncio
    async def test_mixed_invoice_deducts_only_non_package_amount(self, invoice_service):
        invoice = _make_invoice(
            [_make_item("546.80", "package"), _make_item("270.00", "fixed")],
            total_amount="816.80",
        )
        consume_mock = AsyncMock(return_value=(True, "ok"))
        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(BalanceService, "consume", consume_mock),
        ):
            success, _ = await invoice_service.confirm_invoice(invoice_id=1, user_id=7)

        assert success is True
        assert invoice.status == "completed"
        assert consume_mock.await_args.kwargs["amount"] == Decimal("270.00")

    @pytest.mark.asyncio
    async def test_pure_package_invoice_completes_without_deduction(self, invoice_service):
        invoice = _make_invoice([_make_item("546.80", "package")], total_amount="546.80")
        consume_mock = AsyncMock(return_value=(True, "ok"))
        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(BalanceService, "consume", consume_mock),
        ):
            success, message = await invoice_service.confirm_invoice(invoice_id=1, user_id=7)

        assert success is True
        assert invoice.status == "completed"
        consume_mock.assert_not_awaited()
        assert "不扣余额" in message

    @pytest.mark.asyncio
    async def test_zero_deductible_skips_settlement_account_check(self, invoice_service):
        """应扣 0 时不再要求结算账户客户存在（纯包年单无余额行也应成功）"""
        invoice = _make_invoice([_make_item("546.80", "package")], total_amount="546.80")
        invoice.settlement_account_id = 999
        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(InvoiceService, "_get_customer", AsyncMock(return_value=None)),
            patch.object(BalanceService, "consume", AsyncMock(return_value=(True, "ok"))),
        ):
            success, _ = await invoice_service.confirm_invoice(invoice_id=1, user_id=7)

        assert success is True
        assert invoice.status == "completed"

    @pytest.mark.asyncio
    async def test_discount_offsets_only_deductible_segment(self, invoice_service):
        invoice = _make_invoice(
            [_make_item("546.80", "package"), _make_item("270.00", "fixed")],
            total_amount="816.80",
            discount_amount="100.00",
        )
        consume_mock = AsyncMock(return_value=(True, "ok"))
        with (
            patch.object(InvoiceService, "get_invoice_by_id", AsyncMock(return_value=invoice)),
            patch.object(BalanceService, "consume", consume_mock),
        ):
            success, _ = await invoice_service.confirm_invoice(invoice_id=1, user_id=7)

        assert success is True
        assert consume_mock.await_args.kwargs["amount"] == Decimal("170.00")
