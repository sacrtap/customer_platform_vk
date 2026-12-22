"""
客户运营中台 - Analytics Service 单元测试

测试目标：
1. 消耗分析 - get_consumption_trend, get_top_customers, get_device_type_distribution
2. 回款分析 - get_payment_analysis, get_invoice_status_stats
3. 健康度分析 - get_customer_health_stats, get_balance_warning_list, get_inactive_customers
4. 画像分析 - get_industry_distribution, get_real_estate_stats, get_real_estate_industry_stats
5. 预测回款 - predict_monthly_payment
6. 首页仪表盘 - get_dashboard_stats, get_dashboard_chart_data
"""

from datetime import date, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from freezegun import freeze_time


class MockDBSession:
    """Mock 数据库会话（支持异步操作）"""

    def __init__(self):
        self.execute = AsyncMock()
        self._add_calls = []
        self._add_all_calls = []
        self.flush = AsyncMock()
        self.commit = AsyncMock()
        self.refresh = AsyncMock()
        self._new = []

    def add(self, obj):
        """模拟 add 方法，跟踪新对象"""
        self._add_calls.append(obj)
        self._new.append(obj)

    def add_all(self, objects):
        """模拟 add_all 方法"""
        self._add_all_calls.append(objects)
        self._new.extend(objects)

    @property
    def new(self):
        return self._new

    class _AsyncCM:
        """异步上下文管理器"""

        def __await__(self):
            return iter([])

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    def begin(self):
        """模拟异步事务上下文"""
        return self._AsyncCM()


def make_mock_row(data):
    """创建具名 mock 行对象（支持属性访问和索引访问）

    Args:
        data: 字典或元组，如果是元组则按位置映射到预定义字段
    """
    row = MagicMock()

    # 支持索引访问 (row[0], row[1], ...)
    if isinstance(data, (list, tuple)):
        for i, value in enumerate(data):
            setattr(row, f"_{i}", value)
        # 只设置一次 __getitem__
        row.__getitem__ = MagicMock(side_effect=lambda i, d=data: d[i])

    if isinstance(data, dict):
        for key, value in data.items():
            setattr(row, key, value)
        return row

    # 元组数据，根据长度和上下文推断字段
    # 4 元素：(id, name, company_id, total_amount) - Top 客户查询
    if len(data) == 4:
        setattr(row, "id", data[0])
        setattr(row, "name", data[1])
        setattr(row, "company_id", data[2])
        setattr(row, "total_amount", data[3])
    # 3 元素：(year, month, total_amount) - 消耗趋势
    # 或 (device_type, total_quantity, total_amount) - 设备类型分布
    # 或 (status, count, total_amount) - 结算单状态统计
    # 或 (total_balance, real_balance, bonus_balance) - 仪表盘余额
    elif len(data) == 3:
        setattr(row, "year", data[0])
        setattr(row, "month", data[1])
        setattr(row, "total_amount", data[2])
        # 检查是否是设备类型分布 (device_type, total_quantity, total_amount)
        if isinstance(data[0], str) and data[0] in ["X", "N", "L"]:
            setattr(row, "device_type", data[0])
            setattr(row, "total_quantity", data[1])
            setattr(row, "total_amount", data[2])
        # 检查是否是结算单状态统计 (status, count, total_amount)
        elif isinstance(data[0], str) and data[0] in [
            "draft",
            "pending_customer",
            "completed",
            "cancelled",
        ]:
            setattr(row, "status", data[0])
            setattr(row, "count", data[1])
            setattr(row, "total_amount", data[2])
        # 检查是否是余额统计 (total_balance, real_balance, bonus_balance)
        elif isinstance(data[0], Decimal):
            setattr(row, "total_balance", data[0])
            setattr(row, "real_balance", data[1])
            setattr(row, "bonus_balance", data[2])
    # 2 元素：(device_type, total_quantity) 或 (status, count) 或 (industry, count) 或 (None, count) 等
    elif len(data) == 2:
        setattr(row, "_0", data[0])
        setattr(row, "_1", data[1])
        # 尝试推断字段名
        # None 表示未分类
        if data[0] is None:
            setattr(row, "level", "未分类")
            setattr(row, "count", data[1])
        elif isinstance(data[0], str):
            # 设备类型
            if data[0] in ["X", "N", "L"]:
                setattr(row, "device_type", data[0])
                setattr(row, "total_quantity", data[1])
            # 结算单状态
            elif data[0] in [
                "draft",
                "pending_customer",
                "completed",
                "cancelled",
            ]:
                setattr(row, "status", data[0])
                setattr(row, "count", data[1])
            # 客户等级 (A, B, C, etc.) 或 None (未分类)
            elif data[0] in ["A", "B", "C", "D", "E"]:
                setattr(row, "level", data[0])
                setattr(row, "count", data[1])
            # None 表示未分类
            elif data[0] is None:
                setattr(row, "level", "未分类")
                setattr(row, "count", data[1])
            else:
                setattr(row, "name", data[0])
                setattr(row, "industry", data[0])
                setattr(row, "count", data[1])
                setattr(row, "health_level", data[0])
        setattr(row, "total_quantity", data[1])
        setattr(row, "count", data[1])
    # 1 元素：标量值
    elif len(data) == 1:
        setattr(row, "_0", data[0])
        setattr(row, "total_amount", data[0])
        setattr(row, "count", data[0])
    # 6 元素：(id, name, company_id, total_amount, real_amount, bonus_amount) - 余额预警
    # 或 (id, name, company_id, balance, threshold, amount_due) - 旧格式
    elif len(data) == 6:
        setattr(row, "id", data[0])
        setattr(row, "customer_id", data[0])
        setattr(row, "name", data[1])
        setattr(row, "customer_name", data[1])
        setattr(row, "company_id", data[2])
        # 检查是否是 Decimal 类型（余额预警）
        if isinstance(data[3], Decimal):
            setattr(row, "total_amount", data[3])
            setattr(row, "real_amount", data[4])
            setattr(row, "bonus_amount", data[5])
        else:
            setattr(row, "balance", data[3])
            setattr(row, "threshold", data[4])
            setattr(row, "amount_due", data[5])
    # 5 元素：(id, name, company_id, last_order_date, days_inactive) - 未下单客户
    # 或 (customer_id, customer_name, company_id, device_type, predicted_amount)
    # 或 (id, name, company_id, manager_id, manager_name) - 长期未消耗客户
    elif len(data) == 5:
        setattr(row, "id", data[0])
        setattr(row, "customer_id", data[0])
        setattr(row, "name", data[1])
        setattr(row, "customer_name", data[1])
        setattr(row, "company_id", data[2])
        setattr(row, "last_order_date", data[3])
        setattr(row, "days_inactive", data[4])
        setattr(row, "device_type", data[3])
        setattr(row, "predicted_amount", data[4])
        # 检查是否是长期未消耗客户查询
        if isinstance(data[3], int):
            setattr(row, "manager_id", data[3])
            # None 转换为 "未分配"
            if data[4] is None:
                setattr(row, "manager_name", "未分配")
            else:
                setattr(row, "manager_name", data[4])
    # 4 元素：(id, name, company_id, total_amount) - Top 客户/行业分布
    elif len(data) == 4:
        setattr(row, "id", data[0])
        setattr(row, "customer_id", data[0])
        setattr(row, "name", data[1])
        setattr(row, "company_id", data[2])
        setattr(row, "total_amount", data[3])
    # 7 元素：(id, name, company_id, device_type, pricing_type, unit_price, tiers) - 定价规则
    elif len(data) == 7:
        setattr(row, "id", data[0])
        setattr(row, "customer_id", data[0])
        setattr(row, "name", data[1])
        setattr(row, "customer_name", data[1])
        setattr(row, "company_id", data[2])
        setattr(row, "device_type", data[3])
        setattr(row, "pricing_type", data[4])
        setattr(row, "pricing_model", data[4])
        setattr(row, "unit_price", data[5])
        setattr(row, "tiers", data[6])
    # 8 元素：(id, name, company_id, device_type, pricing_type, unit_price, tiers, package_type) - 定价规则
    elif len(data) == 8:
        setattr(row, "id", data[0])
        setattr(row, "customer_id", data[0])
        setattr(row, "name", data[1])
        setattr(row, "customer_name", data[1])
        setattr(row, "company_id", data[2])
        setattr(row, "device_type", data[3])
        setattr(row, "pricing_type", data[4])
        setattr(row, "pricing_model", data[4])
        setattr(row, "unit_price", data[5])
        setattr(row, "tiers", data[6])
        setattr(row, "package_type", data[7])

    return row


def make_mock_execute_result(rows, scalar_value=None):
    """创建 execute 返回结果

    Args:
        rows: 返回的行列表（可以是元组或字典）
        scalar_value: 标量值（用于 .scalar()），默认取 rows[0][0] 如果 rows 是元组列表
    """
    # 将元组转换为具名 mock 对象
    mock_rows = [
        (
            make_mock_row(row)
            if not hasattr(row, "__dict__") and not isinstance(row, MagicMock)
            else row
        )
        for row in rows
    ]

    result = MagicMock()
    result.all = MagicMock(return_value=mock_rows)
    result.scalar_one_or_none = MagicMock(return_value=mock_rows[0] if mock_rows else None)

    # 处理 .scalar() 调用（用于 count 查询）
    if scalar_value is not None:
        result.scalar = MagicMock(return_value=scalar_value)
    elif rows and isinstance(rows[0], (list, tuple)):
        result.scalar = MagicMock(return_value=rows[0][0])
    else:
        result.scalar = MagicMock(return_value=None)

    # 处理 .first() 调用
    result.first = MagicMock(return_value=mock_rows[0] if mock_rows else None)

    scalars_result = MagicMock()
    scalars_result.all = MagicMock(return_value=mock_rows)
    scalars_result.unique = MagicMock(return_value=scalars_result)
    # .scalars().first() 链：未定义 first 会返回自动 MagicMock 而非目标行，
    # 导致被测代码读到假的 tiers/avg_amount 等（曾致健康度 5 例全挂）
    scalars_result.first = MagicMock(return_value=mock_rows[0] if mock_rows else None)
    scalars_result.scalar_one_or_none = MagicMock(return_value=mock_rows[0] if mock_rows else None)
    result.scalars.return_value = scalars_result
    return result


# ==================== Fixtures ====================


@pytest.fixture
def mock_db():
    """创建 Mock 数据库会话"""
    return MockDBSession()


@pytest.fixture
def analytics_service(mock_db):
    """创建 AnalyticsService 实例"""
    from app.services.analytics import AnalyticsService

    service = AnalyticsService(mock_db)
    yield service, mock_db


# ==================== 消耗分析测试 ====================


