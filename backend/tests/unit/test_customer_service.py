"""Customer Service 单元测试"""

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models.billing import CustomerBalance
from app.models.customers import Customer, CustomerProfile
from app.services.customers import CustomerService

# ==================== Fixtures ====================


@pytest.fixture
def mock_db_session():
    """Mock 数据库会话"""
    session = MagicMock()
    session.execute = AsyncMock()
    session.add = MagicMock()
    session.flush = AsyncMock()
    session.refresh = AsyncMock()
    session.commit = AsyncMock()
    session.new = set()  # 用于跟踪新添加的对象
    return session


@pytest.fixture
def mock_db_session_with_flush():
    """Mock 数据库会话（带自定义 flush）"""
    session = MagicMock()
    session.execute = AsyncMock()
    session.add = MagicMock()
    session.commit = AsyncMock()
    session.new = set()
    return session


@pytest.fixture
def customer_service(mock_db_session):
    """创建 CustomerService 实例"""
    return CustomerService(db_session=mock_db_session)


# ==================== Test Create Customer ====================


class TestCustomerService_CreateCustomer:
    """创建客户测试"""

    @pytest.mark.asyncio
    async def test_create_customer_success(self, mock_db_session_with_flush):
        """测试创建客户成功"""
        # 准备测试数据
        customer_data = {
            "company_id": 1001,
            "name": "测试公司",
            "account_type": "enterprise",
            "industry": "technology",
            "price_policy": "pricing",  # 使用英文标识符
            "manager_id": 1,
            "settlement_cycle": "monthly",
            "settlement_type": "prepaid",
            "is_key_customer": True,
            "email": "test@example.com",
        }

        # Mock 数据库操作
        created_customer = Customer(
            id=1,
            company_id=customer_data["company_id"],
            name=customer_data["name"],
            account_type=customer_data["account_type"],
            price_policy=customer_data["price_policy"],
            manager_id=customer_data["manager_id"],
            settlement_cycle=customer_data["settlement_cycle"],
            settlement_type=customer_data["settlement_type"],
            is_key_customer=customer_data["is_key_customer"],
            email=customer_data["email"],
            deleted_at=None,
        )

        # Mock execute 返回：company_id 唯一性检查返回 None（不存在）
        exec_result = MagicMock()
        exec_result.scalar_one_or_none.return_value = None
        mock_db_session_with_flush.execute = AsyncMock(return_value=exec_result)

        # Mock flush 和 refresh
        async def mock_flush():
            mock_db_session_with_flush.new.add(created_customer)
            created_customer.id = 1

        async def mock_refresh(obj):
            if hasattr(obj, "id") and obj.id is None:
                obj.id = 1

        mock_db_session_with_flush.flush = mock_flush
        mock_db_session_with_flush.refresh = mock_refresh

        # 创建服务实例
        customer_service = CustomerService(db_session=mock_db_session_with_flush)

        # 执行测试
        result = await customer_service.create_customer(customer_data)

        # 验证结果
        assert result is not None
        assert isinstance(result, Customer)
        assert result.company_id == 1001
        assert result.name == "测试公司"
        assert result.account_type == "enterprise"
        assert result.is_key_customer is True

        # 验证数据库操作被调用
        mock_db_session_with_flush.add.assert_called()
        # flush 是函数，不能用 assert_called
        mock_db_session_with_flush.commit.assert_called()

    @pytest.mark.asyncio
    async def test_create_customer_minimal_data(self, customer_service, mock_db_session):
        """测试使用最少数据创建客户"""
        # 准备最少测试数据
        customer_data = {
            "company_id": 1002,
            "name": "最小化测试公司",
        }

        # Mock execute 返回：company_id 唯一性检查返回 None（不存在）
        exec_result = MagicMock()
        exec_result.scalar_one_or_none.return_value = None
        mock_db_session.execute = AsyncMock(return_value=exec_result)

        # Mock 数据库操作
        created_customer = Customer(
            id=2,
            company_id=1002,
            name="最小化测试公司",
            deleted_at=None,
        )

        async def mock_flush():
            mock_db_session.new.add(created_customer)
            created_customer.id = 2

        async def mock_refresh(obj):
            if hasattr(obj, "id") and obj.id is None:
                obj.id = 2

        mock_db_session.flush = mock_flush
        mock_db_session.refresh = mock_refresh

        # 执行测试
        result = await customer_service.create_customer(customer_data)

        # 验证结果
        assert result is not None
        assert result.company_id == 1002
        assert result.name == "最小化测试公司"
        # 验证默认值
        assert result.is_key_customer is False
        # 是否对账默认「否」（校验 add 传入的真实对象，而非 mock flush 替换的对象）
        added_customer = mock_db_session.add.call_args_list[0][0][0]
        assert added_customer.require_reconciliation is False

    @pytest.mark.asyncio
    async def test_create_customer_creates_balance(self, customer_service, mock_db_session):
        """测试创建客户时自动创建余额记录"""
        customer_data = {
            "company_id": 1003,
            "name": "测试公司",
        }

        created_customer = Customer(
            id=3,
            company_id=1003,
            name="测试公司",
            deleted_at=None,
        )

        async def mock_flush():
            mock_db_session.new.add(created_customer)
            created_customer.id = 3

        async def mock_refresh(obj):
            if hasattr(obj, "id") and obj.id is None:
                obj.id = 3

        mock_db_session.flush = mock_flush
        mock_db_session.refresh = mock_refresh
        # 余额存在性检查返回"无记录"，走创建分支（execute 为 AsyncMock，scalar_one_or_none 是同步方法）
        exec_result = MagicMock()
        exec_result.scalar_one_or_none.return_value = None
        mock_db_session.execute.return_value = exec_result

        # 执行测试
        await customer_service.create_customer(customer_data)

        # 验证创建了余额记录
        # 检查 add 被调用了至少 2 次（客户 + 余额）
        assert mock_db_session.add.call_count >= 2

    @pytest.mark.asyncio
    async def test_create_customer_duplicate_company_id(self, customer_service, mock_db_session):
        """测试创建客户时 company_id 已存在，应抛出 ValueError"""
        customer_data = {
            "company_id": 1004,
            "name": "重复公司",
        }

        # Mock execute 返回：company_id 已存在
        exec_result = MagicMock()
        exec_result.scalar_one_or_none.return_value = 999  # 已存在的客户 ID
        mock_db_session.execute = AsyncMock(return_value=exec_result)

        # 执行测试，应抛出 ValueError
        with pytest.raises(ValueError, match="公司 ID '1004' 已存在"):
            await customer_service.create_customer(customer_data)

        # 验证没有调用 add 和 commit
        mock_db_session.add.assert_not_called()
        mock_db_session.commit.assert_not_called()

    @pytest.mark.asyncio
    async def test_create_customer_name_too_long(self, customer_service, mock_db_session):
        """测试创建客户：名称超过列长（VARCHAR(200)）时前置拒绝，不触库"""
        customer_data = {
            "company_id": 1005,
            "name": "A" * 201,
        }

        with pytest.raises(ValueError, match="客户名称不能超过 200 个字符"):
            await customer_service.create_customer(customer_data)

        # 校验发生在任何数据库操作之前
        mock_db_session.execute.assert_not_called()
        mock_db_session.add.assert_not_called()
        mock_db_session.commit.assert_not_called()

    @pytest.mark.asyncio
    async def test_create_customer_name_at_limit(self, customer_service, mock_db_session):
        """测试创建客户：名称恰好 200 字符应放行（边界不误伤）"""
        customer_data = {
            "company_id": 1006,
            "name": "A" * 200,
        }

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_db_session.execute = AsyncMock(return_value=mock_result)

        customer = await customer_service.create_customer(customer_data)

        assert customer.name == "A" * 200
        mock_db_session.commit.assert_called()