class TestGetConsumptionTrend:
    """get_consumption_trend 测试"""

    async def test_get_consumption_trend_success(self, analytics_service):
        """测试获取消耗趋势成功"""
        service, mock_db = analytics_service

        mock_rows = [
            {"year": 2026, "month": 1, "total_amount": Decimal("10000.00")},
            {"year": 2026, "month": 2, "total_amount": Decimal("12000.00")},
            {"year": 2026, "month": 3, "total_amount": Decimal("15000.00")},
        ]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.get_consumption_trend(
            start_date=date(2026, 1, 1), end_date=date(2026, 3, 31)
        )

        assert len(result) == 3
        assert result[0]["year"] == 2026
        assert result[0]["month"] == 1
        assert result[0]["period"] == "2026-01"
        assert result[0]["total_amount"] == 10000.00
        assert result[1]["total_amount"] == 12000.00
        assert result[2]["total_amount"] == 15000.00

    async def test_get_consumption_trend_with_customer_filter(self, analytics_service):
        """测试按客户 ID 筛选消耗趋势"""
        service, mock_db = analytics_service

        mock_rows = [{"year": 2026, "month": 3, "total_amount": Decimal("5000.00")}]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.get_consumption_trend(
            start_date=date(2026, 3, 1),
            end_date=date(2026, 3, 31),
            customer_id=100,
        )

        assert len(result) == 1
        assert result[0]["total_amount"] == 5000.00

    async def test_get_consumption_trend_empty(self, analytics_service):
        """测试空结果"""
        service, mock_db = analytics_service

        mock_db.execute.return_value = make_mock_execute_result([])

        result = await service.get_consumption_trend(
            start_date=date(2026, 1, 1), end_date=date(2026, 1, 31)
        )

        assert len(result) == 0

    async def test_get_consumption_trend_with_null_amount(self, analytics_service):
        """测试包含 null 金额的情况"""
        service, mock_db = analytics_service

        mock_rows = [
            {"year": 2026, "month": 1, "total_amount": None},
            {"year": 2026, "month": 2, "total_amount": Decimal("1000.00")},
        ]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.get_consumption_trend(
            start_date=date(2026, 1, 1), end_date=date(2026, 2, 28)
        )

        assert len(result) == 2
        assert result[0]["total_amount"] == 0.0
        assert result[1]["total_amount"] == 1000.00


class TestGetConsumptionCustomerCounts:
    """get_consumption_customer_counts 测试"""

    async def test_counts_active_and_total(self, analytics_service):
        """活跃客户数（周期内有消耗）与客户总数（不受时间范围影响）分别返回"""
        service, mock_db = analytics_service
        mock_db.execute.side_effect = [
            make_mock_execute_result([], scalar_value=12),  # active
            make_mock_execute_result([], scalar_value=100),  # total
        ]

        result = await service.get_consumption_customer_counts(
            start_date=datetime(2026, 1, 1),
            end_date=datetime(2026, 1, 31),
            account_type="正式账号",
        )

        assert result == {"active_customers": 12, "total_customers": 100}
        assert mock_db.execute.await_count == 2

    async def test_counts_zero_when_no_customers(self, analytics_service):
        """无客户时返回 0，不抛除零/空值错误"""
        service, mock_db = analytics_service
        mock_db.execute.side_effect = [
            make_mock_execute_result([], scalar_value=0),
            make_mock_execute_result([], scalar_value=None),
        ]

        result = await service.get_consumption_customer_counts(
            start_date=datetime(2026, 1, 1),
            end_date=datetime(2026, 1, 31),
        )

        assert result == {"active_customers": 0, "total_customers": 0}


class TestGetTopCustomers:
    """get_top_customers 测试"""

    async def test_get_top_customers_success(self, analytics_service):
        """测试获取 Top 客户成功"""
        service, mock_db = analytics_service

        mock_rows = [
            (1, "客户 A", 1001, Decimal("50000.00")),
            (2, "客户 B", 1002, Decimal("30000.00")),
            (3, "客户 C", 1003, Decimal("20000.00")),
        ]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.get_top_customers(
            start_date=date(2026, 1, 1), end_date=date(2026, 3, 31), limit=10
        )

        assert len(result) == 3
        assert result[0]["customer_id"] == 1
        assert result[0]["customer_name"] == "客户 A"
        assert result[0]["company_id"] == 1001
        assert result[0]["total_amount"] == 50000.00
        assert result[1]["total_amount"] == 30000.00

    async def test_get_top_customers_limit(self, analytics_service):
        """测试限制返回数量"""
        service, mock_db = analytics_service

        mock_rows = [
            (1, "客户 A", 1001, Decimal("50000.00")),
            (2, "客户 B", 1002, Decimal("30000.00")),
        ]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.get_top_customers(
            start_date=date(2026, 1, 1), end_date=date(2026, 3, 31), limit=2
        )

        assert len(result) == 2

    async def test_get_top_customers_empty(self, analytics_service):
        """测试空结果"""
        service, mock_db = analytics_service

        mock_db.execute.return_value = make_mock_execute_result([])

        result = await service.get_top_customers(
            start_date=date(2026, 1, 1), end_date=date(2026, 1, 31)
        )

        assert len(result) == 0


class TestGetDeviceTypeDistribution:
    """get_device_type_distribution 测试"""

    async def test_get_device_type_distribution_success(self, analytics_service):
        """测试获取设备类型分布成功"""
        service, mock_db = analytics_service

        mock_rows = [
            ("X", Decimal("1000"), Decimal("10000.00")),
            ("N", Decimal("500"), Decimal("7500.00")),
            ("L", Decimal("200"), Decimal("4000.00")),
        ]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.get_device_type_distribution(
            start_date=date(2026, 1, 1), end_date=date(2026, 3, 31)
        )

        assert len(result) == 3
        assert result[0]["device_type"] == "X"
        assert result[0]["total_quantity"] == 1000.0
        assert result[0]["total_amount"] == 10000.00
        assert result[1]["device_type"] == "N"
        assert result[2]["device_type"] == "L"

    async def test_get_device_type_distribution_with_customer_filter(self, analytics_service):
        """测试按客户 ID 筛选设备类型分布"""
        service, mock_db = analytics_service

        mock_rows = [("X", Decimal("500"), Decimal("5000.00"))]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.get_device_type_distribution(
            start_date=date(2026, 1, 1),
            end_date=date(2026, 3, 31),
            customer_id=100,
        )

        assert len(result) == 1
        assert result[0]["device_type"] == "X"

    async def test_get_device_type_distribution_empty(self, analytics_service):
        """测试空结果"""
        service, mock_db = analytics_service

        mock_db.execute.return_value = make_mock_execute_result([])

        result = await service.get_device_type_distribution(
            start_date=date(2026, 1, 1), end_date=date(2026, 1, 31)
        )

        assert len(result) == 0


# ==================== 回款分析测试 ====================


class TestGetInvoiceStatusStats:
    """get_invoice_status_stats 测试"""

    async def test_get_invoice_status_stats_success(self, analytics_service):
        """测试获取结算单状态统计成功"""
        service, mock_db = analytics_service

        mock_rows = [
            ("draft", 5, Decimal("5000.00")),
            ("pending_customer", 3, Decimal("3000.00")),
            ("completed", 10, Decimal("10000.00")),
            ("cancelled", 2, Decimal("1000.00")),
        ]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.get_invoice_status_stats(
            start_date=date(2026, 1, 1), end_date=date(2026, 3, 31)
        )

        assert len(result) == 4
        assert result[0]["name"] == "draft"
        assert result[0]["count"] == 5
        assert result[0]["total_amount"] == 5000.00
        assert result[1]["name"] == "pending_customer"
        assert result[2]["name"] == "completed"

    async def test_get_invoice_status_stats_empty(self, analytics_service):
        """测试空结果"""
        service, mock_db = analytics_service

        mock_db.execute.return_value = make_mock_execute_result([])

        result = await service.get_invoice_status_stats(
            start_date=date(2026, 1, 1), end_date=date(2026, 1, 31)
        )

        assert len(result) == 0

    async def test_get_invoice_status_stats_with_null_amount(self, analytics_service):
        """测试包含 null 金额"""
        service, mock_db = analytics_service

        mock_rows = [("draft", 0, None)]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.get_invoice_status_stats(
            start_date=date(2026, 1, 1), end_date=date(2026, 1, 31)
        )

        assert len(result) == 1
        assert result[0]["count"] == 0
        assert result[0]["total_amount"] == 0.0


# ==================== 健康度分析测试 ====================


class TestGetCustomerHealthStats:
    """get_customer_health_stats 测试"""

    async def test_get_customer_health_stats_success(self, analytics_service):
        """测试获取客户健康度统计成功"""
        service, mock_db = analytics_service

        # 模拟 4 次查询：active_count + total_count + warning_count + churn_count
        mock_db.execute.side_effect = [
            make_mock_execute_result([], scalar_value=50),  # active_count
            make_mock_execute_result([], scalar_value=100),  # total_count
            make_mock_execute_result([], scalar_value=10),  # warning_count
            make_mock_execute_result([], scalar_value=15),  # churn_count
        ]

        result = await service.get_customer_health_stats()

        assert result["total_customers"] == 100
        assert result["active_customers"] == 50
        assert result["inactive_customers"] == 50
        assert result["warning_customers"] == 10
        assert result["churn_risk_customers"] == 15
        assert result["active_rate"] == 50.0

    async def test_get_customer_health_stats_no_recent_customers(self, analytics_service):
        """测试无最近消耗客户（全部为流失风险）"""
        service, mock_db = analytics_service

        # 模拟 4 次查询：active_count + total_count + warning_count + churn_count
        mock_db.execute.side_effect = [
            make_mock_execute_result([], scalar_value=30),  # active_count
            make_mock_execute_result([], scalar_value=50),  # total_count
            make_mock_execute_result([], scalar_value=5),  # warning_count
            make_mock_execute_result([], scalar_value=20),  # churn_count
        ]

        result = await service.get_customer_health_stats()

        assert result["total_customers"] == 50
        assert result["active_customers"] == 30
        assert result["churn_risk_customers"] == 20

    async def test_get_customer_health_stats_all_recent(self, analytics_service):
        """测试所有客户最近都有消耗（无流失风险）"""
        service, mock_db = analytics_service

        # 模拟 4 次查询：active_count + total_count + warning_count + churn_count
        mock_db.execute.side_effect = [
            make_mock_execute_result([], scalar_value=30),  # active_count
            make_mock_execute_result([], scalar_value=50),  # total_count
            make_mock_execute_result([], scalar_value=5),  # warning_count
            make_mock_execute_result([], scalar_value=0),  # churn_count
        ]

        result = await service.get_customer_health_stats()

        assert result["churn_risk_customers"] == 0

    async def test_get_customer_health_stats_zero_total(self, analytics_service):
        """测试总客户数为 0 的情况"""
        service, mock_db = analytics_service

        # 模拟 4 次查询：active_count + total_count + warning_count + churn_count
        mock_db.execute.side_effect = [
            make_mock_execute_result([], scalar_value=0),  # active_count
            make_mock_execute_result([], scalar_value=0),  # total_count
            make_mock_execute_result([], scalar_value=0),  # warning_count
            make_mock_execute_result([], scalar_value=0),  # churn_count
        ]

        result = await service.get_customer_health_stats()

        assert result["total_customers"] == 0
        assert result["active_rate"] == 0  # 避免除零错误


class TestGetBalanceWarningList:
    """get_balance_warning_list 测试"""

    async def test_get_balance_warning_list_success(self, analytics_service):
        """测试获取余额预警客户列表成功"""
        service, mock_db = analytics_service

        mock_rows = [
            (
                1,
                "客户 A",
                1001,
                Decimal("500.00"),
                Decimal("400.00"),
                Decimal("100.00"),
            ),
            (
                2,
                "客户 B",
                1002,
                Decimal("800.00"),
                Decimal("600.00"),
                Decimal("200.00"),
            ),
        ]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.get_balance_warning_list(threshold=1000)

        assert len(result) == 2
        assert result[0]["customer_id"] == 1
        assert result[0]["customer_name"] == "客户 A"
        assert result[0]["company_id"] == 1001
        assert result[0]["total_amount"] == 500.00
        assert result[0]["real_amount"] == 400.00
        assert result[0]["bonus_amount"] == 100.00
        assert result[1]["total_amount"] == 800.00

    async def test_get_balance_warning_list_empty(self, analytics_service):
        """测试空结果（无预警客户）"""
        service, mock_db = analytics_service

        mock_db.execute.return_value = make_mock_execute_result([])

        result = await service.get_balance_warning_list(threshold=1000)

        assert len(result) == 0

    async def test_get_balance_warning_list_custom_threshold(self, analytics_service):
        """测试自定义阈值"""
        service, mock_db = analytics_service

        mock_rows = [
            (
                1,
                "客户 A",
                1001,
                Decimal("2000.00"),
                Decimal("1500.00"),
                Decimal("500.00"),
            ),
        ]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.get_balance_warning_list(threshold=5000)

        assert len(result) == 1
        assert result[0]["total_amount"] == 2000.00


class TestGetInactiveCustomers:
    """get_inactive_customers 测试"""

    async def test_get_inactive_customers_success(self, analytics_service):
        """测试获取长期未消耗客户成功"""
        service, mock_db = analytics_service

        # 优化后：单次查询（使用子查询）
        mock_rows = [
            (1, "客户 A", 1001, 1, "经理 A"),
            (2, "客户 B", 1002, 2, None),  # manager_name 为 None
        ]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.get_inactive_customers(days=90)

        assert len(result) == 2
        assert result[0]["customer_id"] == 1
        assert result[0]["customer_name"] == "客户 A"
        assert result[0]["manager_name"] == "经理 A"
        assert result[1]["customer_id"] == 2
        assert result[1]["manager_name"] == "未分配"  # None 转为"未分配"

    async def test_get_inactive_customers_all_recent(self, analytics_service):
        """测试所有客户最近都有消耗"""
        service, mock_db = analytics_service

        # 优化后：单次查询，返回空结果
        mock_db.execute.return_value = make_mock_execute_result([])

        result = await service.get_inactive_customers(days=90)

        assert len(result) == 0

    async def test_get_inactive_customers_empty(self, analytics_service):
        """测试无任何消耗记录的客户"""
        service, mock_db = analytics_service

        # 优化后：单次查询，返回空结果
        mock_db.execute.return_value = make_mock_execute_result([])

        result = await service.get_inactive_customers(days=90)

        assert len(result) == 0


# ==================== 画像分析测试 ====================


class TestGetIndustryDistribution:
    """get_industry_distribution 测试"""

    async def test_get_industry_distribution_success(self, analytics_service):
        """测试获取行业分布成功"""
        service, mock_db = analytics_service

        mock_rows = [
            ("房地产", 30),
            ("制造业", 25),
            ("零售业", 20),
            ("未分类", 5),
        ]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.get_industry_distribution()

        assert len(result) == 4
        total = 80
        assert result[0]["industry"] == "房地产"
        assert result[0]["count"] == 30
        assert result[0]["percentage"] == round(30 / total * 100, 2)
        assert result[1]["industry"] == "制造业"
        assert result[2]["industry"] == "零售业"

    async def test_get_industry_distribution_empty(self, analytics_service):
        """测试空结果"""
        service, mock_db = analytics_service

        mock_db.execute.return_value = make_mock_execute_result([])

        result = await service.get_industry_distribution()

        assert len(result) == 0

    async def test_get_industry_distribution_single(self, analytics_service):
        """测试只有一个行业"""
        service, mock_db = analytics_service

        mock_rows = [("房地产", 100)]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.get_industry_distribution()

        assert len(result) == 1
        assert result[0]["percentage"] == 100.0


class TestGetRealEstateStats:
    """get_real_estate_stats 测试"""

    async def test_get_real_estate_stats_success(self, analytics_service):
        """测试获取房产客户统计成功"""
        service, mock_db = analytics_service

        mock_db.execute.side_effect = [
            make_mock_execute_result([], scalar_value=100),  # total
            make_mock_execute_result([], scalar_value=40),  # real_estate
            make_mock_execute_result([], scalar_value=0),  # profile_count
        ]

        result = await service.get_real_estate_stats()

        assert result["total_customers"] == 100
        assert result["real_estate_customers"] == 40
        assert result["non_real_estate_customers"] == 60
        assert result["real_estate_percentage"] == 40.0

    async def test_get_real_estate_stats_zero_total(self, analytics_service):
        """测试总客户数为 0"""
        service, mock_db = analytics_service
        mock_db.execute.side_effect = [
            make_mock_execute_result([], scalar_value=0),  # total
            make_mock_execute_result([], scalar_value=0),  # real_estate
            make_mock_execute_result([], scalar_value=0),  # profile_count
        ]

        result = await service.get_real_estate_stats()

        assert result["total_customers"] == 0
        assert result["real_estate_percentage"] == 0  # 避免除零错误


class TestGetRealEstateIndustryStats:
    """get_real_estate_industry_stats 测试"""

    async def test_real_estate_industry_stats_success(self, analytics_service):
        """测试正常数据返回：多个房产行业子分类"""
        service, mock_db = analytics_service

        mock_rows = [
            {"name": "房产经纪", "count": 1},
            {"name": "房产ERP", "count": 1},
            {"name": "房产平台", "count": 1},
        ]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.get_real_estate_industry_stats()

        assert len(result) == 3
        industries = {item["industry"] for item in result}
        assert industries == {"房产经纪", "房产ERP", "房产平台"}
        for item in result:
            assert item["count"] == 1
            assert item["percentage"] == round(1 / 3 * 100, 2)

    async def test_real_estate_industry_stats_empty(self, analytics_service):
        """测试空数据库返回空列表"""
        service, mock_db = analytics_service

        mock_db.execute.return_value = make_mock_execute_result([])

        result = await service.get_real_estate_industry_stats()

        assert len(result) == 0

    async def test_real_estate_industry_stats_isolation(self, analytics_service):
        """测试房产与非房产客户正确隔离：is_real_estate=False 的客户不计入统计"""
        service, mock_db = analytics_service

        # 模拟 SQL 过滤后只返回房产行业数据（非房产客户已被 WHERE 条件排除）
        mock_rows = [
            {"name": "房产经纪", "count": 2},
        ]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.get_real_estate_industry_stats()

        assert len(result) == 1
        assert result[0]["industry"] == "房产经纪"
        assert result[0]["count"] == 2
        assert result[0]["percentage"] == 100.0


# ==================== 预测回款测试 ====================


class TestPredictMonthlyPayment:
    """predict_monthly_payment 测试"""

    async def test_predict_monthly_payment_success(self, analytics_service):
        """测试预测月度回款成功"""
        service, mock_db = analytics_service

        # predict_monthly_payment 执行单次联合查询（DailyConsumption 子查询 + JOIN Customer/PricingRule）
        # 返回行包含: customer_id, customer_name, company_id, device_type, total_cost, total_orders, pricing_type
        mock_rows = [
            {
                "customer_id": 1,
                "customer_name": "客户 A",
                "company_id": "COMP001",
                "device_type": "X",
                "total_cost": Decimal("1000"),
                "total_orders": 1000,
                "pricing_type": "fixed",
            }
        ]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.predict_monthly_payment(year=2026, month=4)

        assert len(result) == 1
        assert result[0]["customer_id"] == 1
        assert result[0]["customer_name"] == "客户 A"
        assert result[0]["device_type"] == "X"
        assert result[0]["quantity"] == 1000.0
        assert result[0]["pricing_type"] == "fixed"
        assert result[0]["predicted_amount"] == 1000.00  # 直接用 total_cost

    async def test_predict_monthly_payment_with_customer_filter(self, analytics_service):
        """测试按客户 ID 筛选预测"""
        service, mock_db = analytics_service

        mock_rows = [
            {
                "customer_id": 1,
                "customer_name": "客户 A",
                "company_id": "COMP001",
                "device_type": "X",
                "total_cost": Decimal("500"),
                "total_orders": 500,
                "pricing_type": "fixed",
            }
        ]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.predict_monthly_payment(year=2026, month=4, customer_id=1)

        assert len(result) == 1
        assert result[0]["quantity"] == 500.0
        assert result[0]["predicted_amount"] == 500.00  # 直接用 total_cost

    async def test_predict_monthly_payment_empty_pricing(self, analytics_service):
        """测试无定价规则"""
        service, mock_db = analytics_service

        mock_db.execute.return_value = make_mock_execute_result([])

        result = await service.predict_monthly_payment(year=2026, month=4)

        assert len(result) == 0

    async def test_predict_monthly_payment_tiered_pricing(self, analytics_service):
        """测试阶梯定价预测"""
        service, mock_db = analytics_service

        mock_rows = [
            {
                "customer_id": 1,
                "customer_name": "客户 A",
                "company_id": "COMP001",
                "device_type": "X",
                "total_cost": Decimal("600"),
                "total_orders": 600,
                "pricing_type": "tiered",
            }
        ]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.predict_monthly_payment(year=2026, month=4)

        assert len(result) == 1
        assert result[0]["predicted_amount"] == 600.00  # 直接用 total_cost

    async def test_predict_monthly_payment_package_pricing(self, analytics_service):
        """测试套餐定价预测"""
        service, mock_db = analytics_service

        mock_rows = [
            {
                "customer_id": 1,
                "customer_name": "客户 A",
                "company_id": "COMP001",
                "device_type": "L",
                "total_cost": Decimal("1000"),
                "total_orders": 1000,
                "pricing_type": "package",
            }
        ]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.predict_monthly_payment(year=2026, month=4)

        assert len(result) == 1
        assert result[0]["predicted_amount"] == 1000.00  # 直接用 total_cost  # 套餐 A 价格


# ==================== 首页仪表盘测试 ====================