# ==================== Test Update Customer ====================


class TestCustomerService_UpdateCustomer:
    """更新客户测试"""

    @pytest.mark.asyncio
    async def test_update_customer_success(self, customer_service, mock_db_session):
        """测试更新客户成功"""
        customer_id = 1

        # Mock 现有客户
        existing_customer = Customer(
            id=customer_id,
            company_id=1001,
            name="原名称",
            account_type="enterprise",
            email="old@example.com",
            deleted_at=None,
        )

        # Mock 查询返回现有客户
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = existing_customer
        mock_db_session.execute.return_value = mock_result

        # 准备更新数据
        update_data = {
            "name": "新名称",
            "email": "new@example.com",
            "is_key_customer": True,
        }

        # 执行测试
        result = await customer_service.update_customer(customer_id, update_data)

        # 验证结果
        assert result is not None
        assert result.id == customer_id
        assert result.name == "新名称"
        assert result.email == "new@example.com"
        assert result.is_key_customer is True
        # 验证未更新的字段保持不变
        assert result.company_id == 1001
        assert result.account_type == "enterprise"

        # 验证数据库操作
        mock_db_session.commit.assert_called()

    @pytest.mark.asyncio
    async def test_update_customer_not_found(self, customer_service, mock_db_session):
        """测试更新不存在的客户"""
        customer_id = 999

        # Mock 查询返回 None
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_db_session.execute.return_value = mock_result

        # 准备更新数据
        update_data = {
            "name": "新名称",
        }

        # 执行测试
        result = await customer_service.update_customer(customer_id, update_data)

        # 验证结果
        assert result is None
        # 验证没有调用 commit
        mock_db_session.commit.assert_not_called()

    @pytest.mark.asyncio
    async def test_update_customer_name_too_long(self, customer_service, mock_db_session):
        """测试更新客户：名称超过列长时前置拒绝，客户对象与事务均不受影响"""
        customer_id = 1
        existing_customer = Customer(
            id=customer_id,
            company_id=1001,
            name="原名称",
            deleted_at=None,
        )

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = existing_customer
        mock_db_session.execute.return_value = mock_result

        with pytest.raises(ValueError, match="客户名称不能超过 200 个字符"):
            await customer_service.update_customer(customer_id, {"name": "B" * 201})

        # 未赋值、未提交（避免脏对象被后续请求 flush 落库）
        assert existing_customer.name == "原名称"
        mock_db_session.commit.assert_not_called()

    @pytest.mark.asyncio
    async def test_update_customer_partial_update(self, customer_service, mock_db_session):
        """测试部分字段更新"""
        customer_id = 1

        existing_customer = Customer(
            id=customer_id,
            company_id=1001,
            name="原名称",
            account_type="enterprise",
            email="test@example.com",
            deleted_at=None,
        )

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = existing_customer
        mock_db_session.execute.return_value = mock_result

        # 只更新一个字段
        update_data = {
            "is_key_customer": True,
        }

        result = await customer_service.update_customer(customer_id, update_data)

        # 验证结果
        assert result is not None
        assert result.is_key_customer is True
        # 验证其他字段不变
        assert result.name == "原名称"

    @pytest.mark.asyncio
    async def test_update_customer_require_reconciliation(self, customer_service, mock_db_session):
        """测试更新是否对账字段"""
        customer_id = 1

        existing_customer = Customer(
            id=customer_id,
            company_id=1001,
            name="原名称",
            require_reconciliation=False,
            deleted_at=None,
        )

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = existing_customer
        mock_db_session.execute.return_value = mock_result

        update_data = {"require_reconciliation": False}

        result = await customer_service.update_customer(customer_id, update_data)

        # 验证结果
        assert result is not None
        assert result.require_reconciliation is False
        # 验证数据库操作
        mock_db_session.commit.assert_called()

    @pytest.mark.asyncio
    async def test_update_customer_require_reconciliation_requires_managers(
        self, customer_service, mock_db_session
    ):
        """开启对账但无运营/商务经理 → ValueError"""
        customer_id = 1

        existing_customer = Customer(
            id=customer_id,
            company_id=1001,
            name="原名称",
            require_reconciliation=False,
            deleted_at=None,
        )

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = existing_customer
        mock_db_session.execute.return_value = mock_result

        # 无经理开对账 → 报运营经理缺失
        with pytest.raises(ValueError, match="运营经理"):
            await customer_service.update_customer(customer_id, {"require_reconciliation": True})

        # 补齐运营经理但缺商务经理 → 报商务经理缺失
        with pytest.raises(ValueError, match="商务经理"):
            await customer_service.update_customer(
                customer_id,
                {"require_reconciliation": True, "manager_id": 10},
            )

        # 两个经理齐全 → 成功
        result = await customer_service.update_customer(
            customer_id,
            {"require_reconciliation": True, "manager_id": 10, "sales_manager_id": 20},
        )
        assert result is not None
        assert result.require_reconciliation is True

    @pytest.mark.asyncio
    async def test_update_customer_clear_manager_when_recon_on(
        self, customer_service, mock_db_session
    ):
        """开对账状态下清空运营经理（显式传 None）→ ValueError"""
        customer_id = 1

        existing_customer = Customer(
            id=customer_id,
            company_id=1001,
            name="原名称",
            require_reconciliation=True,
            manager_id=10,
            sales_manager_id=20,
            deleted_at=None,
        )

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = existing_customer
        mock_db_session.execute.return_value = mock_result

        with pytest.raises(ValueError, match="运营经理"):
            await customer_service.update_customer(customer_id, {"manager_id": None})

    @pytest.mark.asyncio
    async def test_update_customer_normalizes_empty_string_manager_to_none(
        self, customer_service, mock_db_session
    ):
        """Arco a-select allow-clear emit 空字符串 ""，后端须归一为 None 置空（防 500）

        回归：manager_id 是 Integer 外键列，setattr(int 列, "") 在 commit 时
        报 DataError → 500。前端虽已 || null 归一，后端须对任意客户端兜底。
        """
        customer_id = 1
        existing = Customer(
            id=customer_id,
            company_id=1001,
            name="测试",
            require_reconciliation=False,
            manager_id=10,
            sales_manager_id=20,
            deleted_at=None,
        )
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = existing
        mock_db_session.execute.return_value = mock_result

        result = await customer_service.update_customer(
            customer_id, {"manager_id": "", "sales_manager_id": ""}
        )

        assert result is not None
        # 空字符串必须被归一为 None（清空），而非落库成字符串
        assert existing.manager_id is None
        assert existing.sales_manager_id is None

    @pytest.mark.asyncio
    async def test_update_customer_validation_failure_leaves_no_dirty_state(
        self, customer_service, mock_db_session
    ):
        """校验失败时不得把脏值写进 ORM 对象

        回归防护：曾把对账校验放在字段赋值之后，ValueError 抛出时对象已被
        setattr 改脏且 session 未 rollback，后续请求 flush 会把 require_reconciliation
        落库（无经理开对账被绕过）。
        """
        customer_id = 1

        existing_customer = Customer(
            id=customer_id,
            company_id=1001,
            name="原名称",
            require_reconciliation=False,
            manager_id=None,
            sales_manager_id=None,
            deleted_at=None,
        )

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = existing_customer
        mock_db_session.execute.return_value = mock_result

        with pytest.raises(ValueError, match="运营经理"):
            await customer_service.update_customer(customer_id, {"require_reconciliation": True})

        # 校验失败后对象不得被改脏（否则脏值会被后续请求 flush 落库）
        assert existing_customer.require_reconciliation is False


# ==================== Test Delete Customer ====================


class TestCustomerService_DeleteCustomer:
    """删除客户测试"""

    @pytest.mark.asyncio
    async def test_delete_customer_success(self, customer_service, mock_db_session):
        """测试删除客户成功（软删除），且同步软删除余额记录"""
        customer_id = 1

        # Mock 现有客户
        existing_customer = Customer(
            id=customer_id,
            company_id=1001,
            name="测试公司",
            deleted_at=None,
        )

        # Mock 查询返回现有客户
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = existing_customer
        mock_db_session.execute.return_value = mock_result

        # 执行测试
        result = await customer_service.delete_customer(customer_id)

        # 验证结果
        assert result is True
        # 验证设置了 deleted_at
        assert existing_customer.deleted_at is not None
        # 验证数据库操作：1 次查询客户 + 7 次级联软删 UPDATE（余额/画像/结算单/日消耗/白名单/日订单/客户标签）
        # 画像标签 UPDATE 有 profile 条件，本用例客户无 profile 故跳过
        assert mock_db_session.execute.call_count == 8
        # 第一个调用是查询现有客户
        assert "SELECT" in str(mock_db_session.execute.call_args_list[0][0][0])
        # 后续 7 个调用分别级联软删 7 张表
        update_sqls = [str(call[0][0]) for call in mock_db_session.execute.call_args_list[1:]]
        assert any("UPDATE customer_balances" in sql for sql in update_sqls)
        assert any("UPDATE customer_profiles" in sql for sql in update_sqls)
        assert any("UPDATE invoices" in sql for sql in update_sqls)
        assert any("UPDATE daily_consumptions" in sql for sql in update_sqls)
        assert any("UPDATE balance_whitelists" in sql for sql in update_sqls)
        assert any("UPDATE daily_orders" in sql for sql in update_sqls)
        assert any("UPDATE customer_tags" in sql for sql in update_sqls)
        assert all("deleted_at" in sql for sql in update_sqls)
        mock_db_session.commit.assert_called_once()

    @pytest.mark.asyncio
    async def test_delete_customer_not_found(self, customer_service, mock_db_session):
        """测试删除不存在的客户"""
        customer_id = 999

        # Mock 查询返回 None
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_db_session.execute.return_value = mock_result

        # 执行测试
        result = await customer_service.delete_customer(customer_id)

        # 验证结果
        assert result is False
        mock_db_session.commit.assert_not_called()

    @pytest.mark.asyncio
    async def test_delete_customer_already_deleted(self, customer_service, mock_db_session):
        """测试删除已删除的客户"""
        customer_id = 1

        # Mock 查询 - 已删除的客户应该返回 None（因为查询条件包含 deleted_at.is_(None)）
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_db_session.execute.return_value = mock_result

        # 执行测试
        result = await customer_service.delete_customer(customer_id)

        # 验证结果
        assert result is False