class TestGetDashboardStats:
    """get_dashboard_stats 测试"""

    async def test_get_dashboard_stats_success(self, analytics_service):
        """测试扩展字段：低余额/待回款/同步健康/环比"""
        service, mock_db = analytics_service

        with patch("app.services.analytics.datetime") as mock_datetime:
            mock_datetime.utcnow.return_value = datetime(2026, 4, 3, 12, 0, 0)
            mock_datetime.now.return_value = datetime(2026, 4, 3, 12, 0, 0)
            mock_datetime.side_effect = lambda *args, **kw: datetime(*args, **kw)

            def make_count(value):
                return make_mock_execute_result([], scalar_value=value)

            balance_row = MagicMock(
                total_customers=100,
                key_customers=20,
                total_balance=Decimal("50000.00"),
                real_balance=Decimal("40000.00"),
                bonus_balance=Decimal("10000.00"),
            )
            invoice_row = MagicMock(
                month_invoice_count=15,
                pending_confirmation=5,
                month_consumption=Decimal("25000.00"),
            )
            outstanding_row = MagicMock(
                pending_payment_count=3, pending_payment_amount=Decimal("25000.00")
            )
            sync_rate_row = MagicMock(success=4, partial=1, failed=2)
            schedule_row = MagicMock(sync_time="01:00")

            mock_db.execute.side_effect = [
                make_mock_execute_result([balance_row]),  # 查询1 客户统计
                make_mock_execute_result([invoice_row]),  # 查询2 结算单统计
                make_count(5),  # 查询3 低余额客户数
                make_mock_execute_result([outstanding_row]),  # 查询4 待回款
                make_mock_execute_result([sync_rate_row]),  # 同步成功率汇总
                make_count(2),  # 近7天异常任务
                make_count("2026-04-02 10:00:00"),  # 最近同步时间
                make_mock_execute_result([schedule_row]),  # 排程配置
                make_count(90),  # 上月末存量客户
                make_count(20000),  # 上月消耗
            ]

            result = await service.get_dashboard_stats()

            # 旧字段保持
            assert result["total_customers"] == 100
            assert result["key_customers"] == 20
            assert result["total_balance"] == 50000.00
            assert result["month_invoice_count"] == 15
            assert result["pending_confirmation"] == 5
            assert result["month_consumption"] == 25000.00
            # 新字段
            assert result["low_balance_count"] == 5
            assert result["pending_payment_amount"] == 25000.0
            assert result["pending_payment_count"] == 3
            assert result["sync_success_rate"] == round((4 + 1 * 0.5) / 7, 4)
            assert result["abnormal_task_count"] == 2
            assert result["last_sync_time"] == "2026-04-02 10:00:00"
            assert result["next_sync_time"] is not None
            assert result["total_customers_mom_pct"] == round((100 - 90) / 90 * 100, 1)
            assert result["month_consumption_mom_pct"] == round((25000 - 20000) / 20000 * 100, 1)

    async def test_get_dashboard_stats_empty(self, analytics_service):
        """测试空数据：sync 字段为 None/0，环比为 None"""
        service, mock_db = analytics_service

        with patch("app.services.analytics.datetime") as mock_datetime:
            mock_datetime.utcnow.return_value = datetime(2026, 4, 3, 12, 0, 0)
            mock_datetime.now.return_value = datetime(2026, 4, 3, 12, 0, 0)
            mock_datetime.side_effect = lambda *args, **kw: datetime(*args, **kw)

            def make_count(value):
                return make_mock_execute_result([], scalar_value=value)

            balance_row = MagicMock(
                total_customers=0,
                key_customers=0,
                total_balance=None,
                real_balance=None,
                bonus_balance=None,
            )
            invoice_row = MagicMock(
                month_invoice_count=0,
                pending_confirmation=0,
                month_consumption=None,
            )
            outstanding_row = MagicMock(pending_payment_count=0, pending_payment_amount=None)
            sync_rate_row = MagicMock(success=0, partial=0, failed=0)

            mock_db.execute.side_effect = [
                make_mock_execute_result([balance_row]),
                make_mock_execute_result([invoice_row]),
                make_count(0),  # 低余额
                make_mock_execute_result([outstanding_row]),  # 待回款
                make_mock_execute_result([sync_rate_row]),  # 同步汇总
                make_count(0),  # 异常任务
                make_count(None),  # 最近同步
                make_mock_execute_result([]),  # 排程（空）
                make_count(0),  # 上月末存量
                make_count(None),  # 上月消耗
            ]

            result = await service.get_dashboard_stats()

            assert result["total_customers"] == 0
            assert result["month_consumption"] == 0.0
            assert result["low_balance_count"] == 0
            assert result["pending_payment_amount"] == 0.0
            assert result["pending_payment_count"] == 0
            assert result["sync_success_rate"] is None  # 无同步记录
            assert result["abnormal_task_count"] == 0
            assert result["last_sync_time"] is None
            assert result["next_sync_time"] is None
            assert result["total_customers_mom_pct"] is None
            assert result["month_consumption_mom_pct"] is None


class TestGetDashboardTodos:
    """get_dashboard_todos 测试"""

    async def test_todos_default_items(self, analytics_service):
        """基础 4 项（低余额/逾期/临期/流失风险），无审批项"""
        service, mock_db = analytics_service

        def make_count(value):
            return make_mock_execute_result([], scalar_value=value)

        overdue_row = MagicMock(count=1, amount=Decimal("8000.00"))
        due_soon_row = MagicMock(count=4, amount=Decimal("12000.00"))

        mock_db.execute.side_effect = [
            make_count(3),  # 低余额
            make_mock_execute_result([overdue_row]),  # 逾期
            make_mock_execute_result([due_soon_row]),  # 临期
            make_count(2),  # 流失风险
        ]

        result = await service.get_dashboard_todos(mine_user_id=1)

        ids = [t["id"] for t in result]
        assert ids == ["low_balance", "overdue_invoices", "due_soon", "churn_risk"]
        # urgency 降序
        urgencies = [t["urgency"] for t in result]
        assert urgencies == sorted(urgencies, reverse=True)
        item = next(t for t in result if t["id"] == "overdue_invoices")
        assert item["count"] == 1
        assert item["amount"] == 8000.0
        assert item["action_url"] == "/billing/invoices?status=overdue"
        assert item["priority"] == "high"

    async def test_todos_with_permission_items(self, analytics_service):
        """含待运营确认/待销售审批项"""
        service, mock_db = analytics_service

        def make_count(value):
            return make_mock_execute_result([], scalar_value=value)

        overdue_row = MagicMock(count=0, amount=None)
        due_soon_row = MagicMock(count=0, amount=None)

        mock_db.execute.side_effect = [
            make_count(0),  # 低余额
            make_mock_execute_result([overdue_row]),  # 逾期
            make_mock_execute_result([due_soon_row]),  # 临期
            make_count(0),  # 流失风险
            make_count(7),  # 待运营确认
            make_count(5),  # 待销售审批
        ]

        result = await service.get_dashboard_todos(
            mine_user_id=2,
            include_ops_pending=True,
            include_sales_pending=True,
        )

        ids = [t["id"] for t in result]
        assert "pending_ops" in ids
        assert "pending_sales" in ids
        ops_item = next(t for t in result if t["id"] == "pending_ops")
        sales_item = next(t for t in result if t["id"] == "pending_sales")
        assert ops_item["count"] == 7
        assert ops_item["action_url"] == "/billing/invoices?status=pending_ops"
        assert sales_item["count"] == 5
        assert sales_item["priority"] == "high"

    async def test_todos_with_vr_items(self, analytics_service):
        """含 VR 待客服主管/销售/减免审批项"""
        service, mock_db = analytics_service

        def make_count(value):
            return make_mock_execute_result([], scalar_value=value)

        overdue_row = MagicMock(count=0, amount=None)
        due_soon_row = MagicMock(count=0, amount=None)

        mock_db.execute.side_effect = [
            make_count(0),  # 低余额
            make_mock_execute_result([overdue_row]),  # 逾期
            make_mock_execute_result([due_soon_row]),  # 临期
            make_count(0),  # 流失风险
            make_count(2),  # VR 待客服主管
            make_count(3),  # VR 待销售
            make_count(1),  # VR 待减免
        ]

        result = await service.get_dashboard_todos(
            mine_user_id=2,
            include_vr_cs_pending=True,
            include_vr_sales_pending=True,
            include_vr_discount_pending=True,
            current_user_id=2,
        )

        by_id = {t["id"]: t for t in result}
        assert by_id["vr_pending_cs"]["count"] == 2
        assert by_id["vr_pending_sales"]["count"] == 3
        assert (
            by_id["vr_pending_sales"]["action_url"]
            == "/billing/vr-settlements?status=pending_sales"
        )
        assert by_id["vr_pending_discount"]["count"] == 1
        assert by_id["vr_pending_discount"]["priority"] == "high"


# ==================== 边缘情况测试 ====================


class TestEdgeCases:
    """边缘情况测试"""

    async def test_get_consumption_trend_single_month(self, analytics_service):
        """测试单月消耗趋势"""
        service, mock_db = analytics_service

        mock_rows = [(2026, 3, Decimal("10000.00"))]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.get_consumption_trend(
            start_date=date(2026, 3, 1), end_date=date(2026, 3, 31)
        )

        assert len(result) == 1
        assert result[0]["period"] == "2026-03"
        assert result[0]["total_amount"] == 10000.00

    async def test_get_top_customers_tie(self, analytics_service):
        """测试 Top 客户金额相同"""
        service, mock_db = analytics_service

        mock_rows = [
            (1, "客户 A", "COMP001", Decimal("10000.00")),
            (2, "客户 B", "COMP002", Decimal("10000.00")),
        ]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.get_top_customers(
            start_date=date(2026, 1, 1), end_date=date(2026, 3, 31), limit=2
        )

        assert len(result) == 2
        assert result[0]["total_amount"] == result[1]["total_amount"]

    async def test_get_balance_warning_list_boundary(self, analytics_service):
        """测试余额预警边界值"""
        service, mock_db = analytics_service

        # 余额正好等于阈值，不应该出现在预警列表中
        mock_rows = [
            (
                1,
                "客户 A",
                "COMP001",
                Decimal("999.99"),
                Decimal("800.00"),
                Decimal("199.99"),
            ),
        ]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.get_balance_warning_list(threshold=1000)

        assert len(result) == 1
        assert result[0]["total_amount"] == 999.99

    async def test_get_customer_health_stats_all_zero(self, analytics_service):
        """测试所有统计为 0"""
        service, mock_db = analytics_service

        mock_db.execute.side_effect = [
            make_mock_execute_result([], scalar_value=0),
            make_mock_execute_result([], scalar_value=0),
            make_mock_execute_result([], scalar_value=0),
            make_mock_execute_result([]),
            make_mock_execute_result([]),
        ]

        result = await service.get_customer_health_stats()

        assert result["total_customers"] == 0
        assert result["active_customers"] == 0
        assert result["warning_customers"] == 0
        assert result["churn_risk_customers"] == 0
        assert result["active_rate"] == 0

    async def test_get_industry_distribution_percentage_sum(self, analytics_service):
        """测试行业分布百分比总和"""
        service, mock_db = analytics_service

        mock_rows = [
            ("房地产", 50),
            ("制造业", 30),
            ("零售业", 20),
        ]
        mock_db.execute.return_value = make_mock_execute_result(mock_rows)

        result = await service.get_industry_distribution()

        total_percentage = sum(item["percentage"] for item in result)
        assert abs(total_percentage - 100.0) < 0.01  # 允许浮点误差


# ==================== 余额趋势测试 ====================