# ==================== Test Batch Create Customers ====================


class TestCustomerService_BatchCreateCustomers:
    """批量创建客户测试"""

    @pytest.mark.asyncio
    async def test_batch_create_customers_success(self, mock_db_session_with_flush):
        """测试批量创建客户成功"""
        # 准备测试数据
        customers_data = [
            {"company_id": 1, "name": "公司 1"},
            {"company_id": 2, "name": "公司 2"},
            {"company_id": 3, "name": "公司 3"},
        ]

        # Mock 现有 company_id 查询
        mock_result = MagicMock()
        mock_result.all.return_value = []  # 没有已存在的公司
        mock_db_session_with_flush.execute.return_value = mock_result

        # Mock 创建的客户
        created_customers = [
            Customer(id=1, company_id=1, name="公司 1", deleted_at=None),
            Customer(id=2, company_id=2, name="公司 2", deleted_at=None),
            Customer(id=3, company_id=3, name="公司 3", deleted_at=None),
        ]

        # Mock flush 添加新对象
        async def mock_flush():
            for c in created_customers:
                mock_db_session_with_flush.new.add(c)

        mock_db_session_with_flush.flush = mock_flush

        # 创建服务实例
        customer_service = CustomerService(db_session=mock_db_session_with_flush)

        # 执行测试
        success_count, errors = await customer_service.batch_create_customers(customers_data)

        # 验证结果
        assert success_count == 3
        assert len(errors) == 0
        # 验证数据库操作
        mock_db_session_with_flush.commit.assert_called()

    @pytest.mark.asyncio
    async def test_batch_create_customers_with_duplicates(self, customer_service, mock_db_session):
        """测试批量创建客户 - 包含重复的公司 ID"""
        customers_data = [
            {"company_id": 1, "name": "公司 1"},
            {"company_id": 1, "name": "重复公司 1"},  # 重复
            {"company_id": 2, "name": "公司 2"},
        ]

        # Mock 现有 company_id 查询
        mock_result = MagicMock()
        mock_result.all.return_value = []
        mock_db_session.execute.return_value = mock_result

        async def mock_flush():
            mock_db_session.new.add(Customer(id=1, company_id=1, name="公司 1", deleted_at=None))
            mock_db_session.new.add(Customer(id=2, company_id=2, name="公司 2", deleted_at=None))

        mock_db_session.flush = mock_flush

        # 执行测试
        success_count, errors = await customer_service.batch_create_customers(customers_data)

        # 验证结果 - 同批次重复会被检测到
        assert success_count == 2
        assert len(errors) == 1
        assert "公司 ID 1 已存在" in errors[0]

    @pytest.mark.asyncio
    async def test_batch_create_customers_with_existing(self, customer_service, mock_db_session):
        """测试批量创建客户 - 包含已存在的公司 ID"""
        customers_data = [
            {"company_id": 100, "name": "已存在公司"},
            {"company_id": 200, "name": "新公司"},
        ]

        # Mock 现有 company_id 查询
        mock_result = MagicMock()
        mock_result.all.return_value = [(100,)]  # 已存在的公司
        mock_db_session.execute.return_value = mock_result

        async def mock_flush():
            mock_db_session.new.add(Customer(id=1, company_id=200, name="新公司", deleted_at=None))

        mock_db_session.flush = mock_flush

        # 执行测试
        success_count, errors = await customer_service.batch_create_customers(customers_data)

        # 验证结果
        assert success_count == 1
        assert len(errors) == 1
        assert "公司 ID 100 已存在" in errors[0]

    @pytest.mark.asyncio
    async def test_batch_create_customers_missing_company_id(
        self, customer_service, mock_db_session
    ):
        """测试批量创建客户 - 缺少 company_id"""
        customers_data = [
            {"name": "公司 1"},  # 缺少 company_id
            {"company_id": 100, "name": "公司 2"},
        ]

        # Mock 现有 company_id 查询
        mock_result = MagicMock()
        mock_result.all.return_value = []
        mock_db_session.execute.return_value = mock_result

        async def mock_flush():
            mock_db_session.new.add(Customer(id=1, company_id=100, name="公司 2", deleted_at=None))

        mock_db_session.flush = mock_flush

        # 执行测试
        success_count, errors = await customer_service.batch_create_customers(customers_data)

        # 验证结果
        assert success_count == 1
        assert len(errors) == 1
        assert "缺少 company_id" in errors[0]

    @pytest.mark.asyncio
    async def test_batch_create_customers_name_too_long(self, customer_service, mock_db_session):
        """测试批量创建客户 - 名称超长按行报错，不拖累整批"""
        customers_data = [
            {"company_id": 101, "name": "D" * 201},  # 超长
            {"company_id": 102, "name": "正常公司"},
        ]

        mock_result = MagicMock()
        mock_result.all.return_value = []
        mock_db_session.execute.return_value = mock_result

        async def mock_flush():
            mock_db_session.new.add(
                Customer(id=1, company_id=102, name="正常公司", deleted_at=None)
            )

        mock_db_session.flush = mock_flush

        success_count, errors = await customer_service.batch_create_customers(customers_data)

        # 超长行被拒绝，正常行仍入库
        assert success_count == 1
        assert len(errors) == 1
        assert "行1" in errors[0]
        assert "客户名称不能超过 200 个字符" in errors[0]