class TestBalanceTrendService:
    """get_balance_trend 测试"""

    async def test_get_balance_trend_success(self, analytics_service):
        """测试获取余额趋势成功 - 返回 6 个月数据"""
        service, mock_db = analytics_service

        with patch("app.services.analytics.datetime") as mock_datetime:
            mock_datetime.utcnow.return_value = datetime(2026, 4, 15, 12, 0, 0)
            mock_datetime.side_effect = lambda *args, **kw: datetime(*args, **kw)

            # 模拟 5 次查询：当前余额 + 充值记录 + 结算单 + 历史充值 + 历史结算
            balance_row = MagicMock()
            balance_row.total_amount = Decimal("50000.00")
            balance_row.real_amount = Decimal("40000.00")
            balance_row.bonus_amount = Decimal("10000.00")

            recharge_row1 = MagicMock()
            recharge_row1.year = 2026
            recharge_row1.month = 3
            recharge_row1.real_amount = Decimal("5000.00")
            recharge_row1.bonus_amount = Decimal("1000.00")

            recharge_row2 = MagicMock()
            recharge_row2.year = 2026
            recharge_row2.month = 2
            recharge_row2.real_amount = Decimal("3000.00")
            recharge_row2.bonus_amount = Decimal("500.00")

            recharge_rows = [recharge_row1, recharge_row2]

            invoice_row1 = MagicMock()
            invoice_row1.year = 2026
            invoice_row1.month = 3
            invoice_row1.total_amount = Decimal("8000.00")

            invoice_row2 = MagicMock()
            invoice_row2.year = 2026
            invoice_row2.month = 2
            invoice_row2.total_amount = Decimal("6000.00")

            invoice_rows = [invoice_row1, invoice_row2]

            # 历史充值 - 返回 None
            hist_recharge_row = MagicMock()
            hist_recharge_row.real_amount = None
            hist_recharge_row.bonus_amount = None

            # 历史结算 - 返回 None
            hist_invoice_row = MagicMock()
            hist_invoice_row.total_amount = None

            mock_db.execute.side_effect = [
                make_mock_execute_result([balance_row]),  # 当前余额
                make_mock_execute_result(recharge_rows),  # 充值记录
                make_mock_execute_result(invoice_rows),  # 结算单
                make_mock_execute_result([hist_recharge_row]),  # 历史充值
                make_mock_execute_result([hist_invoice_row]),  # 历史结算
            ]

            result = await service.get_balance_trend(customer_id=1, months=6)

            assert len(result) == 6
            # 验证返回字段
            for item in result:
                assert "month" in item
                assert "total_amount" in item
                assert "real_amount" in item
                assert "bonus_amount" in item

    async def test_get_balance_trend_no_data(self, analytics_service):
        """测试无余额数据时返回空列表"""
        service, mock_db = analytics_service

        with patch("app.services.analytics.datetime") as mock_datetime:
            mock_datetime.utcnow.return_value = datetime(2026, 4, 15, 12, 0, 0)
            mock_datetime.side_effect = lambda *args, **kw: datetime(*args, **kw)

            # 当前余额为 None
            balance_row = MagicMock()
            balance_row.total_amount = None
            balance_row.real_amount = None
            balance_row.bonus_amount = None

            mock_db.execute.side_effect = [
                make_mock_execute_result([balance_row]),  # 当前余额为 None，直接返回空列表
            ]

            result = await service.get_balance_trend(customer_id=1, months=6)

            assert result == []


# ==================== 客户健康度评分测试 ====================


class TestCustomerHealthScoreService:
    """get_customer_health_score 测试"""

    async def test_get_health_score_success(self, analytics_service):
        """测试获取健康度评分成功"""
        service, mock_db = analytics_service

        with patch("app.services.analytics.datetime") as mock_datetime:
            mock_datetime.utcnow.return_value = datetime(2026, 4, 15, 12, 0, 0)
            mock_datetime.side_effect = lambda *args, **kw: datetime(*args, **kw)

            # 模拟查询：
            # 1. DailyConsumption 聚合（近30天实际用量）
            usage_row = MagicMock()
            usage_row.total_quantity = Decimal("800")

            # 2. PricingRule（从 tiers 提取预期用量）
            pricing_row = MagicMock()
            pricing_row.tiers = [
                {"min": 0, "max": 500, "price": 10},
                {"min": 501, "max": 1000, "price": 8},
            ]

            # 3. CustomerBalance（当前余额）
            balance_row = MagicMock()
            balance_row.total_amount = Decimal("15000.00")
            balance_row.real_amount = Decimal("12000.00")
            balance_row.bonus_amount = Decimal("3000.00")

            # 4. 月均消耗（过去90天平均）
            avg_consumption_row = MagicMock()
            avg_consumption_row.avg_amount = Decimal("5000.00")

            # 5. 总结算单数
            total_invoices_row = MagicMock()
            total_invoices_row.total_count = 10

            # 6. 按时付款结算单单数
            paid_invoices_row = MagicMock()
            paid_invoices_row.paid_count = 8

            # get_customer_health_score 首个 execute 是 customer_stmt（存在性+资格校验）
            customer_row = MagicMock()
            customer_row.is_settlement_enabled = True
            customer_row.account_type = "正式客户"

            mock_db.execute.side_effect = [
                make_mock_execute_result([customer_row]),  # 客户存在性与资格
                make_mock_execute_result([usage_row]),  # 实际用量
                make_mock_execute_result([pricing_row]),  # 定价规则
                make_mock_execute_result([balance_row]),  # 当前余额
                make_mock_execute_result([avg_consumption_row]),  # 月均消耗
                make_mock_execute_result([], scalar_value=10),  # 总结算单数
                make_mock_execute_result([], scalar_value=8),  # 按时付款数
            ]

            result = await service.get_customer_health_score(customer_id=1)

            # 验证返回结构
            assert "score" in result
            assert "usage_rate" in result
            assert "balance_rate" in result
            assert "payment_rate" in result
            assert "health_level" in result

            # 用量达标率 = min(800/1000, 1.0) * 100 = 80 (从 tiers[-1].max=1000)
            assert result["usage_rate"] == 80.0
            # 余额充足率 = min(15000/5000, 1.0) * 100 = 100
            assert result["balance_rate"] == 100.0
            # 回款及时率 = 8/10 * 100 = 80
            assert result["payment_rate"] == 80.0
            # 健康度 = 80*0.5 + 100*0.3 + 80*0.2 = 40 + 30 + 16 = 86
            assert result["score"] == 86.0
            assert result["health_level"] == "healthy"

    async def test_get_health_score_unbounded_last_tier(self, analytics_service):
        """末档无上界（max=null）时用量维度必须参与评分

        规范阶梯形态允许末档 max 为 null（无上界，见 utils/tiers.py）。早期实现取
        tiers[-1].get("max")，该形态下 expected_usage 恒为 0 → 落入「预期用量 = 实际用量」
        回退 → usage_rate 恒为 100%，占健康度 50% 权重的用量维度实际失效、掩盖用量不足。
        本用例在该形态下断言预期用量取末档入口边界（501）。
        """
        service, mock_db = analytics_service

        with patch("app.services.analytics.datetime") as mock_datetime:
            mock_datetime.utcnow.return_value = datetime(2026, 4, 15, 12, 0, 0)
            mock_datetime.side_effect = lambda *args, **kw: datetime(*args, **kw)

            usage_row = MagicMock()
            usage_row.total_quantity = Decimal("250")

            pricing_row = MagicMock()
            pricing_row.tiers = [
                {"min": 0, "max": 500, "price": 10},
                {"min": 501, "max": None, "price": 8},
            ]

            balance_row = MagicMock()
            balance_row.total_amount = Decimal("15000.00")
            balance_row.real_amount = Decimal("12000.00")
            balance_row.bonus_amount = Decimal("3000.00")

            avg_consumption_row = MagicMock()
            avg_consumption_row.avg_amount = Decimal("5000.00")

            # get_customer_health_score 首个 execute 是 customer_stmt（存在性+资格校验）
            customer_row = MagicMock()
            customer_row.is_settlement_enabled = True
            customer_row.account_type = "正式客户"

            mock_db.execute.side_effect = [
                make_mock_execute_result([customer_row]),  # 客户存在性与资格
                make_mock_execute_result([usage_row]),  # 实际用量
                make_mock_execute_result([pricing_row]),  # 定价规则
                make_mock_execute_result([balance_row]),  # 当前余额
                make_mock_execute_result([avg_consumption_row]),  # 月均消耗
                make_mock_execute_result([], scalar_value=10),  # 总结算单数
                make_mock_execute_result([], scalar_value=8),  # 按时付款数
            ]

            result = await service.get_customer_health_score(customer_id=1)

            # 预期用量 = 末档入口边界 501 → 250/501 = 49.9%（未修复时为 100.0%）
            assert result["usage_rate"] == 49.9
            assert result["balance_rate"] == 100.0
            assert result["payment_rate"] == 80.0
            # 49.9*0.5 + 100*0.3 + 80*0.2 = 70.95（未修复时为 86.0）
            assert result["score"] == 70.95
            assert result["health_level"] == "normal"

    async def test_get_health_score_flat_pricing_uses_history_baseline(self, analytics_service):
        """平板定价（单档无界且首档 min=0）改用历史基线，用量下滑必须被识别

        该形态（模板推荐的统一定价写法 `[{"min":0,"max":null,"price":5}]`）没有任何阈值参照：
        末档 `max` 为 null、入口 `min` 为 0。旧实现回退为 `expected_usage = actual_usage`，
        达标率恒为 100%，占健康度 50% 权重的用量维度形同虚设。

        现改为「前 90 天（第 31~120 天）日均 × 30」作预期 —— 即客户自身历史节奏：
        用量上涨时封顶 100%，用量回落时低于 100%。
        """
        service, mock_db = analytics_service

        with patch("app.services.analytics.datetime") as mock_datetime:
            mock_datetime.utcnow.return_value = datetime(2026, 4, 15, 12, 0, 0)
            mock_datetime.side_effect = lambda *args, **kw: datetime(*args, **kw)

            usage_row = MagicMock()
            usage_row.total_quantity = Decimal("150")  # 近 30 天用量腰斩

            pricing_row = MagicMock()
            pricing_row.tiers = [{"min": 0, "max": None, "price": 5}]

            baseline_row = MagicMock()
            baseline_row.total_quantity = Decimal("900")  # 前 90 天合计 900
            # 窗口起点 = 120 天前（2025-12-16）→ 覆盖满 90 天，日均 900/90 = 10 → 预期 10*30 = 300
            baseline_row.earliest = date(2025, 12, 16)

            balance_row = MagicMock()
            balance_row.total_amount = Decimal("15000.00")
            balance_row.real_amount = Decimal("12000.00")
            balance_row.bonus_amount = Decimal("3000.00")

            avg_consumption_row = MagicMock()
            avg_consumption_row.avg_amount = Decimal("5000.00")

            # get_customer_health_score 首个 execute 是 customer_stmt（存在性+资格校验）
            customer_row = MagicMock()
            customer_row.is_settlement_enabled = True
            customer_row.account_type = "正式客户"

            mock_db.execute.side_effect = [
                make_mock_execute_result([customer_row]),  # 客户存在性与资格
                make_mock_execute_result([usage_row]),  # 实际用量
                make_mock_execute_result([pricing_row]),  # 定价规则
                make_mock_execute_result([baseline_row]),  # 历史基线
                make_mock_execute_result([balance_row]),  # 当前余额
                make_mock_execute_result([avg_consumption_row]),  # 月均消耗
                make_mock_execute_result([], scalar_value=10),  # 总结算单数
                make_mock_execute_result([], scalar_value=8),  # 按时付款数
            ]

            result = await service.get_customer_health_score(customer_id=1)

            # 预期用量 = 900/90*30 = 300 → 150/300 = 50%（旧实现为 100.0%）
            assert result["usage_rate"] == 50.0
            assert result["balance_rate"] == 100.0
            assert result["payment_rate"] == 80.0
            # 50*0.5 + 100*0.3 + 80*0.2 = 25 + 30 + 16 = 71（旧实现为 86.0）
            assert result["score"] == 71.0
            assert result["health_level"] == "normal"

    async def test_get_health_score_baseline_scales_by_covered_days(self, analytics_service):
        """开户不足 90 天时按窗口内实际覆盖天数折算，避免预期用量被低估

        基线窗口是固定的 90 天；若客户只有 30 天历史，直接用 900/90 会把日均算成实际的一半，
        导致达标率虚高。此处按覆盖天数折算（900/30*30 = 900）。
        """
        service, mock_db = analytics_service

        with patch("app.services.analytics.datetime") as mock_datetime:
            mock_datetime.utcnow.return_value = datetime(2026, 4, 15, 12, 0, 0)
            mock_datetime.side_effect = lambda *args, **kw: datetime(*args, **kw)

            usage_row = MagicMock()
            usage_row.total_quantity = Decimal("450")

            pricing_row = MagicMock()
            pricing_row.tiers = [{"min": 0, "max": None, "price": 5}]

            baseline_row = MagicMock()
            baseline_row.total_quantity = Decimal("900")
            # 窗口内只有 31 天数据：起点 = 60 天前（2026-02-14）
            baseline_row.earliest = date(2026, 2, 14)

            balance_row = MagicMock()
            balance_row.total_amount = Decimal("15000.00")
            balance_row.real_amount = Decimal("12000.00")
            balance_row.bonus_amount = Decimal("3000.00")

            avg_consumption_row = MagicMock()
            avg_consumption_row.avg_amount = Decimal("5000.00")

            # get_customer_health_score 首个 execute 是 customer_stmt（存在性+资格校验）
            customer_row = MagicMock()
            customer_row.is_settlement_enabled = True
            customer_row.account_type = "正式客户"

            mock_db.execute.side_effect = [
                make_mock_execute_result([customer_row]),
                make_mock_execute_result([usage_row]),
                make_mock_execute_result([pricing_row]),
                make_mock_execute_result([baseline_row]),
                make_mock_execute_result([balance_row]),
                make_mock_execute_result([avg_consumption_row]),
                make_mock_execute_result([], scalar_value=10),
                make_mock_execute_result([], scalar_value=8),
            ]

            result = await service.get_customer_health_score(customer_id=1)

            # 覆盖 31 天（60-30+1）→ 日均 900/31 ≈ 29.03 → 预期 ≈ 870.97 → 450/870.97 ≈ 51.7%
            # 若未按覆盖天数折算（900/90*30 = 300）则会是 100% 封顶，掩盖用量不足
            assert result["usage_rate"] == 51.67
            assert result["health_level"] == "normal"

    async def test_get_health_score_no_data(self, analytics_service):
        """测试无数据时返回默认值"""
        service, mock_db = analytics_service

        with patch("app.services.analytics.datetime") as mock_datetime:
            mock_datetime.utcnow.return_value = datetime(2026, 4, 15, 12, 0, 0)
            mock_datetime.side_effect = lambda *args, **kw: datetime(*args, **kw)

            # 所有查询返回 None/0
            # get_customer_health_score 首个 execute 是 customer_stmt（存在性+资格校验）
            customer_row = MagicMock()
            customer_row.is_settlement_enabled = True
            customer_row.account_type = "正式客户"

            mock_db.execute.side_effect = [
                make_mock_execute_result([customer_row]),
                make_mock_execute_result([MagicMock(total_quantity=None)]),
                make_mock_execute_result([MagicMock(expected_quantity=None)]),
                # 无有效阈值参照时新增的历史基线查询（无历史数据 → 预期用量仍为 0）
                make_mock_execute_result([MagicMock(total_quantity=None, earliest=None)]),
                make_mock_execute_result([MagicMock(total_amount=None)]),
                make_mock_execute_result([MagicMock(avg_amount=None)]),
                make_mock_execute_result([MagicMock(total_count=0)]),
                make_mock_execute_result([MagicMock(paid_count=0)]),
            ]

            result = await service.get_customer_health_score(customer_id=1)

            assert result["score"] == 0.0
            assert result["usage_rate"] == 0.0
            assert result["balance_rate"] == 0.0
            assert result["payment_rate"] == 0.0
            assert result["health_level"] == "unhealthy"