# ==================== Test Get Customer By ID ====================


class TestCustomerService_GetCustomerById:
    """根据 ID 获取客户测试"""

    @pytest.mark.asyncio
    async def test_get_customer_by_id_success(self, customer_service, mock_db_session):
        """测试获取存在的客户"""
        customer_id = 1

        # Mock 现有客户
        existing_customer = Customer(
            id=customer_id,
            company_id=1001,
            name="测试公司",
            account_type="enterprise",
            deleted_at=None,
        )

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = existing_customer
        mock_db_session.execute.return_value = mock_result

        # 执行测试
        result = await customer_service.get_customer_by_id(customer_id)

        # 验证结果
        assert result is not None
        assert isinstance(result, Customer)
        assert result.id == customer_id
        assert result.name == "测试公司"

    @pytest.mark.asyncio
    async def test_get_customer_by_id_not_found(self, customer_service, mock_db_session):
        """测试获取不存在的客户"""
        customer_id = 999

        # Mock 查询返回 None
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_db_session.execute.return_value = mock_result

        # 执行测试
        result = await customer_service.get_customer_by_id(customer_id)

        # 验证结果
        assert result is None

    @pytest.mark.asyncio
    async def test_get_customer_by_id_deleted(self, customer_service, mock_db_session):
        """测试获取已删除的客户"""
        customer_id = 1

        # Mock 查询 - 已删除的客户应该返回 None
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_db_session.execute.return_value = mock_result

        # 执行测试
        result = await customer_service.get_customer_by_id(customer_id)

        # 验证结果
        assert result is None