# ==================== 预测消费测试 ====================


class TestForecastConsumption:
    """forecast_consumption 预测消费引擎测试（金额优先 + 同比 + 结算兜底）"""

    @staticmethod
    def _usage_row(cid: int, dev: str, month: str, orders: int, cost: float = 0.0) -> MagicMock:
        row = MagicMock()
        row.customer_id = cid
        row.device_type = dev
        row.month_start = datetime.strptime(month, "%Y-%m").date()
        row.orders = orders
        row.cost = cost
        return row

    @staticmethod
    def _settlement_row(
        cid: int, start: datetime, end: datetime, net: float, name: str | None = None
    ) -> MagicMock:
        row = MagicMock()
        row.customer_id = cid
        row.customer_name = name or f"客户 {cid}"
        row.company_id = f"C{cid:03d}"
        row.period_start = start
        row.period_end = end
        row.net = net
        return row

    @staticmethod
    def _customer_row(
        cid: int, dev: str, level: str | None, active: bool, name: str | None = None
    ) -> MagicMock:
        row = MagicMock()
        row.customer_id = cid
        row.customer_name = name or f"客户 {cid}"
        row.company_id = f"C{cid:03d}"
        row.device_type = dev
        row.consume_level = level
        row.is_active = active
        return row

    @staticmethod
    def _mocks(usage_rows=None, ly_rows=None, invoice_rows=None, vr_rows=None, customer_rows=None):
        """固定 SQL 顺序：单价 / 查询 A / 查询 C / D-Invoice / D-Vr / 查询 B"""
        return [
            make_mock_execute_result([]),  # get_unit_prices：空表 → 默认单价
            make_mock_execute_result(usage_rows or []),
            make_mock_execute_result(ly_rows or []),
            make_mock_execute_result(invoice_rows or []),
            make_mock_execute_result(vr_rows or []),
            make_mock_execute_result(customer_rows or []),
        ]

    async def test_forecast_amount_weighted_average(self, analytics_service):
        """3 个月真实金额按 3:2:1 加权：1000/2000/3000 → 2333.33"""
        service, mock_db = analytics_service

        with patch.object(
            service, "_get_latest_usage_month", new=AsyncMock(return_value=date(2026, 7, 1))
        ):
            mock_db.execute.side_effect = self._mocks(
                usage_rows=[
                    self._usage_row(1, "L", "2026-05", 100, cost=1000),
                    self._usage_row(1, "L", "2026-06", 200, cost=2000),
                    self._usage_row(1, "L", "2026-07", 300, cost=3000),
                ],
                customer_rows=[self._customer_row(1, "L", "C1", True)],
            )
            result = await service.forecast_consumption(year=2026)

        assert len(result) == 1
        row = result[0]
        assert row["forecast_amount"] == 2333.33  # (3000*3 + 2000*2 + 1000) / 6
        assert row["forecast_method"] == "amount_average"
        assert row["estimated_usage"] == round(2333.33 / 14.5)  # 161
        assert row["seasonal_factor"] == 1.0
        assert row["is_active"] is True

    async def test_forecast_missing_cost_falls_back_to_unit_price(self, analytics_service):
        """缺金额月用 order_count×单价补：100/200/300 套 → 3383.33"""
        service, mock_db = analytics_service

        with patch.object(
            service, "_get_latest_usage_month", new=AsyncMock(return_value=date(2026, 7, 1))
        ):
            mock_db.execute.side_effect = self._mocks(
                usage_rows=[
                    self._usage_row(1, "L", "2026-05", 100),
                    self._usage_row(1, "L", "2026-06", 200),
                    self._usage_row(1, "L", "2026-07", 300),
                ],
                customer_rows=[self._customer_row(1, "L", "C1", True)],
            )
            result = await service.forecast_consumption(year=2026)

        assert result[0]["forecast_amount"] == 3383.33
        assert result[0]["forecast_method"] == "moving_average"
        assert result[0]["estimated_usage"] == 233

    async def test_forecast_single_month_amount_hold(self, analytics_service):
        """只有 1 个月金额 → 保持该月金额"""
        service, mock_db = analytics_service

        with patch.object(
            service, "_get_latest_usage_month", new=AsyncMock(return_value=date(2026, 7, 1))
        ):
            mock_db.execute.side_effect = self._mocks(
                usage_rows=[self._usage_row(1, "L", "2026-07", 100, cost=1000)],
                customer_rows=[self._customer_row(1, "L", "C1", True)],
            )
            result = await service.forecast_consumption(year=2026)

        assert result[0]["forecast_amount"] == 1000.0
        assert result[0]["forecast_method"] == "amount_hold"

    async def test_forecast_dormant_customer_kept_with_zero(self, analytics_service):
        """休眠客户保留明细行，预测金额 0"""
        service, mock_db = analytics_service

        with patch.object(
            service, "_get_latest_usage_month", new=AsyncMock(return_value=date(2026, 7, 1))
        ):
            mock_db.execute.side_effect = self._mocks(
                customer_rows=[self._customer_row(2, "L", "C2", False)],
            )
            result = await service.forecast_consumption(year=2026)

        assert len(result) == 1
        assert result[0]["is_active"] is False
        assert result[0]["estimated_usage"] == 0
        assert result[0]["forecast_amount"] == 0.0
        assert result[0]["forecast_method"] == "dormant"

    async def test_forecast_settlement_fallback(self, analytics_service):
        """无消费记录但有结算单 → 结算净额兜底（device_type=结算）"""
        service, mock_db = analytics_service

        with patch.object(
            service, "_get_latest_usage_month", new=AsyncMock(return_value=date(2026, 7, 1))
        ):
            mock_db.execute.side_effect = self._mocks(
                invoice_rows=[
                    self._settlement_row(9, datetime(2026, 7, 1), datetime(2026, 7, 31), net=900.0)
                ],
            )
            result = await service.forecast_consumption(year=2026)

        assert len(result) == 1
        row = result[0]
        assert row["customer_id"] == 9
        assert row["device_type"] == "结算"
        assert row["forecast_amount"] == 900.0
        assert row["forecast_method"] == "settlement_average"
        assert row["estimated_usage"] == 0
        assert row["is_active"] is True

    async def test_forecast_seasonal_factor_yoy(self, analytics_service):
        """12 个月用量 → 日历月因子（统一补齐口径）：1500/1041.67 → 1.44"""
        service, mock_db = analytics_service

        # 构造 2025-08 .. 2026-07 共 12 个月（查询 C 按客户×设备×月聚合用量）
        ly_rows = [
            self._usage_row(1, "L", f"{y}-{m:02d}", 1500 if (y, m) == (2025, 8) else 1000)
            for y, m in [(2025, m) for m in range(8, 13)] + [(2026, m) for m in range(1, 8)]
        ]

        with (
            freeze_time("2026-08-15 04:00:00"),
            patch.object(
                service, "_get_latest_usage_month", new=AsyncMock(return_value=date(2026, 7, 1))
            ),
        ):
            mock_db.execute.side_effect = self._mocks(
                usage_rows=[
                    self._usage_row(1, "L", "2026-05", 100, cost=1000),
                    self._usage_row(1, "L", "2026-06", 100, cost=1000),
                    self._usage_row(1, "L", "2026-07", 100, cost=1000),
                ],
                ly_rows=ly_rows,
                customer_rows=[self._customer_row(1, "L", "C1", True)],
            )
            result = await service.forecast_consumption(year=2026)

        assert result[0]["forecast_amount"] == 1440.0
        assert result[0]["seasonal_factor"] == 1.44
        assert result[0]["forecast_method"] == "amount_average"

    async def test_forecast_seasonal_gate_and_month_selection(self, analytics_service):
        """7 个纯用量月过门槛；明细随所选月取日历因子，缺数据月=1.0"""
        service, mock_db = analytics_service

        ly_rows = [
            self._usage_row(1, "L", f"{y}-{m:02d}", 2000 if (y, m) == (2025, 8) else 1000)
            for y, m in [(2025, m) for m in range(8, 13)] + [(2026, 1), (2026, 2)]
        ]
        usage = [
            self._usage_row(1, "L", "2026-05", 100, cost=1000),
            self._usage_row(1, "L", "2026-06", 100, cost=1000),
            self._usage_row(1, "L", "2026-07", 100, cost=1000),
        ]
        customers = [self._customer_row(1, "L", "C1", True)]

        with (
            freeze_time("2026-08-15 04:00:00"),
            patch.object(
                service, "_get_latest_usage_month", new=AsyncMock(return_value=date(2026, 7, 1))
            ),
        ):
            mock_db.execute.side_effect = self._mocks(usage, ly_rows, customer_rows=customers)
            current = await service.forecast_consumption(year=2026)
            mock_db.execute.side_effect = self._mocks(usage, ly_rows, customer_rows=customers)
            march = await service.forecast_consumption(year=2027, month=3)
            mock_db.execute.side_effect = self._mocks(usage, ly_rows, customer_rows=customers)
            sept = await service.forecast_consumption(year=2026, month=9)

        # 8 月因子 = 2000 / ((2000+6*1000)/7) = 1.75
        assert current[0]["forecast_amount"] == 1750.0
        assert current[0]["seasonal_factor"] == 1.75
        # 3 月无历史 → 因子 1.0；9 月因子 = 1000/1142.86 = 0.875
        assert march[0]["forecast_amount"] == 1000.0
        assert march[0]["seasonal_factor"] == 1.0
        assert sept[0]["forecast_amount"] == 875.0

    async def test_forecast_seasonal_below_gate_no_profile(self, analytics_service):
        """5 个有用量月 < 门槛 6 → 不生成季节因子"""
        service, mock_db = analytics_service

        ly_rows = [self._usage_row(1, "L", f"2025-{m:02d}", 1000) for m in range(8, 13)]
        with (
            freeze_time("2026-08-15 04:00:00"),
            patch.object(
                service, "_get_latest_usage_month", new=AsyncMock(return_value=date(2026, 7, 1))
            ),
        ):
            mock_db.execute.side_effect = self._mocks(
                usage_rows=[self._usage_row(1, "L", "2026-07", 100, cost=1000)],
                ly_rows=ly_rows,
                customer_rows=[self._customer_row(1, "L", "C1", True)],
            )
            result = await service.forecast_consumption(year=2026)

        assert result[0]["seasonal_factor"] == 1.0
        assert result[0]["forecast_amount"] == 1000.0

    async def test_forecast_seasonal_price_invariance(self, analytics_service):
        """真实账单金额整体乘 k 不改变季节因子（统一补齐口径的核心性质）"""
        service, mock_db = analytics_service

        ly_rows = [
            self._usage_row(1, "L", f"{y}-{m:02d}", 1500 if (y, m) == (2025, 8) else 1000)
            for y, m in [(2025, m) for m in range(8, 13)] + [(2026, m) for m in range(1, 8)]
        ]
        customers = [self._customer_row(1, "L", "C1", True)]
        factors = []
        with (
            freeze_time("2026-08-15 04:00:00"),
            patch.object(
                service, "_get_latest_usage_month", new=AsyncMock(return_value=date(2026, 7, 1))
            ),
        ):
            for cost in (1000, 5000):
                mock_db.execute.side_effect = self._mocks(
                    usage_rows=[self._usage_row(1, "L", "2026-07", 100, cost=cost)],
                    ly_rows=ly_rows,
                    customer_rows=customers,
                )
                result = await service.forecast_consumption(year=2026)
                factors.append(result[0]["seasonal_factor"])

        assert factors == [1.44, 1.44]

    async def test_forecast_fallback_own_history_before_cold_start(self, analytics_service):
        """窗口无该设备 → 回退自身近 12 月（180 元），而非 peers 均值；无历史才冷启动"""
        service, mock_db = analytics_service

        with patch.object(
            service, "_get_latest_usage_month", new=AsyncMock(return_value=date(2026, 7, 1))
        ):
            mock_db.execute.side_effect = self._mocks(
                usage_rows=[
                    self._usage_row(1, "L", "2026-05", 100, cost=1000),
                    self._usage_row(1, "L", "2026-06", 100, cost=1000),
                    self._usage_row(1, "L", "2026-07", 100, cost=1000),
                    self._usage_row(3, "X", "2026-07", 10, cost=300),
                ],
                ly_rows=[self._usage_row(1, "N", "2025-12", 6)],
                customer_rows=[
                    self._customer_row(1, "L", "C1", True),
                    self._customer_row(1, "N", "C1", True),
                    self._customer_row(2, "X", "C2", True),
                    self._customer_row(3, "X", "C2", True),
                ],
            )
            result = await service.forecast_consumption(year=2026)

        own = next(r for r in result if (r["customer_id"], r["device_type"]) == (1, "N"))
        assert own["forecast_amount"] == 180.0  # 6 单 × 30，不是 peers 月均
        assert own["forecast_method"] == "historical_hold"
        cold = next(r for r in result if (r["customer_id"], r["device_type"]) == (2, "X"))
        assert cold["forecast_amount"] == 300.0
        assert cold["forecast_method"] == "cold_start"

    async def test_forecast_cold_start_uses_monthly_average(self, analytics_service):
        """活跃客户该设备零用量 → 同类型+等级月均金额冷启动"""
        service, mock_db = analytics_service

        with patch.object(
            service, "_get_latest_usage_month", new=AsyncMock(return_value=date(2026, 7, 1))
        ):
            mock_db.execute.side_effect = self._mocks(
                usage_rows=[
                    self._usage_row(9, "L", "2026-05", 0, cost=100),
                    self._usage_row(9, "L", "2026-06", 0, cost=200),
                    self._usage_row(3, "N", "2026-07", 50),
                ],
                customer_rows=[
                    self._customer_row(9, "L", "C1", True),
                    self._customer_row(3, "L", "C1", True),
                    self._customer_row(3, "N", "C1", True),
                ],
            )
            result = await service.forecast_consumption(year=2026)

        cold = next(r for r in result if r["customer_id"] == 3 and r["device_type"] == "L")
        assert cold["forecast_amount"] == 150.0  # (100 + 200) / 2 月均
        assert cold["forecast_method"] == "cold_start"

    async def test_forecast_estimated_rows_capped_by_real_p95(self, analytics_service):
        """纯估算行按 3×P95（同设备真实月金额）截断：10000 → 870"""
        service, mock_db = analytics_service

        with patch.object(
            service, "_get_latest_usage_month", new=AsyncMock(return_value=date(2026, 7, 1))
        ):
            mock_db.execute.side_effect = self._mocks(
                usage_rows=[
                    self._usage_row(2, "L", "2026-07", 0, cost=100),
                    self._usage_row(3, "L", "2026-07", 0, cost=200),
                    self._usage_row(4, "L", "2026-07", 0, cost=300),
                    # 客户 1 无真实金额，订单量异常 → 单价补齐后应被截断
                    self._usage_row(1, "L", "2026-07", 10000),
                ],
                customer_rows=[
                    self._customer_row(1, "L", "C1", True),
                    self._customer_row(2, "L", "C1", True),
                    self._customer_row(3, "L", "C1", True),
                    self._customer_row(4, "L", "C1", True),
                ],
            )
            result = await service.forecast_consumption(year=2026)

        est = next(r for r in result if r["customer_id"] == 1)
        assert est["forecast_amount"] == 870.0  # P95(100,200,300)=290 → cap 870
        assert est["forecast_method"] == "trimmed"

    async def test_forecast_real_customer_not_trimmed(self, analytics_service):
        """真实锚定的大客户不截断：3×P95 只约束估算行"""
        service, mock_db = analytics_service

        with patch.object(
            service, "_get_latest_usage_month", new=AsyncMock(return_value=date(2026, 7, 1))
        ):
            mock_db.execute.side_effect = self._mocks(
                usage_rows=[
                    self._usage_row(1, "L", "2026-07", 0, cost=10000),
                    self._usage_row(2, "L", "2026-07", 0, cost=100),
                    self._usage_row(3, "L", "2026-07", 0, cost=200),
                    self._usage_row(4, "L", "2026-07", 0, cost=300),
                ],
                customer_rows=[
                    self._customer_row(1, "L", "C1", True),
                    self._customer_row(2, "L", "C1", True),
                    self._customer_row(3, "L", "C1", True),
                    self._customer_row(4, "L", "C1", True),
                ],
            )
            result = await service.forecast_consumption(year=2026)

        real = next(r for r in result if r["customer_id"] == 1)
        assert real["forecast_amount"] == 10000.0
        assert real["forecast_method"] == "amount_hold"

    async def test_forecast_months_does_not_truncate_rows(self, analytics_service):
        """forecast_months 不再截断明细行数"""
        service, mock_db = analytics_service

        usage_rows = [self._usage_row(cid, "L", "2026-07", 10, cost=100) for cid in range(1, 16)]
        customer_rows = [self._customer_row(cid, "L", "C1", True) for cid in range(1, 16)]

        with patch.object(
            service, "_get_latest_usage_month", new=AsyncMock(return_value=date(2026, 7, 1))
        ):
            mock_db.execute.side_effect = self._mocks(
                usage_rows=usage_rows, customer_rows=customer_rows
            )
            result = await service.forecast_consumption(year=2026, forecast_months=3)

        assert len(result) == 15

    async def test_forecast_consumption_no_data(self, analytics_service):
        """测试无数据时返回空"""
        service, mock_db = analytics_service

        mock_db.execute.side_effect = self._mocks()
        with patch.object(service, "_get_latest_usage_month", new=AsyncMock(return_value=None)):
            result = await service.forecast_consumption(year=2026)

        assert result == []