# ==================== Integration Tests ====================


class TestCustomerService_Integration:
    """集成测试"""

    @pytest.mark.asyncio
    async def test_customer_crud_lifecycle(self, customer_service, mock_db_session):
        """测试客户完整的 CRUD 生命周期"""
        # 1. 创建客户
        create_data = {
            "company_id": 10100,
            "name": "生命周期测试公司",
        }

        created_customer = Customer(
            id=100,
            company_id=10100,
            name="生命周期测试公司",
            deleted_at=None,
        )

        # Mock execute 返回：company_id 唯一性检查返回 None（不存在）
        exec_result = MagicMock()
        exec_result.scalar_one_or_none.return_value = None
        mock_db_session.execute = AsyncMock(return_value=exec_result)

        async def mock_flush():
            mock_db_session.new.add(created_customer)
            created_customer.id = 100

        async def mock_refresh(obj):
            if hasattr(obj, "id") and obj.id is None:
                obj.id = 100

        mock_db_session.flush = mock_flush
        mock_db_session.refresh = mock_refresh

        # 创建
        result = await customer_service.create_customer(create_data)
        assert result is not None
        assert result.name == "生命周期测试公司"

        # 2. 更新客户
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = created_customer
        mock_db_session.execute.return_value = mock_result

        update_data = {"is_key_customer": True}
        result = await customer_service.update_customer(100, update_data)
        assert result is not None
        assert result.is_key_customer is True

        # 3. 删除客户
        result = await customer_service.delete_customer(100)
        assert result is True
        assert created_customer.deleted_at is not None

    @pytest.mark.asyncio
    async def test_customer_with_profile_and_balance(self, customer_service, mock_db_session):
        """测试客户关联画像和余额"""
        customer_id = 1

        # Mock 客户及其关联数据
        customer = Customer(
            id=customer_id,
            company_id=1001,
            name="测试公司",
            deleted_at=None,
        )

        # Mock 关联的 profile 和 balance
        profile = CustomerProfile(
            customer_id=customer_id,
            scale_level="medium",
            consume_level="high",
            industry_type_id=1,
        )
        balance = CustomerBalance(
            customer_id=customer_id,
            total_amount=Decimal("10000.00"),
            real_amount=Decimal("8000.00"),
            bonus_amount=Decimal("2000.00"),
        )

        customer.profile = profile
        customer.balance = balance

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = customer
        mock_db_session.execute.return_value = mock_result

        # 执行测试
        result = await customer_service.get_customer_by_id(customer_id)

        # 验证结果
        assert result is not None
        assert result.profile is not None
        assert result.balance is not None
        assert result.profile.scale_level == "medium"
        assert result.balance.total_amount == Decimal("10000.00")


# ==================== Test is_key_customer Filter ====================


class TestCustomerService_IsKeyCustomerFilter:
    """重点客户筛选测试"""

    @pytest.mark.asyncio
    async def test_get_all_customers_filter_is_key_customer_true(self, mock_db_session):
        """测试筛选重点客户（is_key_customer=True）"""
        from sqlalchemy.ext.asyncio import AsyncSession

        # 准备测试数据
        key_customer = Customer(
            id=1,
            company_id=1001,
            name="重点客户",
            is_key_customer=True,
            deleted_at=None,
        )

        # Mock 查询返回 - 需要设置 return_value
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [key_customer]
        mock_result.scalar.return_value = 1  # count 结果

        # AsyncMock 需要设置 return_value 而不是 side_effect
        mock_db_session.execute = AsyncMock(return_value=mock_result)
        # 强制让 isinstance 检查通过
        mock_db_session.__class__ = AsyncSession

        customer_service = CustomerService(db_session=mock_db_session)

        # 测试筛选 is_key_customer=True
        customers, total = await customer_service.get_all_customers(
            page=1, page_size=20, filters={"is_key_customer": True}
        )

        # 验证只返回了重点客户
        assert len(customers) == 1
        assert customers[0].is_key_customer is True
        assert customers[0].name == "重点客户"

    @pytest.mark.asyncio
    async def test_get_all_customers_filter_is_key_customer_false(self, mock_db_session):
        """测试筛选非重点客户（is_key_customer=False）"""
        from sqlalchemy.ext.asyncio import AsyncSession

        # 准备测试数据
        normal_customer = Customer(
            id=2,
            company_id=1002,
            name="普通客户",
            is_key_customer=False,
            deleted_at=None,
        )

        # Mock 查询返回
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [normal_customer]
        mock_result.scalar.return_value = 1  # count 结果

        mock_db_session.execute = AsyncMock(return_value=mock_result)
        mock_db_session.__class__ = AsyncSession

        customer_service = CustomerService(db_session=mock_db_session)

        # 测试筛选 is_key_customer=False
        customers, total = await customer_service.get_all_customers(
            page=1, page_size=20, filters={"is_key_customer": False}
        )

        # 验证只返回了非重点客户
        assert len(customers) == 1
        assert customers[0].is_key_customer is False
        assert customers[0].name == "普通客户"


class TestCustomerService_BooleanFilters:
    """布尔筛选项（是否结算/是否停用）条件构造测试"""

    @staticmethod
    def _capture_count_stmt(mock_db_session) -> str:
        """捕获 get_all_customers 首条 COUNT 查询并编译为 SQL 字符串"""
        from sqlalchemy.dialects import postgresql

        assert mock_db_session.execute.call_count >= 1, "未执行任何查询"
        count_stmt = mock_db_session.execute.call_args_list[0][0][0]
        return str(
            count_stmt.compile(
                dialect=postgresql.dialect(), compile_kwargs={"literal_binds": False}
            )
        )

    @pytest.mark.asyncio
    async def test_filter_is_settlement_enabled_true(self, mock_db_session):
        """筛选 is_settlement_enabled=True：NULL 视为结算中，条件含 IS NULL 兼容"""
        from sqlalchemy.ext.asyncio import AsyncSession

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_result.scalar.return_value = 0
        mock_db_session.execute = AsyncMock(return_value=mock_result)
        mock_db_session.__class__ = AsyncSession

        service = CustomerService(db_session=mock_db_session)
        await service.get_all_customers(
            page=1, page_size=20, filters={"is_settlement_enabled": True}
        )

        sql = self._capture_count_stmt(mock_db_session)
        assert "is_settlement_enabled IS true" in sql
        assert "is_settlement_enabled IS NULL" in sql

    @pytest.mark.asyncio
    async def test_filter_is_settlement_enabled_false(self, mock_db_session):
        """筛选 is_settlement_enabled=False：条件为 IS false，不含 NULL 兼容"""
        from sqlalchemy.ext.asyncio import AsyncSession

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_result.scalar.return_value = 0
        mock_db_session.execute = AsyncMock(return_value=mock_result)
        mock_db_session.__class__ = AsyncSession

        service = CustomerService(db_session=mock_db_session)
        await service.get_all_customers(
            page=1, page_size=20, filters={"is_settlement_enabled": False}
        )

        sql = self._capture_count_stmt(mock_db_session)
        assert "is_settlement_enabled IS false" in sql
        assert "is_settlement_enabled IS NULL" not in sql

    @pytest.mark.asyncio
    async def test_filter_is_disabled_true(self, mock_db_session):
        """筛选 is_disabled=True：条件为 IS true"""
        from sqlalchemy.ext.asyncio import AsyncSession

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_result.scalar.return_value = 0
        mock_db_session.execute = AsyncMock(return_value=mock_result)
        mock_db_session.__class__ = AsyncSession

        service = CustomerService(db_session=mock_db_session)
        await service.get_all_customers(page=1, page_size=20, filters={"is_disabled": True})

        sql = self._capture_count_stmt(mock_db_session)
        assert "is_disabled IS true" in sql
        assert "is_disabled IS NULL" not in sql

    @pytest.mark.asyncio
    async def test_filter_is_disabled_false(self, mock_db_session):
        """筛选 is_disabled=False：NULL 视为未停用，条件含 IS NULL 兼容"""
        from sqlalchemy.ext.asyncio import AsyncSession

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_result.scalar.return_value = 0
        mock_db_session.execute = AsyncMock(return_value=mock_result)
        mock_db_session.__class__ = AsyncSession

        service = CustomerService(db_session=mock_db_session)
        await service.get_all_customers(page=1, page_size=20, filters={"is_disabled": False})

        sql = self._capture_count_stmt(mock_db_session)
        assert "is_disabled IS false" in sql
        assert "is_disabled IS NULL" in sql

    @pytest.mark.asyncio
    async def test_filter_require_reconciliation_true(self, mock_db_session):
        """筛选 require_reconciliation=True：仅匹配 IS true，NULL 视为「否」不算「是」"""
        from sqlalchemy.ext.asyncio import AsyncSession

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_result.scalar.return_value = 0
        mock_db_session.execute = AsyncMock(return_value=mock_result)
        mock_db_session.__class__ = AsyncSession

        service = CustomerService(db_session=mock_db_session)
        await service.get_all_customers(
            page=1, page_size=20, filters={"require_reconciliation": True}
        )

        sql = self._capture_count_stmt(mock_db_session)
        assert "require_reconciliation IS true" in sql
        assert "require_reconciliation IS NULL" not in sql

    @pytest.mark.asyncio
    async def test_filter_require_reconciliation_false(self, mock_db_session):
        """筛选 require_reconciliation=False：NULL 视为否，条件含 IS NULL 兼容"""
        from sqlalchemy.ext.asyncio import AsyncSession

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_result.scalar.return_value = 0
        mock_db_session.execute = AsyncMock(return_value=mock_result)
        mock_db_session.__class__ = AsyncSession

        service = CustomerService(db_session=mock_db_session)
        await service.get_all_customers(
            page=1, page_size=20, filters={"require_reconciliation": False}
        )

        sql = self._capture_count_stmt(mock_db_session)
        assert "require_reconciliation IS false" in sql
        assert "require_reconciliation IS NULL" in sql