class TestGetDataReadiness:
    """get_data_readiness 数据就绪度测试"""

    async def test_get_data_readiness_no_data(self, analytics_service):
        """测试无数据"""
        service, mock_db = analytics_service

        # min/max 查询返回 (None, None)
        row = MagicMock()
        row.__getitem__ = MagicMock(side_effect=lambda i: None)
        result = MagicMock()
        result.one = MagicMock(return_value=row)

        mock_db.execute.return_value = result

        result_val = await service.get_data_readiness()

        assert result_val["months_with_data"] == 0
        assert result_val["confidence"] == "low"
        assert result_val["earliest_data_month"] is None

    async def test_get_data_readiness_one_month(self, analytics_service):
        """测试 1 个月数据：置信度 low"""
        service, mock_db = analytics_service

        row = MagicMock()
        row.__getitem__ = MagicMock(
            side_effect=lambda i: date(2026, 7, 1) if i == 0 else date(2026, 7, 31)
        )
        minmax_result = MagicMock()
        minmax_result.one = MagicMock(return_value=row)

        mock_db.execute.side_effect = [
            minmax_result,  # min/max (.one)
            make_mock_execute_result([], scalar_value=2705),  # 客户总数
            make_mock_execute_result([], scalar_value=97),  # 有数据客户数
            make_mock_execute_result([], scalar_value=1),  # 月份数
        ]

        result_val = await service.get_data_readiness()

        assert result_val["months_with_data"] == 1
        assert result_val["customer_coverage_pct"] == 3.6
        assert result_val["confidence"] == "low"