# ==================== Test Customer Service - Settlement Account (代扣余额) ====================


class TestCustomerService_SettlementAccount:
    """客户结算账户字段测试

    契约：
    - update 白名单含 settlement_account_id，可正常往返
    - 自引用（== 自身）拒绝
    - 目标客户不存在（含软删）拒绝
    - 批量更新不含该字段（传入即被白名单拒绝）
    """

    @pytest.fixture
    def customer_service(self, mock_db_session):
        return CustomerService(db_session=mock_db_session)

    @staticmethod
    def _existing(customer_id: int = 1) -> Customer:
        return Customer(
            id=customer_id,
            company_id=1001,
            name="客户A",
            deleted_at=None,
        )

    @staticmethod
    def _target_exists() -> MagicMock:
        result = MagicMock()
        result.scalar_one_or_none.return_value = 2  # 结算账户客户存在
        return result

    @pytest.mark.asyncio
    async def test_update_settlement_account_success(self, customer_service, mock_db_session):
        """更新结算账户成功（目标客户存在）"""
        existing = self._existing()

        mock_db_session.execute.side_effect = [
            MagicMock(scalar_one_or_none=MagicMock(return_value=existing)),  # get_customer_by_id
            self._target_exists(),  # 结算账户存在性校验
            MagicMock(scalar_one_or_none=MagicMock(return_value=None)),  # profile 查询（无）
        ]

        result = await customer_service.update_customer(1, {"settlement_account_id": 2})

        assert result is not None
        assert result.settlement_account_id == 2
        mock_db_session.commit.assert_called()

    @pytest.mark.asyncio
    async def test_update_settlement_account_clear_to_null(self, customer_service, mock_db_session):
        """清空结算账户（null=用自身余额），不做目标存在性校验"""
        existing = self._existing()
        existing.settlement_account_id = 2

        mock_db_session.execute.side_effect = [
            MagicMock(scalar_one_or_none=MagicMock(return_value=existing)),
            MagicMock(scalar_one_or_none=MagicMock(return_value=None)),
        ]

        result = await customer_service.update_customer(1, {"settlement_account_id": None})

        assert result is not None
        assert result.settlement_account_id is None

    @pytest.mark.asyncio
    async def test_update_settlement_account_rejects_self_reference(
        self, customer_service, mock_db_session
    ):
        """自引用拒绝：结算账户不能为客户自身"""
        existing = self._existing()

        mock_db_session.execute.return_value = MagicMock(
            scalar_one_or_none=MagicMock(return_value=existing)
        )

        with pytest.raises(ValueError, match="结算账户不能为客户自身"):
            await customer_service.update_customer(1, {"settlement_account_id": 1})

        mock_db_session.commit.assert_not_called()

    @pytest.mark.asyncio
    async def test_update_settlement_account_rejects_missing_target(
        self, customer_service, mock_db_session
    ):
        """目标客户不存在（含软删）时拒绝"""
        existing = self._existing()

        mock_db_session.execute.side_effect = [
            MagicMock(scalar_one_or_none=MagicMock(return_value=existing)),
            MagicMock(scalar_one_or_none=MagicMock(return_value=None)),  # 目标不存在
        ]

        with pytest.raises(ValueError, match="结算账户客户不存在"):
            await customer_service.update_customer(1, {"settlement_account_id": 999})

        mock_db_session.commit.assert_not_called()

    @pytest.mark.asyncio
    async def test_create_customer_with_settlement_account(self, mock_db_session_with_flush):
        """创建客户时携带结算账户字段"""
        mock_db_session_with_flush.flush = AsyncMock()
        mock_db_session_with_flush.refresh = AsyncMock()
        service = CustomerService(db_session=mock_db_session_with_flush)

        mock_db_session_with_flush.execute.side_effect = [
            MagicMock(scalar_one_or_none=MagicMock(return_value=None)),  # company_id 唯一性
            MagicMock(scalar_one_or_none=MagicMock(return_value=None)),  # 已有余额查询
        ]

        customer = await service.create_customer(
            {
                "company_id": 2001,
                "name": "客户C",
                "settlement_account_id": 2,
            }
        )

        assert customer.settlement_account_id == 2

    @pytest.mark.asyncio
    async def test_batch_update_rejects_settlement_account(self, customer_service, mock_db_session):
        """批量更新拒绝 settlement_account_id（敏感关系逐个改）"""
        with pytest.raises(ValueError, match="不在白名单内"):
            await customer_service.batch_update_customers(
                customer_ids=[1],
                fields={"settlement_account_id": 2},
                current_user={"user_id": 1},
            )