class TestGetForecastSummary:
    """get_forecast_summary 汇总口径测试"""

    async def test_summary_counts_and_mom(self, analytics_service):
        """active/total 分离；本月整月预测不低于已发生额"""
        service, mock_db = analytics_service

        forecasts = [
            {"customer_id": 1, "is_active": True, "forecast_amount": 100.0},
            {"customer_id": 2, "is_active": True, "forecast_amount": 50.0},
            {"customer_id": 3, "is_active": False, "forecast_amount": 0.0},
        ]
        with patch.object(service, "forecast_consumption", new=AsyncMock(return_value=forecasts)):
            mock_db.execute.side_effect = [
                make_mock_execute_result([], scalar_value=200.0),  # 本月实盘
                make_mock_execute_result([], scalar_value=100.0),  # 上月实盘
                make_mock_execute_result([], scalar_value=3),  # 置信度月份数
            ]
            result = await service.get_forecast_summary(year=2026)

        assert result["active_customer_count"] == 2
        assert result["total_customer_count"] == 3
        # 目标月 = 当前 CST 月，模型合计 150 < 实盘 200 → 地板取 200
        assert result["total_forecast"] == 200.0
        assert result["actual_this_month"] == 200.0
        assert result["month_over_month_change"] == 100.0
        assert result["confidence"] == "medium"

    async def test_summary_selected_history_month_not_floored(self, analytics_service):
        """选中历史月不做本月地板"""
        service, mock_db = analytics_service

        forecasts = [{"customer_id": 1, "is_active": True, "forecast_amount": 150.0}]
        with patch.object(service, "forecast_consumption", new=AsyncMock(return_value=forecasts)):
            mock_db.execute.side_effect = [
                make_mock_execute_result([], scalar_value=999.0),  # 选中月实盘
                make_mock_execute_result([], scalar_value=100.0),  # 上月实盘
                make_mock_execute_result([], scalar_value=3),  # 置信度月份数
            ]
            result = await service.get_forecast_summary(year=2026, month=6)

        assert result["total_forecast"] == 150.0
        assert result["actual_this_month"] == 999.0


class TestGetForecastTrend:
    """get_forecast_trend 预测趋势测试"""

    @staticmethod
    def _details(value: float, base_total: float = 1000.0, active_customers: int = 3):
        async def _side(months, mine_user_id=None):
            return {
                (y, m): {
                    "forecast": value,
                    "base_total": base_total,
                    "season_factor": round(value / base_total, 2) if base_total else None,
                    "active_customers": active_customers,
                }
                for (y, m) in months
            }

        return _side

    async def test_get_forecast_trend_mixed(self, analytics_service):
        """过去月一律实盘（无数据为 0），当月部分实盘，未来月逐月预测"""
        service, mock_db = analytics_service

        def _detail(value: float) -> dict:
            return {
                "forecast": value,
                "base_total": 1000.0,
                "season_factor": round(value / 1000.0, 2),
                "active_customers": 3,
            }

        async def _side(months, mine_user_id=None):
            return {
                (y, m): _detail(85874.0 if (y, m) == (2026, 8) else 90000.0) for (y, m) in months
            }

        with (
            freeze_time("2026-08-15 04:00:00"),
            patch.object(service, "_forecast_month_details", new=AsyncMock(side_effect=_side)),
        ):
            side_effects = []
            for m in range(1, 13):
                val = 80042.5 if m == 7 else 0
                side_effects.append(make_mock_execute_result([], scalar_value=val))
            mock_db.execute.side_effect = side_effects

            result = await service.get_forecast_trend(year=2026)

        assert len(result) == 12
        july = next(x for x in result if x["month"] == "2026-07")
        assert july["actual"] == 80042.5
        assert july["is_actual"] is True
        assert july["forecast"] == 80042.5

        # 过去月无数据 → 实盘 0，不画未来预测值
        jan = next(x for x in result if x["month"] == "2026-01")
        assert jan["is_actual"] is True
        assert jan["forecast"] == 0.0
        assert jan["actual"] is None

        # 当月（8 月）为预测柱
        aug = next(x for x in result if x["month"] == "2026-08")
        assert aug["is_actual"] is False
        assert aug["forecast"] == 85874.0

        # 未来月逐月取值（同比季节因子生效时相邻月不同），不再是扁平值
        sep = next(x for x in result if x["month"] == "2026-09")
        assert sep["is_actual"] is False
        assert sep["forecast"] == 90000.0

        # 月份状态与展示参数：已结束月不展示预测参数
        assert july["month_status"] == "past"
        assert july["base_total"] is None
        assert july["season_factor"] is None
        assert july["active_customer_count"] is None
        assert aug["month_status"] == "current"
        assert aug["base_total"] == 1000.0
        assert aug["season_factor"] == 85.87
        assert aug["active_customer_count"] == 3
        assert sep["month_status"] == "future"
        assert sep["season_factor"] == 90.0

    async def test_get_forecast_trend_cross_year_24_months(self, analytics_service):
        """24 个预测月从当前月起算，序列可跨年"""
        service, mock_db = analytics_service

        with (
            freeze_time("2026-08-15 04:00:00"),
            patch.object(
                service, "_forecast_month_details", new=AsyncMock(side_effect=self._details(1.0))
            ),
        ):
            mock_db.execute.side_effect = [
                make_mock_execute_result([], scalar_value=0) for _ in range(31)
            ]
            result = await service.get_forecast_trend(year=2026, forecast_months=24)

        assert len(result) == 31  # 2026-01 .. 2028-07
        assert result[0]["month"] == "2026-01"
        assert result[-1]["month"] == "2028-07"

    async def test_get_forecast_trend_until_cross_year(self, analytics_service):
        """forecast_until 可跨年指定终点"""
        service, mock_db = analytics_service

        with (
            freeze_time("2026-08-15 04:00:00"),
            patch.object(
                service, "_forecast_month_details", new=AsyncMock(side_effect=self._details(1.0))
            ),
        ):
            mock_db.execute.side_effect = [
                make_mock_execute_result([], scalar_value=0) for _ in range(15)
            ]
            result = await service.get_forecast_trend(year=2026, forecast_until="2027-03")

        assert len(result) == 15  # 2026-01 .. 2027-03
        assert result[-1]["month"] == "2027-03"

    async def test_get_forecast_trend_future_only(self, analytics_service):
        """future_only 从当前 CST 月起"""
        service, mock_db = analytics_service

        with (
            freeze_time("2026-08-15 04:00:00"),
            patch.object(
                service, "_forecast_month_details", new=AsyncMock(side_effect=self._details(1.0))
            ),
        ):
            mock_db.execute.side_effect = [
                make_mock_execute_result([], scalar_value=0) for _ in range(5)
            ]
            result = await service.get_forecast_trend(year=2026, apply_to="future_only")

        assert len(result) == 5
        assert result[0]["month"] == "2026-08"

    async def test_get_forecast_trend_current_month_floor(self, analytics_service):
        """当月模型预测低于已发生额时取已发生额（与 summary 同规则）"""
        service, mock_db = analytics_service

        with (
            freeze_time("2026-08-15 04:00:00"),
            patch.object(
                service,
                "_forecast_month_details",
                new=AsyncMock(side_effect=self._details(100.0)),
            ),
        ):
            side_effects = []
            for m in range(1, 13):
                side_effects.append(
                    make_mock_execute_result([], scalar_value=500.0 if m == 8 else 0.0)
                )
            mock_db.execute.side_effect = side_effects

            result = await service.get_forecast_trend(year=2026)

        aug = next(x for x in result if x["month"] == "2026-08")
        assert aug["forecast"] == 500.0
        sep = next(x for x in result if x["month"] == "2026-09")
        assert sep["forecast"] == 100.0

    async def test_get_forecast_trend_calendar_key(self, analytics_service):
        """日历月键：2027-12 复用 12 月因子（绝对索引映射会漏掉第 13 个月）"""
        service, mock_db = analytics_service

        models = [
            {"customer_id": 1, "base_amount": 100.0, "is_active": True, "seasonal": {12: 1.5}}
        ]
        with (
            freeze_time("2027-01-15 04:00:00"),
            patch.object(service, "_build_forecast_models", new=AsyncMock(return_value=models)),
        ):
            mock_db.execute.side_effect = [
                make_mock_execute_result([], scalar_value=0.0) for _ in range(12)
            ]
            result = await service.get_forecast_trend(year=2027, forecast_months=12)

        dec = next(x for x in result if x["month"] == "2027-12")
        assert dec["forecast"] == 150.0
        jan = next(x for x in result if x["month"] == "2027-01")
        assert jan["forecast"] == 100.0

    async def test_get_forecast_trend_no_data(self, analytics_service):
        """无数据：过去月实盘 0，未来月预测 0"""
        service, mock_db = analytics_service

        with (
            freeze_time("2026-08-15 04:00:00"),
            patch.object(
                service, "_forecast_month_details", new=AsyncMock(side_effect=self._details(0.0))
            ),
        ):
            side_effects = [make_mock_execute_result([], scalar_value=0) for _ in range(12)]
            mock_db.execute.side_effect = side_effects

            result = await service.get_forecast_trend(year=2026)

        assert len(result) == 12
        assert all(x["forecast"] == 0.0 for x in result)
        past = [x for x in result if x["month"] < "2026-08"]
        assert all(x["is_actual"] is True for x in past)
