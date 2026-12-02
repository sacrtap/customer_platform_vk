"""
Customers API 集成测试

测试覆盖：
1. GET /api/v1/customers - 客户列表（带筛选）
2. GET /api/v1/customers/:id - 客户详情
3. POST /api/v1/customers - 创建客户
4. PUT /api/v1/customers/:id - 更新客户
5. DELETE /api/v1/customers/:id - 删除客户
6. POST /api/v1/customers/import - Excel 导入
7. GET /api/v1/customers/export - Excel 导出
8. GET /api/v1/customers/:id/profile - 获取客户画像
9. PUT /api/v1/customers/:id/profile - 更新客户画像
10. GET /api/v1/customers/import-template - 下载导入模板
"""

import io
from unittest.mock import AsyncMock, patch

import bcrypt
import pytest
from sqlalchemy import text

from app.cache.base import cache_service


@pytest.fixture
async def auth_headers(auth_token):
    """获取认证请求头"""
    return {"Authorization": f"Bearer {auth_token}"}


@pytest.fixture
def customer_data(db_session):
    """创建测试客户数据"""
    db_session.execute(text("TRUNCATE customers CASCADE"))
    db_session.commit()

    # 创建行业类型记录（用于测试 industry 字段）
    db_session.execute(text("TRUNCATE industry_types CASCADE"))
    db_session.execute(
        text("""
        INSERT INTO industry_types (name, sort_order, created_at)
        VALUES (:name, :sort_order, NOW())
        """),
        {"name": "互联网", "sort_order": 1},
    )
    db_session.commit()

    customers = [
        {
            "company_id": 1001,
            "name": "测试公司 1",
            "account_type": "正式账号",
            "settlement_type": "prepaid",
            "is_key_customer": True,
            "email": "test1@example.com",
        },
        {
            "company_id": 1002,
            "name": "测试公司 2",
            "account_type": "试用账号",
            "settlement_type": "postpaid",
            "is_key_customer": False,
            "email": "test2@example.com",
        },
        {
            "company_id": 1003,
            "name": "测试公司 3",
            "account_type": "正式账号",
            "settlement_type": "prepaid",
            "is_key_customer": True,
            "email": "test3@example.com",
        },
    ]

    for cust in customers:
        db_session.execute(
            text("""
            INSERT INTO customers (company_id, name, account_type,
                settlement_type, is_key_customer, email, created_at)
            VALUES (:company_id, :name, :account_type,
                :settlement_type, :is_key_customer, :email, NOW())
            """),
            cust,
        )

    db_session.commit()

    result = db_session.execute(text("SELECT id FROM customers WHERE company_id = 1001"))
    customer_id = result.scalar_one()

    yield {"customers": customers, "customer_id": customer_id}

    # 清理：使用 TRUNCATE 替代 LIKE 查询（company_id 是整数类型）
    db_session.execute(text("TRUNCATE customers CASCADE"))
    db_session.commit()


@pytest.mark.asyncio
async def test_list_customers_success(test_client, auth_headers, customer_data):
    """测试获取客户列表 - 成功场景"""
    request, response = await test_client.get(
        "/api/v1/customers",
        headers=auth_headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert data["message"] == "success"
    assert "list" in data["data"]
    assert "total" in data["data"]
    assert len(data["data"]["list"]) > 0


@pytest.mark.asyncio
async def test_list_customers_usage_30d_cache_hit(test_client, auth_headers, customer_data):
    """测试获取客户列表 - usage30d 缓存命中时直接复用缓存，不执行查询

    回归测试：commit 2ecdf08f 将 usage_stmt 移入 else 分支但未同步缩进
    execute/写缓存三行，缓存命中时触发 NameError（usage_stmt 未定义）→ 500。
    修复前该测试失败（500），修复后通过（200 且直接复用缓存值）。
    """
    from unittest.mock import patch

    customer_id = customer_data["customer_id"]

    async def fake_get(namespace, key):
        if namespace == "customer_list":
            return None
        if namespace == "customer_usage_30d":
            # 模拟真实 Redis：CacheService.set 走 json.dumps、get 走 json.loads，
            # int 顶层 key 会被序列化为 str。直接复刻该序列化路径。
            import json

            return json.loads(json.dumps({customer_id: {"order_count": 7, "total_cost": 88.5}}))
        return None

    # 直接替换路由模块绑定的 cache_service，绕过 conftest 的 mock 注入时机问题
    with patch("app.routes.customers.cache_service") as mock_cache:
        mock_cache.get = AsyncMock(side_effect=fake_get)
        mock_cache.set = AsyncMock(return_value=True)

        request, response = await test_client.get(
            "/api/v1/customers",
            headers=auth_headers,
        )

        # 命中 usage 缓存：应查询 usage 缓存，且不再写 usage 缓存（未走数据库查询分支）
        usage_get_calls = [
            c for c in mock_cache.get.await_args_list if c.args[0] == "customer_usage_30d"
        ]
        assert len(usage_get_calls) == 1
        usage_set_calls = [
            c for c in mock_cache.set.await_args_list if c.args[0] == "customer_usage_30d"
        ]
        assert len(usage_set_calls) == 0

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    item = next(c for c in data["data"]["list"] if c["id"] == customer_id)
    assert item["usage_30d"] == 7
    assert item["usage_30d_amount"] == 88.5


@pytest.mark.asyncio
async def test_list_customers_with_filters(test_client, auth_headers, customer_data):
    """测试获取客户列表 - 带筛选条件"""
    request, response = await test_client.get(
        "/api/v1/customers?is_key_customer=true",
        headers=auth_headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert len(data["data"]["list"]) >= 2

    for item in data["data"]["list"]:
        assert item["is_key_customer"] is True


@pytest.mark.asyncio
async def test_list_customers_pagination(test_client, auth_headers, customer_data):
    """测试获取客户列表 - 分页"""
    request, response = await test_client.get(
        "/api/v1/customers?page=1&page_size=2",
        headers=auth_headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert data["data"]["page"] == 1
    assert data["data"]["page_size"] == 2
    assert len(data["data"]["list"]) <= 2


@pytest.mark.asyncio
async def test_get_customer_success(test_client, auth_headers, customer_data):
    """测试获取客户详情 - 成功场景"""
    customer_id = customer_data["customer_id"]

    request, response = await test_client.get(
        f"/api/v1/customers/{customer_id}",
        headers=auth_headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert data["data"]["company_id"] == 1001
    assert data["data"]["name"] == "测试公司 1"


@pytest.mark.asyncio
async def test_get_customer_not_found(test_client, auth_headers):
    """测试获取客户详情 - 客户不存在"""
    request, response = await test_client.get(
        "/api/v1/customers/999999",
        headers=auth_headers,
    )

    assert response.status == 404
    data = response.json
    assert data["code"] == 40401
    assert data["message"] == "客户不存在"


@pytest.mark.asyncio
async def test_create_customer_success(test_client, auth_headers, db_session):
    """测试创建客户 - 成功场景"""
    new_customer = {
        "company_id": 1000100,
        "name": "新创建测试公司",
        "account_type": "正式账号",
        "settlement_type": "prepaid",
        "is_key_customer": True,
        "email": "create_test@example.com",
    }

    request, response = await test_client.post(
        "/api/v1/customers",
        headers=auth_headers,
        json=new_customer,
    )

    assert response.status == 201
    data = response.json
    assert data["code"] == 0
    assert data["message"] == "创建成功"
    assert data["data"]["company_id"] == 1000100
    assert data["data"]["name"] == "新创建测试公司"

    db_session.execute(text("DELETE FROM customers WHERE company_id = 1000100"))
    db_session.commit()


@pytest.mark.asyncio
async def test_create_customer_missing_required_fields(test_client, auth_headers):
    """测试创建客户 - 缺少必填字段"""
    new_customer = {
        "name": "缺少公司 ID",
    }

    request, response = await test_client.post(
        "/api/v1/customers",
        headers=auth_headers,
        json=new_customer,
    )

    assert response.status == 400
    data = response.json
    assert data["code"] == 40001
    assert "公司 ID 和客户名称不能为空" in data["message"]


@pytest.mark.asyncio
async def test_create_customer_invalid_email(test_client, auth_headers):
    """测试创建客户 - 邮箱格式不正确"""
    new_customer = {
        "company_id": 999999,
        "name": "无效邮箱测试",
        "email": "invalid-email",
    }

    request, response = await test_client.post(
        "/api/v1/customers",
        headers=auth_headers,
        json=new_customer,
    )

    assert response.status == 400
    data = response.json
    assert data["code"] == 40002
    assert "邮箱格式不正确" in data["message"]


@pytest.mark.asyncio
async def test_update_customer_success(test_client, auth_headers, customer_data, db_session):
    """测试更新客户 - 成功场景"""
    customer_id = customer_data["customer_id"]

    update_data = {
        "name": "更新后的公司名称",
        "is_key_customer": False,
    }

    request, response = await test_client.put(
        f"/api/v1/customers/{customer_id}",
        headers=auth_headers,
        json=update_data,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert data["message"] == "更新成功"

    result = db_session.execute(
        text("SELECT name, is_key_customer FROM customers WHERE id = :id"),
        {"id": customer_id},
    )
    updated = result.fetchone()
    assert updated[0] == "更新后的公司名称"
    assert updated[1] is False


@pytest.mark.asyncio
async def test_create_customer_require_reconciliation_default(
    test_client, auth_headers, db_session
):
    """测试创建客户 - 是否对账默认「否」"""
    from sqlalchemy import text

    db_session.execute(text("TRUNCATE customers CASCADE"))
    db_session.commit()

    new_customer = {
        "company_id": 1000101,
        "name": "默认不对账公司",
        "account_type": "正式账号",
        "settlement_type": "prepaid",
    }

    request, response = await test_client.post(
        "/api/v1/customers",
        headers=auth_headers,
        json=new_customer,
    )

    assert response.status == 201
    assert response.json["code"] == 0

    result = db_session.execute(
        text("SELECT require_reconciliation FROM customers WHERE company_id = :company_id"),
        {"company_id": 1000101},
    )
    row = result.fetchone()
    assert row is not None
    assert row[0] is False, f"默认是否对账应为否，实际为 {row[0]}"

    db_session.execute(text("DELETE FROM customers WHERE company_id = 1000101"))
    db_session.commit()


@pytest.mark.asyncio
async def test_create_customer_require_reconciliation_explicit(
    test_client, auth_headers, db_session
):
    """测试创建客户 - 显式指定是否对账为是（需补齐经理）"""
    from sqlalchemy import text

    db_session.execute(text("TRUNCATE customers CASCADE"))
    db_session.commit()

    new_customer = {
        "company_id": 1000102,
        "name": "对账公司",
        "account_type": "正式账号",
        "settlement_type": "prepaid",
        "require_reconciliation": True,
    }

    request, response = await test_client.post(
        "/api/v1/customers",
        headers=auth_headers,
        json=new_customer,
    )

    # 开启对账但未指定运营/商务经理 → 400 业务错误
    assert response.status == 400
    assert response.json["code"] == 40003
    assert "运营经理" in response.json["message"]

    # 补齐经理后创建成功
    from sqlalchemy import text as _text  # noqa: F811

    managers = db_session.execute(
        _text("SELECT id FROM users LIMIT 2"),
    ).fetchall()
    if len(managers) >= 2:
        new_customer["manager_id"] = managers[0][0]
        new_customer["sales_manager_id"] = managers[1][0]
        request, response = await test_client.post(
            "/api/v1/customers",
            headers=auth_headers,
            json=new_customer,
        )
        assert response.status == 201
        assert response.json["code"] == 0

        result = db_session.execute(
            text("SELECT require_reconciliation FROM customers WHERE company_id = :company_id"),
            {"company_id": 1000102},
        )
        row = result.fetchone()
        assert row is not None
        assert row[0] is True

    db_session.execute(text("DELETE FROM customers WHERE company_id = 1000102"))
    db_session.commit()


@pytest.mark.asyncio
async def test_update_customer_require_reconciliation(
    test_client, auth_headers, customer_data, db_session
):
    """测试更新客户 - 修改是否对账字段"""
    from sqlalchemy import text

    customer_id = customer_data["customer_id"]

    update_data = {
        "require_reconciliation": False,
    }

    request, response = await test_client.put(
        f"/api/v1/customers/{customer_id}",
        headers=auth_headers,
        json=update_data,
    )

    assert response.status == 200
    assert response.json["code"] == 0

    result = db_session.execute(
        text("SELECT require_reconciliation FROM customers WHERE id = :id"),
        {"id": customer_id},
    )
    row = result.fetchone()
    assert row is not None
    assert row[0] is False

    # 详情接口应返回该字段
    request, response = await test_client.get(
        f"/api/v1/customers/{customer_id}",
        headers=auth_headers,
    )
    assert response.status == 200
    assert response.json["data"]["require_reconciliation"] is False


@pytest.mark.asyncio
async def test_update_customer_require_reconciliation_requires_managers(
    test_client, auth_headers, customer_data, db_session
):
    """测试更新客户 - 开启对账但清空运营经理 → 400"""

    customer_id = customer_data["customer_id"]

    # customer_data 默认无经理：直接开对账应被拦截
    request, response = await test_client.put(
        f"/api/v1/customers/{customer_id}",
        headers=auth_headers,
        json={"require_reconciliation": True},
    )
    assert response.status == 400
    assert "运营经理" in response.json["message"]


@pytest.mark.asyncio
async def test_update_customer_not_found(test_client, auth_headers):
    """测试更新客户 - 客户不存在"""
    update_data = {"name": "不存在的客户"}

    request, response = await test_client.put(
        "/api/v1/customers/999999",
        headers=auth_headers,
        json=update_data,
    )

    assert response.status == 404
    data = response.json
    assert data["code"] == 40401
    assert data["message"] == "客户不存在"


@pytest.mark.asyncio
async def test_delete_customer_success(test_client, auth_headers, customer_data, db_session):
    """测试删除客户 - 成功场景"""
    customer_id = customer_data["customer_id"]

    request, response = await test_client.delete(
        f"/api/v1/customers/{customer_id}",
        headers=auth_headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert data["message"] == "删除成功"

    result = db_session.execute(
        text("SELECT deleted_at FROM customers WHERE id = :id"),
        {"id": customer_id},
    )
    deleted_at = result.scalar_one()
    assert deleted_at is not None


@pytest.mark.asyncio
async def test_delete_customer_not_found(test_client, auth_headers):
    """测试删除客户 - 客户不存在"""
    request, response = await test_client.delete(
        "/api/v1/customers/999999",
        headers=auth_headers,
    )

    assert response.status == 404
    data = response.json
    assert data["code"] == 40401
    assert data["message"] == "客户不存在"


@pytest.mark.asyncio
async def test_delete_customer_cascades_related_data(
    test_client, auth_headers, customer_data, db_session
):
    """测试删除客户 - 级联软删除全部关联数据

    覆盖：余额 / 画像 / 结算单 / 日消耗 / 余额白名单 / 每日订单 / 客户标签 / 画像标签。
    标签定义本身（tags 表）不应被删除。
    """
    customer_id = customer_data["customer_id"]

    # 构造关联数据
    db_session.execute(
        text("""
            INSERT INTO customer_balances
                (customer_id, total_amount, real_amount, bonus_amount,
                 used_total, used_real, used_bonus, created_at, updated_at)
            VALUES (:cid, 1000, 1000, 0, 100, 100, 0, NOW(), NOW())
        """),
        {"cid": customer_id},
    )
    profile_id = db_session.execute(
        text("""
            INSERT INTO customer_profiles (customer_id, scale_level, consume_level, created_at)
            VALUES (:cid, 'A', 'C1', NOW())
            RETURNING id
        """),
        {"cid": customer_id},
    ).scalar()
    db_session.execute(
        text("""
            INSERT INTO invoices (invoice_no, customer_id, period_start, period_end,
                total_amount, detail_file_status, created_at, updated_at)
            VALUES ('INV-DEL-CASCADE-001', :cid, NOW(), NOW(), 100.00, 'pending', NOW(), NOW())
        """),
        {"cid": customer_id},
    )
    db_session.execute(
        text("""
            INSERT INTO daily_consumptions (customer_id, consumption_date, device_type,
                layer_type, created_at, updated_at)
            VALUES (:cid, NOW(), 'X', 'T', NOW(), NOW())
        """),
        {"cid": customer_id},
    )
    db_session.execute(
        text("""
            INSERT INTO balance_whitelists (customer_id, static_balance, remark, created_at, updated_at)
            VALUES (:cid, 1000.00, '测试白名单', NOW(), NOW())
        """),
        {"cid": customer_id},
    )
    db_session.execute(
        text("""
            INSERT INTO daily_orders (order_code, customer_id, create_date, sync_date, created_at, updated_at)
            VALUES ('ORD-DEL-CASCADE-001', :cid, NOW(), NOW(), NOW(), NOW())
        """),
        {"cid": customer_id},
    )
    tag_id = db_session.execute(
        text("""
            INSERT INTO tags (name, type, created_at, updated_at)
            VALUES ('删除级联标签', 'customer', NOW(), NOW())
            RETURNING id
        """),
    ).scalar()
    db_session.execute(
        text("INSERT INTO customer_tags (customer_id, tag_id) VALUES (:cid, :tid)"),
        {"cid": customer_id, "tid": tag_id},
    )
    db_session.execute(
        text("INSERT INTO profile_tags (profile_id, tag_id) VALUES (:pid, :tid)"),
        {"pid": profile_id, "tid": tag_id},
    )
    db_session.commit()

    request, response = await test_client.delete(
        f"/api/v1/customers/{customer_id}",
        headers=auth_headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert data["message"] == "删除成功"

    # 断言全部关联数据级联软删除（deleted_at 置位）
    checks = [
        ("customers", "id", customer_id),
        ("customer_balances", "customer_id", customer_id),
        ("customer_profiles", "customer_id", customer_id),
        ("invoices", "customer_id", customer_id),
        ("daily_consumptions", "customer_id", customer_id),
        ("balance_whitelists", "customer_id", customer_id),
        ("daily_orders", "customer_id", customer_id),
        ("customer_tags", "customer_id", customer_id),
        ("profile_tags", "profile_id", profile_id),
    ]
    for table, col, value in checks:
        result = db_session.execute(
            text(f"SELECT deleted_at FROM {table} WHERE {col} = :v"),
            {"v": value},
        )
        deleted_at = result.scalar_one()
        assert deleted_at is not None, f"{table} 未级联软删除（customer_id={customer_id}）"

    # 标签定义本身不应被删除
    tag_deleted = db_session.execute(
        text("SELECT deleted_at FROM tags WHERE id = :tid"),
        {"tid": tag_id},
    ).scalar_one()
    assert tag_deleted is None


@pytest.mark.asyncio
async def test_get_customer_profile_success(test_client, auth_headers, customer_data):
    """测试获取客户画像 - 成功场景"""
    customer_id = customer_data["customer_id"]

    request, response = await test_client.get(
        f"/api/v1/customers/{customer_id}/profile",
        headers=auth_headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0


@pytest.mark.asyncio
async def test_get_customer_profile_not_found(test_client, auth_headers):
    """测试获取客户画像 - 客户不存在"""
    request, response = await test_client.get(
        "/api/v1/customers/999999/profile",
        headers=auth_headers,
    )

    assert response.status == 404
    data = response.json
    assert data["code"] == 40401
    assert data["message"] == "客户不存在"


@pytest.mark.asyncio
async def test_update_customer_profile_success(
    test_client, auth_headers, customer_data, db_session
):
    """测试更新客户画像 - 成功场景"""
    customer_id = customer_data["customer_id"]

    # 先创建行业类型，确保 "互联网" 存在（可能已存在，返回 409 也算成功）
    _req, ind_resp = await test_client.post(
        "/api/v1/industry-types",
        json={"name": "互联网", "sort_order": 1},
        headers=auth_headers,
    )
    assert ind_resp.status in (200, 201, 409)

    profile_data = {
        "scale_level": "large",
        "consume_level": "high",
        "industry": "互联网",
        "is_real_estate": False,
        "description": "测试描述",
    }

    request, response = await test_client.put(
        f"/api/v1/customers/{customer_id}/profile",
        headers=auth_headers,
        json=profile_data,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert data["message"] == "更新成功"
    assert data["data"]["scale_level"] == "large"
    assert data["data"]["industry"] == "互联网"


@pytest.mark.asyncio
async def test_update_customer_profile_not_found(test_client, auth_headers):
    """测试更新客户画像 - 客户不存在"""
    profile_data = {"scale_level": "large"}

    request, response = await test_client.put(
        "/api/v1/customers/999999/profile",
        headers=auth_headers,
        json=profile_data,
    )

    assert response.status == 404
    data = response.json
    assert data["code"] == 40401
    assert data["message"] == "客户不存在"


@pytest.mark.asyncio
async def test_download_import_template(test_client, auth_headers):
    """测试下载 Excel 导入模板"""
    request, response = await test_client.get(
        "/api/v1/customers/import-template",
        headers=auth_headers,
    )

    assert response.status == 200
    assert (
        response.headers.get("Content-Type")
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert "客户导入模板.xlsx" in response.headers.get("Content-Disposition", "")


@pytest.mark.asyncio
async def test_download_import_template_field_structure(test_client, auth_headers):
    """测试下载导入模板 - 验证模板字段结构正确性"""
    from openpyxl import load_workbook

    request, response = await test_client.get(
        "/api/v1/customers/import-template",
        headers=auth_headers,
    )

    assert response.status == 200

    # 解析返回的 Excel 文件
    wb = load_workbook(io.BytesIO(response.body))
    ws = wb.active

    assert ws.title == "客户导入模板"

    # 验证第 1 行：表头字段（27 个字段）
    headers = [cell.value for cell in ws[1]]
    expected_headers = [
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
    assert headers == expected_headers, f"表头不匹配: {headers}"

    # 验证第 2 行：中文说明
    notes = [cell.value for cell in ws[2]]
    assert "必填" in str(notes[0])  # company_id
    assert "必填" in str(notes[1])  # name
    assert "运营经理" in str(notes[2])  # manager
    assert "销售经理" in str(notes[3])  # sales_manager
    assert "正式账号" in str(notes[4])  # account_type
    assert "定价" in str(notes[6])  # price_policy
    assert "prepaid" in str(notes[7])  # settlement_type

    # 验证无示例数据行：第 3 行起应为空（示例数据会被 read_import_dataframe
    # 当作真实客户导入；示例值已并入第 2 行说明文字）
    assert ws.max_row == 2


@pytest.mark.asyncio
async def test_download_import_template_header_count(test_client, auth_headers):
    """测试下载导入模板 - 验证表头数量为 27 个字段（含经理列、is_real_estate、settlement_account_id）"""
    from openpyxl import load_workbook

    request, response = await test_client.get(
        "/api/v1/customers/import-template",
        headers=auth_headers,
    )

    assert response.status == 200

    wb = load_workbook(io.BytesIO(response.body))
    ws = wb.active

    header_count = sum(1 for cell in ws[1] if cell.value is not None)
    assert header_count == 27, f"期望 27 个表头，实际 {header_count} 个"


@pytest.mark.asyncio
async def test_download_import_template_unauthorized(test_client):
    """测试下载导入模板 - 未认证访问应返回 401"""
    request, response = await test_client.get(
        "/api/v1/customers/import-template",
    )

    assert response.status == 401


@pytest.mark.asyncio
async def test_download_import_template_no_import_permission(test_client, db_session):
    """测试下载导入模板 - 无 import 权限的用户仍可下载（权限已放开）"""

    import time

    unique_suffix = int(time.time())
    username = f"template_only_user_{unique_suffix}"
    role_name = f"view_only_{unique_suffix}"
    password = "test123456"

    # 清理旧数据
    db_session.execute(
        text("DELETE FROM users WHERE username = :username"),
        {"username": username},
    )
    db_session.commit()

    password_hash = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
    db_session.execute(
        text("""
        INSERT INTO users (username, password_hash, email, is_active, created_at)
        VALUES (:username, :password_hash, :email, :is_active, NOW())
        """),
        {
            "username": username,
            "password_hash": password_hash,
            "email": "template_only@example.com",
            "is_active": True,
        },
    )

    # 创建只有 customers:view 权限的角色
    db_session.execute(text("DELETE FROM roles WHERE name = :role_name"), {"role_name": role_name})
    db_session.execute(
        text("""
        INSERT INTO roles (name, description, created_at)
        VALUES (:name, :description, NOW())
        """),
        {"name": role_name, "description": "仅查看角色"},
    )
    result = db_session.execute(
        text("SELECT id FROM roles WHERE name = :role_name"), {"role_name": role_name}
    )
    role_id = result.scalar_one()

    # 仅赋予 customers:view 权限（不赋予 customers:import）
    # 确保权限存在（test_user fixture 未使用时权限表可能为空）
    result = db_session.execute(text("SELECT id FROM permissions WHERE code = 'customers:view'"))
    perm_row = result.fetchone()
    if perm_row is None:
        db_session.execute(
            text("""
            INSERT INTO permissions (code, name, description, module, created_at)
            VALUES ('customers:view', '查看客户', '查看客户列表和详情', 'customers', NOW())
            ON CONFLICT (code) DO NOTHING
            """)
        )
        db_session.commit()
        # 重新查询获取权限 ID
        perm_result = db_session.execute(
            text("SELECT id FROM permissions WHERE code = 'customers:view'")
        )
        perm_row = perm_result.fetchone()
        if perm_row is None:
            raise RuntimeError("Failed to create or find permission 'customers:view'")
        perm_id = perm_row[0]
    else:
        perm_id = perm_row[0]

    db_session.execute(
        text("DELETE FROM role_permissions WHERE role_id = :role_id"),
        {"role_id": role_id},
    )
    db_session.execute(
        text("""
        INSERT INTO role_permissions (role_id, permission_id)
        VALUES (:role_id, :permission_id)
        """),
        {"role_id": role_id, "permission_id": perm_id},
    )

    # 关联用户到角色
    result = db_session.execute(
        text("SELECT id FROM users WHERE username = :username"),
        {"username": username},
    )
    user_id = result.scalar_one()

    db_session.execute(
        text("DELETE FROM user_roles WHERE user_id = :user_id"),
        {"user_id": user_id},
    )
    db_session.execute(
        text("""
        INSERT INTO user_roles (user_id, role_id)
        VALUES (:user_id, :role_id)
        """),
        {"user_id": user_id, "role_id": role_id},
    )
    db_session.commit()

    try:
        # 登录
        login_request, login_response = await test_client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": password},
        )
        assert login_response.status == 200
        token = login_response.json["data"]["access_token"]

        # 下载模板 - 应该成功（200），因为不再需要 customers:import 权限
        request, response = await test_client.get(
            "/api/v1/customers/import-template",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status == 200
        assert (
            response.headers.get("Content-Type")
            == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
    finally:
        db_session.execute(
            text(
                "DELETE FROM user_roles WHERE user_id = (SELECT id FROM users WHERE username = :username)"
            ),
            {"username": username},
        )
        db_session.execute(
            text(
                "DELETE FROM role_permissions WHERE role_id = (SELECT id FROM roles WHERE name = :role_name)"
            ),
            {"role_name": role_name},
        )
        db_session.execute(
            text("DELETE FROM users WHERE username = :username"),
            {"username": username},
        )
        db_session.execute(
            text("DELETE FROM roles WHERE name = :role_name"),
            {"role_name": role_name},
        )
        db_session.commit()


@pytest.mark.asyncio
async def test_import_customers_success(test_client, auth_headers, db_session):
    """测试 Excel 导入客户 - 成功场景"""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(
        [
            "company_id",
            "name",
            "account_type",
            "industry",
            "settlement_type",
            "is_key_customer",
            "email",
        ]
    )
    ws.append(
        [
            1000001,
            "导入测试公司 1",
            "正式账号",
            "互联网",
            "prepaid",
            "false",
            "import1@example.com",
        ]
    )
    ws.append(
        [
            1000002,
            "导入测试公司 2",
            "试用账号",
            "房地产",
            "postpaid",
            "true",
            "import2@example.com",
        ]
    )

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    # 行业名必须已存在于 industry_types：行业映射失败的行会被行级拒绝、不入库
    # （对齐其它导入路径「行级错误 → 该行不入库」的约定），故成功场景须先 seed 行内用到的行业。
    db_session.execute(
        text(
            "INSERT INTO industry_types (name, sort_order, created_at) "
            "VALUES ('互联网', 1, NOW()), ('房地产', 2, NOW()) ON CONFLICT (name) DO NOTHING"
        )
    )
    db_session.commit()

    files = {
        "file": (
            "test_import.xlsx",
            output.getvalue(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    }

    request, response = await test_client.post(
        "/api/v1/customers/import",
        headers=auth_headers,
        files=files,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert data["message"] == "导入完成"
    assert data["data"]["success_count"] == 2

    db_session.execute(
        text("DELETE FROM customers WHERE company_id >= 1000000 AND company_id < 1000010")
    )
    db_session.commit()


@pytest.mark.asyncio
async def test_import_customers_from_downloaded_template(test_client, auth_headers, db_session):
    """测试下载的模板可直接导入：模板第 2 行中文说明行不被当作数据行"""
    from openpyxl import load_workbook

    request, template = await test_client.get(
        "/api/v1/customers/import-template",
        headers=auth_headers,
    )
    assert template.status == 200

    company_id = 1000021
    wb = load_workbook(io.BytesIO(template.body))
    ws = wb.active
    # 模板无示例数据行：第 3 行起需写完整数据行，必填列 company_id/name 不可留空
    ws.cell(row=3, column=1).value = company_id
    ws.cell(row=3, column=2).value = "模板回灌公司"
    output = io.BytesIO()
    wb.save(output)

    request, response = await test_client.post(
        "/api/v1/customers/import",
        headers=auth_headers,
        files={
            "file": (
                "template.xlsx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )

    try:
        assert response.status == 200
        data = response.json["data"]
        assert data["errors"] == []
        assert data["success_count"] == 1
    finally:
        db_session.execute(
            text("DELETE FROM customers WHERE company_id = :cid"), {"cid": company_id}
        )
        db_session.commit()


@pytest.mark.asyncio
async def test_import_customers_missing_file(test_client, auth_headers):
    """测试 Excel 导入客户 - 缺少文件"""
    request, response = await test_client.post(
        "/api/v1/customers/import",
        headers=auth_headers,
    )

    assert response.status == 400
    data = response.json
    assert data["code"] == 40001
    assert data["message"] == "请上传 Excel 文件"


@pytest.mark.asyncio
async def test_import_customers_wrong_format(test_client, auth_headers):
    """测试 Excel 导入客户 - 文件格式错误"""
    files = {"file": ("test.txt", b"not an excel file", "text/plain")}

    request, response = await test_client.post(
        "/api/v1/customers/import",
        headers=auth_headers,
        files=files,
    )

    assert response.status == 400
    data = response.json
    assert data["code"] == 40002
    assert data["message"] == "请上传 .xlsx 格式的文件"


@pytest.mark.asyncio
async def test_import_customers_missing_columns(test_client, auth_headers):
    """测试 Excel 导入客户 - 缺少必填列"""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["company_id"])
    ws.append(["MISSING_NAME"])

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    files = {
        "file": (
            "test_missing.xlsx",
            output.getvalue(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    }

    request, response = await test_client.post(
        "/api/v1/customers/import",
        headers=auth_headers,
        files=files,
    )

    assert response.status == 400
    data = response.json
    assert data["code"] == 40003
    assert "缺少必填列" in data["message"]


@pytest.mark.asyncio
async def test_import_customers_with_template_notes_row(test_client, auth_headers, db_session):
    """测试导入带中文说明行的模板文件（智能跳过逻辑）"""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    # 第 1 行：列名
    ws.append(["company_id", "name", "account_type"])
    # 第 2 行：中文说明（模板特征）
    ws.append(["必填", "必填", "可选"])
    # 第 3 行：实际数据
    ws.append([1000010, "模板测试公司", "正式账号"])

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    files = {
        "file": (
            "test_template.xlsx",
            output.getvalue(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    }

    request, response = await test_client.post(
        "/api/v1/customers/import",
        headers=auth_headers,
        files=files,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert data["data"]["success_count"] == 1

    # 清理测试数据
    db_session.execute(
        text("DELETE FROM customers WHERE company_id >= 1000010 AND company_id < 1000020")
    )
    db_session.commit()


@pytest.mark.asyncio
async def test_import_customers_invalid_email_should_fail(test_client, auth_headers, db_session):
    """测试导入 - 邮箱格式错误应返回错误信息"""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["company_id", "name", "email"])
    ws.append([1000020, "邮箱错误测试", "not-an-email"])

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    files = {
        "file": (
            "test_bad_email.xlsx",
            output.getvalue(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    }

    request, response = await test_client.post(
        "/api/v1/customers/import",
        headers=auth_headers,
        files=files,
    )

    assert response.status == 200
    data = response.json
    assert data["data"]["error_count"] >= 1

    db_session.execute(
        text("DELETE FROM customers WHERE company_id >= 1000020 AND company_id < 1000030")
    )
    db_session.commit()


@pytest.mark.asyncio
async def test_import_customers_empty_required_fields(test_client, auth_headers, db_session):
    """测试导入 - 必填字段为空应返回错误"""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["company_id", "name"])
    # Use None (NaN) values - pandas will include these rows
    ws.append([None, "Company with empty company_id"])
    ws.append(["EMPTY_NAME", None])

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    files = {
        "file": (
            "test_empty_required.xlsx",
            output.getvalue(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    }

    request, response = await test_client.post(
        "/api/v1/customers/import",
        headers=auth_headers,
        files=files,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    # Empty company_id and name should be recorded as errors
    assert data["data"]["error_count"] >= 2
    assert data["data"]["success_count"] == 0


@pytest.mark.asyncio
async def test_import_customers_duplicate_company_id(test_client, auth_headers, db_session):
    """测试导入 - 重复 company_id 应部分成功或报错"""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["company_id", "name"])
    ws.append([1000030, "公司 A"])
    ws.append([1000030, "公司 B"])

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    files = {
        "file": (
            "test_duplicate.xlsx",
            output.getvalue(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    }

    request, response = await test_client.post(
        "/api/v1/customers/import",
        headers=auth_headers,
        files=files,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert data["data"]["success_count"] >= 1 or data["data"]["error_count"] >= 1

    db_session.execute(
        text("DELETE FROM customers WHERE company_id >= 1000030 AND company_id < 1000040")
    )
    db_session.commit()


@pytest.mark.asyncio
async def test_import_customers_invalid_price_policy(test_client, auth_headers):
    """测试导入 - 非法 price_policy 值应被正确处理"""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["company_id", "name", "price_policy"])
    ws.append(["INVALID_POLICY", "非法策略测试", "非法值"])

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    files = {
        "file": (
            "test_invalid_policy.xlsx",
            output.getvalue(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    }

    request, response = await test_client.post(
        "/api/v1/customers/import",
        headers=auth_headers,
        files=files,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert data["data"]["error_count"] >= 1


@pytest.mark.asyncio
async def test_import_customers_unknown_industry_reports_error(
    test_client, auth_headers, db_session
):
    """测试导入 - 行业类型不存在时须回传行级错误

    回归防护 —— 行业映射阶段的校验错误若被 service 返回的 errors 整体覆盖，
    响应会退化为 error_count=0 / errors=[]，用户误以为全部导入成功。
    """
    from openpyxl import Workbook

    unknown_industry = "绝不存在的行业名ZZZ"
    wb = Workbook()
    ws = wb.active
    ws.append(["company_id", "name", "industry"])
    ws.append([1000050, "未知行业客户", unknown_industry])
    ws.append([1000051, "正常客户", None])

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    files = {
        "file": (
            "test_unknown_industry.xlsx",
            output.getvalue(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    }

    request, response = await test_client.post(
        "/api/v1/customers/import",
        headers=auth_headers,
        files=files,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    errors = data["data"]["errors"]
    assert any(unknown_industry in e for e in errors), data["data"]
    assert data["data"]["error_count"] == 1
    # M9 回归防护：行业映射失败的行不入库（success_count 仅统计有效行）
    assert data["data"]["success_count"] == 1
    # 直接查库确认无效行（company_id=1000050）未被创建
    created_count = db_session.execute(
        text("SELECT COUNT(*) FROM customers WHERE company_id = 1000050")
    ).scalar()
    assert created_count == 0

    db_session.execute(
        text("DELETE FROM customers WHERE company_id >= 1000050 AND company_id < 1000060")
    )
    db_session.commit()


@pytest.mark.asyncio
async def test_import_customers_full_fields_persist(test_client, auth_headers, db_session):
    """测试导入 - 导出文件所列字段须完整落库

    回归防护 —— 导入模板与导出同构（26 列），以下字段此前在批量导入链路
    被静默丢弃或错误存储：
    - require_reconciliation（模板缺列 + 服务不处理）→ 应转布尔入库
    - scale_level（profile_fields 缺该键）→ 应写 customer_profiles.scale_level
    - settlement_type 中文值「预付费/后付费」→ 应转英文 prepaid/postpaid 存储
    - cooperation_status 未知值（如 bding）→ 应回传行级错误而非静默置空
    """
    from openpyxl import Workbook

    # 行业名须已存在（与其它导入用例一致）
    db_session.execute(
        text(
            "INSERT INTO industry_types (name, sort_order, created_at) "
            "VALUES ('房产经纪', 2, NOW()) ON CONFLICT (name) DO NOTHING"
        )
    )
    db_session.commit()

    wb = Workbook()
    ws = wb.active
    ws.append(
        [
            "company_id",
            "name",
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
            "scale_level",
            "consume_level",
            "monthly_avg_shots",
            "monthly_avg_shots_estimated",
            "estimated_annual_spend",
            "actual_annual_spend_2025",
        ]
    )
    # 两条正常行：中文结算方式 + require_reconciliation/scale_level 落库
    ws.append(
        [
            1000060,
            "字段全量客户 A",
            "正式账号",
            "房产经纪",
            "定价",
            "预付费",
            "月结",
            "是",
            "是",
            "full_a@example.com",
            "易遨",
            "2024-01-15",
            "2024-02-01",
            "active",
            "是",
            "是",
            "否",
            "备注A",
            "S",
            "C1",
            500,
            450,
            50000.00,
            45000.00,
        ]
    )
    ws.append(
        [
            1000061,
            "字段全量客户 B",
            "正式账号",
            "房产经纪",
            None,
            "后付费",
            None,
            "否",
            "否",
            None,
            None,
            None,
            None,
            "noused",
            "否",
            "否",
            "是",
            None,
            "A",
            "C2",
            None,
            None,
            None,
            None,
        ]
    )
    # 一条未知合作状态行：应行级报错
    ws.append(
        [
            1000062,
            "脏状态客户",
            "正式账号",
            "房产经纪",
            None,
            "预付费",
            None,
            "否",
            "否",
            None,
            None,
            None,
            None,
            "bding",
            "是",
            "是",
            "否",
            None,
            None,
            None,
            None,
            None,
            None,
            None,
        ]
    )

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    files = {
        "file": (
            "test_full_fields.xlsx",
            output.getvalue(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    }

    request, response = await test_client.post(
        "/api/v1/customers/import",
        headers=auth_headers,
        files=files,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert data["data"]["success_count"] == 2, data["data"]
    assert data["data"]["error_count"] == 1, data["data"]
    assert any("bding" in e for e in data["data"]["errors"]), data["data"]

    try:
        # 中文结算方式已转英文存储值
        st_rows = db_session.execute(
            text(
                "SELECT company_id, settlement_type FROM customers "
                "WHERE company_id IN (1000060, 1000061)"
            )
        ).all()
        st_map = {cid: st for cid, st in st_rows}
        assert st_map[1000060] == "prepaid", st_map
        assert st_map[1000061] == "postpaid", st_map

        # require_reconciliation 转布尔入库
        auto_rows = db_session.execute(
            text(
                "SELECT company_id, require_reconciliation FROM customers "
                "WHERE company_id IN (1000060, 1000061)"
            )
        ).all()
        auto_map = {cid: v for cid, v in auto_rows}
        assert auto_map[1000060] is True, auto_map
        assert auto_map[1000061] is False, auto_map

        # is_real_estate 转布尔入库（是/否 → True/False）
        re_rows = db_session.execute(
            text(
                "SELECT company_id, is_real_estate FROM customers "
                "WHERE company_id IN (1000060, 1000061)"
            )
        ).all()
        re_map = {cid: v for cid, v in re_rows}
        assert re_map[1000060] is True, re_map
        assert re_map[1000061] is False, re_map

        # scale_level 写入 customer_profiles
        sl_rows = db_session.execute(
            text(
                "SELECT c.company_id, p.scale_level FROM customer_profiles p "
                "JOIN customers c ON c.id = p.customer_id "
                "WHERE c.company_id IN (1000060, 1000061)"
            )
        ).all()
        sl_map = {cid: sl for cid, sl in sl_rows}
        assert sl_map[1000060] == "S", sl_map
        assert sl_map[1000061] == "A", sl_map

        # 脏状态行未入库
        bad_count = db_session.execute(
            text("SELECT COUNT(*) FROM customers WHERE company_id = 1000062")
        ).scalar()
        assert bad_count == 0
    finally:
        db_session.execute(
            text("DELETE FROM customers WHERE company_id >= 1000060 AND company_id < 1000070")
        )
        db_session.execute(text("DELETE FROM industry_types WHERE name = '房产经纪'"))
        db_session.commit()


@pytest.mark.asyncio
async def test_import_customers_accepts_db_driven_cooperation_status(
    test_client, auth_headers, db_session
):
    """测试导入 - 合作状态实时取字典表：页面新增的枚举值可正常导入

    回归防护 —— 此前 batch_create_customers 硬编码 active/suspended/terminated/noused，
    「合作状态」页面新增枚举（如 bding/拓展中）后导入仍报「无效的合作状态」；
    修复后预检查/入库与 cooperation_statuses 表实时对齐（value 直接匹配 +
    中文 name 映射）。
    """
    from openpyxl import Workbook

    # 模拟「合作状态」页面新增的枚举值
    db_session.execute(
        text(
            "INSERT INTO cooperation_statuses (name, value, sort_order, created_at, updated_at) "
            "VALUES ('拓展中', 'bding', 0, NOW(), NOW()) "
            "ON CONFLICT (value) DO NOTHING"
        )
    )
    db_session.commit()

    wb = Workbook()
    ws = wb.active
    ws.append(["company_id", "name", "cooperation_status"])
    # 英文 value 直接匹配
    ws.append([1000070, "表驱动状态客户", "bding"])
    # 中文 name 映射为 value
    ws.append([1000071, "中文名状态客户", "拓展中"])

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    files = {
        "file": (
            "test_db_status.xlsx",
            output.getvalue(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    }

    # 预检查：两行均通过
    request, response = await test_client.post(
        "/api/v1/customers/import?dry_run=true",
        headers=auth_headers,
        files=files,
    )
    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert data["data"]["success_count"] == 2, data["data"]
    assert data["data"]["error_count"] == 0, data["data"]

    # 正式导入：两行均落库，中文名归一为英文 value
    request, response = await test_client.post(
        "/api/v1/customers/import",
        headers=auth_headers,
        files=files,
    )
    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert data["data"]["success_count"] == 2, data["data"]
    assert data["data"]["error_count"] == 0, data["data"]

    try:
        rows = db_session.execute(
            text(
                "SELECT company_id, cooperation_status FROM customers "
                "WHERE company_id IN (1000070, 1000071)"
            )
        ).all()
        status_map = {cid: s for cid, s in rows}
        assert status_map[1000070] == "bding", status_map
        assert status_map[1000071] == "bding", status_map
    finally:
        db_session.execute(
            text("DELETE FROM customers WHERE company_id >= 1000070 AND company_id < 1000080")
        )
        db_session.execute(text("DELETE FROM cooperation_statuses WHERE value = 'bding'"))
        db_session.commit()


@pytest.mark.asyncio
async def test_import_customers_without_notes_row(test_client, auth_headers, db_session):
    """测试导入普通用户文件（无说明行，不应跳过）"""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["company_id", "name"])
    ws.append([1000040, "普通公司 A"])
    ws.append([1000041, "普通公司 B"])

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    files = {
        "file": (
            "test_normal.xlsx",
            output.getvalue(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    }

    request, response = await test_client.post(
        "/api/v1/customers/import",
        headers=auth_headers,
        files=files,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert data["data"]["success_count"] == 2

    # 清理测试数据
    db_session.execute(
        text("DELETE FROM customers WHERE company_id >= 1000040 AND company_id < 1000050")
    )
    db_session.commit()


@pytest.mark.asyncio
async def test_export_customers_success(test_client, auth_headers, customer_data):
    """测试 Excel 导出客户 - 成功场景"""
    request, response = await test_client.get(
        "/api/v1/customers/export",
        headers=auth_headers,
    )

    assert response.status == 200
    assert (
        response.headers.get("Content-Type")
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert "customers_" in response.headers.get("Content-Disposition", "")
    assert ".xlsx" in response.headers.get("Content-Disposition", "")


@pytest.mark.asyncio
async def test_export_customers_with_filters(test_client, auth_headers, customer_data):
    """测试 Excel 导出客户 - 带筛选条件"""
    request, response = await test_client.get(
        "/api/v1/customers/export",
        headers=auth_headers,
    )

    assert response.status == 200
    assert (
        response.headers.get("Content-Type")
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )


@pytest.mark.asyncio
async def test_export_customers_contains_test_data(test_client, auth_headers, customer_data):
    """测试导出 - 验证导出文件包含测试数据"""
    from openpyxl import load_workbook

    request, response = await test_client.get(
        "/api/v1/customers/export",
        headers=auth_headers,
    )

    assert response.status == 200

    wb = load_workbook(io.BytesIO(response.body))
    ws = wb.active

    row_count = ws.max_row
    assert row_count >= 2, f"期望至少 2 行，实际 {row_count} 行"

    # 查找测试数据（company_id 1001/1002/1003 或包含"测试公司"的名称）
    found_test_data = False
    for row in ws.iter_rows(min_row=2, values_only=True):
        # company_id 在第 1 列，name 在第 2 列
        if row[0] in (1001, 1002, 1003) or (row[1] and "测试公司" in str(row[1])):
            found_test_data = True
            break
    assert found_test_data, "导出文件未找到测试数据"


@pytest.mark.asyncio
async def test_export_customers_field_consistency(test_client, auth_headers, customer_data):
    """测试导出 - 验证导出文件字段与导入模板字段一致性"""
    from openpyxl import load_workbook

    request, response = await test_client.get(
        "/api/v1/customers/export",
        headers=auth_headers,
    )

    assert response.status == 200

    wb = load_workbook(io.BytesIO(response.body))
    ws = wb.active

    export_headers = [cell.value for cell in ws[1] if cell.value is not None]

    template_headers = [
        "company_id",
        "name",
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

    for header in template_headers:
        assert header in export_headers, f"导出文件缺少字段: {header}"

    # Verify company_id values are integers
    for row in ws.iter_rows(min_row=2, values_only=True):
        if row[0] is not None:
            assert isinstance(row[0], (int, float)), f"company_id 应为整数，实际为 {type(row[0])}"


@pytest.mark.asyncio
async def test_customers_unauthorized(test_client):
    """测试未认证访问"""
    request, response = await test_client.get("/api/v1/customers")

    assert response.status in [401, 403]


@pytest.mark.asyncio
async def test_customers_missing_permission(test_client, db_session):
    """测试缺少权限访问"""

    username = "no_perm_user"
    password = "test123456"
    import bcrypt

    db_session.execute(
        text("DELETE FROM users WHERE username = :username"),
        {"username": username},
    )
    password_hash = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
    db_session.execute(
        text("""
        INSERT INTO users (username, password_hash, email, is_active, created_at)
        VALUES (:username, :password_hash, :email, :is_active, NOW())
        """),
        {
            "username": username,
            "password_hash": password_hash,
            "email": "noperm@example.com",
            "is_active": True,
        },
    )
    db_session.commit()

    try:
        login_request, login_response = await test_client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": password},
        )
        assert login_response.status == 200
        token = login_response.json["data"]["access_token"]

        # Patch permission cache (now imported lazily inside require_permission)
        from app.cache import permissions as perm_module

        original_get = perm_module.permission_cache.get_permissions
        perm_module.permission_cache.get_permissions = AsyncMock(return_value=set())

        try:
            request, response = await test_client.get(
                "/api/v1/customers",
                headers={"Authorization": f"Bearer {token}"},
            )

            assert response.status == 403
        finally:
            perm_module.permission_cache.get_permissions = original_get
    finally:
        db_session.execute(
            text("DELETE FROM users WHERE username = :username"),
            {"username": username},
        )
        db_session.commit()


# ==================== is_real_estate Filter Tests ====================


@pytest.mark.asyncio
async def test_list_customers_filter_is_real_estate_true(test_client, auth_headers, db_session):
    """测试 is_real_estate=true 筛选 — 预期失败：筛选功能未实现"""
    from sqlalchemy import text

    # 清理已有客户数据
    db_session.execute(text("TRUNCATE customers CASCADE"))
    db_session.commit()

    # 创建测试客户：2个房产客户 + 1个非房产客户
    customers = [
        {
            "company_id": 2001,
            "name": "房产公司 A",
            "account_type": "正式账号",
            "settlement_type": "prepaid",
            "is_key_customer": False,
            "is_real_estate": True,
            "email": "re_a@example.com",
        },
        {
            "company_id": 2002,
            "name": "房产公司 B",
            "account_type": "正式账号",
            "settlement_type": "postpaid",
            "is_key_customer": True,
            "is_real_estate": True,
            "email": "re_b@example.com",
        },
        {
            "company_id": 2003,
            "name": "非房产公司",
            "account_type": "试用账号",
            "settlement_type": "prepaid",
            "is_key_customer": False,
            "is_real_estate": False,
            "email": "non_re@example.com",
        },
    ]

    for cust in customers:
        db_session.execute(
            text("""
            INSERT INTO customers (company_id, name, account_type,
                settlement_type, is_key_customer, is_real_estate, email, created_at)
            VALUES (:company_id, :name, :account_type,
                :settlement_type, :is_key_customer, :is_real_estate, :email, NOW())
            """),
            cust,
        )
    db_session.commit()

    # 筛选 is_real_estate=true
    request, response = await test_client.get(
        "/api/v1/customers?is_real_estate=true",
        headers=auth_headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0

    # 断言失败：筛选未实现，返回全部3条而非仅2条
    assert len(data["data"]["list"]) == 2, (
        f"Expected 2 real estate customers, got {len(data['data']['list'])}. "
        "is_real_estate filter not implemented in route+service"
    )
    for item in data["data"]["list"]:
        assert item["is_real_estate"] is True


@pytest.mark.asyncio
async def test_list_customers_filter_is_real_estate_false(test_client, auth_headers, db_session):
    """测试 is_real_estate=false 筛选 — 预期失败：筛选功能未实现"""
    from sqlalchemy import text

    # 清理已有客户数据
    db_session.execute(text("TRUNCATE customers CASCADE"))
    db_session.commit()

    # 创建测试客户：1个房产 + 2个非房产（含 NULL）
    customers = [
        {
            "company_id": 2101,
            "name": "房产公司",
            "account_type": "正式账号",
            "settlement_type": "prepaid",
            "is_key_customer": True,
            "is_real_estate": True,
            "email": "re@example.com",
        },
        {
            "company_id": 2102,
            "name": "非房产公司",
            "account_type": "试用账号",
            "settlement_type": "postpaid",
            "is_key_customer": False,
            "is_real_estate": False,
            "email": "non_re@example.com",
        },
        {
            "company_id": 2103,
            "name": "未设置公司",
            "account_type": "正式账号",
            "settlement_type": "prepaid",
            "is_key_customer": False,
            "is_real_estate": None,
            "email": "null_re@example.com",
        },
    ]

    for cust in customers:
        db_session.execute(
            text("""
            INSERT INTO customers (company_id, name, account_type,
                settlement_type, is_key_customer, is_real_estate, email, created_at)
            VALUES (:company_id, :name, :account_type,
                :settlement_type, :is_key_customer, :is_real_estate, :email, NOW())
            """),
            cust,
        )
    db_session.commit()

    # 筛选 is_real_estate=false
    request, response = await test_client.get(
        "/api/v1/customers?is_real_estate=false",
        headers=auth_headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0

    # 断言失败：筛选未实现，返回全部3条而非仅1条
    assert len(data["data"]["list"]) == 1, (
        f"Expected 1 non-real-estate customer, got {len(data['data']['list'])}. "
        "is_real_estate filter not implemented in route+service"
    )
    for item in data["data"]["list"]:
        assert item["is_real_estate"] is False


@pytest.mark.asyncio
async def test_export_customers_filter_is_real_estate(test_client, auth_headers, db_session):
    """测试导出接口 is_real_estate 筛选 — 预期失败：筛选功能未实现"""
    from sqlalchemy import text

    # 清理已有客户数据
    db_session.execute(text("TRUNCATE customers CASCADE"))
    db_session.commit()

    customers = [
        {
            "company_id": 2201,
            "name": "房产公司",
            "account_type": "正式账号",
            "settlement_type": "prepaid",
            "is_key_customer": False,
            "is_real_estate": True,
            "email": "re_export@example.com",
        },
        {
            "company_id": 2202,
            "name": "非房产公司",
            "account_type": "试用账号",
            "settlement_type": "postpaid",
            "is_key_customer": False,
            "is_real_estate": False,
            "email": "non_re_export@example.com",
        },
    ]

    for cust in customers:
        db_session.execute(
            text("""
            INSERT INTO customers (company_id, name, account_type,
                settlement_type, is_key_customer, is_real_estate, email, created_at)
            VALUES (:company_id, :name, :account_type,
                :settlement_type, :is_key_customer, :is_real_estate, :email, NOW())
            """),
            cust,
        )
    db_session.commit()

    # 导出接口带 is_real_estate=true 筛选
    request, response = await test_client.get(
        "/api/v1/customers/export?is_real_estate=true",
        headers=auth_headers,
    )

    assert response.status == 200
    # 导出成功，但筛选未实现，所以导出文件会包含非房产客户
    # 这个测试只验证导出接口能响应（不报错），不验证内容
    # 预期：筛选功能缺失，但接口不崩溃
    import io

    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(response.body))
    ws = wb.active

    # 筛选未实现 → 导出全部2条客户；筛选实现后 → 只导出1条房产客户
    row_count = ws.max_row - 1  # 减去表头行
    assert row_count == 1, (
        f"Expected 1 row (real estate only) after filtering, got {row_count}. "
        "is_real_estate filter not implemented in export route"
    )


# ============================================================
# require_reconciliation（是否对账）筛选测试
# 语义：NULL 视为「否」（与 billing.submit 分流口径一致）
# ============================================================


def _insert_reconciliation_customers(db_session, rows):
    from sqlalchemy import text

    db_session.execute(text("TRUNCATE customers CASCADE"))
    db_session.commit()
    for row in rows:
        db_session.execute(
            text("""
            INSERT INTO customers (company_id, name, account_type,
                require_reconciliation, created_at)
            VALUES (:company_id, :name, '正式账号', :require_reconciliation, NOW())
            """),
            row,
        )
    db_session.commit()


@pytest.mark.asyncio
async def test_list_customers_filter_require_reconciliation_true(
    test_client, auth_headers, db_session
):
    """筛「是」：只返回 require_reconciliation=true，NULL 不算「是」"""
    _insert_reconciliation_customers(
        db_session,
        [
            {"company_id": 2301, "name": "对账客户A", "require_reconciliation": True},
            {"company_id": 2302, "name": "对账客户B", "require_reconciliation": True},
            {"company_id": 2303, "name": "不对账客户", "require_reconciliation": False},
            {"company_id": 2304, "name": "历史空值客户", "require_reconciliation": None},
        ],
    )

    request, response = await test_client.get(
        "/api/v1/customers?require_reconciliation=true&force_refresh=true",
        headers=auth_headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert len(data["data"]["list"]) == 2, data["data"]["list"]
    for item in data["data"]["list"]:
        assert item["require_reconciliation"] is True


@pytest.mark.asyncio
async def test_list_customers_filter_require_reconciliation_false(
    test_client, auth_headers, db_session
):
    """筛「否」：false 与历史 NULL 都算「否」，合计返回"""
    _insert_reconciliation_customers(
        db_session,
        [
            {"company_id": 2311, "name": "对账客户", "require_reconciliation": True},
            {"company_id": 2312, "name": "不对账客户", "require_reconciliation": False},
            {"company_id": 2313, "name": "历史空值客户", "require_reconciliation": None},
        ],
    )

    request, response = await test_client.get(
        "/api/v1/customers?require_reconciliation=false&force_refresh=true",
        headers=auth_headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    names = {item["name"] for item in data["data"]["list"]}
    assert names == {"不对账客户", "历史空值客户"}, names
    for item in data["data"]["list"]:
        assert item["require_reconciliation"] is not True


@pytest.mark.asyncio
async def test_export_customers_filter_require_reconciliation(
    test_client, auth_headers, db_session
):
    """导出与列表同源：筛「否」导出时应包含 false 与 NULL，排除 true"""
    _insert_reconciliation_customers(
        db_session,
        [
            {"company_id": 2321, "name": "对账客户", "require_reconciliation": True},
            {"company_id": 2322, "name": "不对账客户", "require_reconciliation": False},
            {"company_id": 2323, "name": "历史空值客户", "require_reconciliation": None},
        ],
    )

    request, response = await test_client.get(
        "/api/v1/customers/export?require_reconciliation=false",
        headers=auth_headers,
    )

    assert response.status == 200

    import io

    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(response.body))
    ws = wb.active
    row_count = ws.max_row - 1  # 减去表头行
    assert row_count == 2, f"Expected 2 rows (false + NULL), got {row_count}"


# ============================================================
# ERP 系统选项来源测试
# 前端 EditCustomerDialog 中「ERP 系统」下拉的选项来源为
# 行业类型为「房产ERP」的客户列表，此处验证该 API 行为
# ============================================================


@pytest.mark.asyncio
async def test_list_customers_by_industry_real_estate_erp(test_client, auth_headers, db_session):
    """测试按行业类型「房产ERP」筛选客户 — ERP 系统选项的数据来源"""
    db_session.execute(text("TRUNCATE customers CASCADE"))
    db_session.execute(text("TRUNCATE industry_types CASCADE"))
    db_session.execute(text("TRUNCATE customer_profiles CASCADE"))
    db_session.commit()
    await cache_service.invalidate_customer_cache()

    # 插入行业类型
    db_session.execute(
        text("""
        INSERT INTO industry_types (name, sort_order, created_at)
        VALUES
            ('房产ERP', 3, NOW()),
            ('房产经纪', 2, NOW()),
            ('互联网', 1, NOW())
        """),
    )
    db_session.commit()

    # 查询行业类型 ID
    result = db_session.execute(
        text("SELECT id, name FROM industry_types WHERE name IN ('房产ERP', '房产经纪')")
    )
    industry_map = {row.name: row.id for row in result}

    # 插入 3 个客户：2 个房产ERP + 1 个房产经纪
    customers = [
        {
            "company_id": 3001,
            "name": "房产ERP客户A",
            "account_type": "正式账号",
            "settlement_type": "prepaid",
            "is_key_customer": False,
            "email": "erp_a@example.com",
        },
        {
            "company_id": 3002,
            "name": "房产ERP客户B",
            "account_type": "正式账号",
            "settlement_type": "postpaid",
            "is_key_customer": False,
            "email": "erp_b@example.com",
        },
        {
            "company_id": 3003,
            "name": "房产经纪客户C",
            "account_type": "试用账号",
            "settlement_type": "prepaid",
            "is_key_customer": False,
            "email": "agent_c@example.com",
        },
    ]

    for cust in customers:
        db_session.execute(
            text("""
            INSERT INTO customers (company_id, name, account_type,
                settlement_type, is_key_customer, email, created_at)
            VALUES (:company_id, :name, :account_type,
                :settlement_type, :is_key_customer, :email, NOW())
            """),
            cust,
        )
    db_session.commit()

    # 为客户创建 profile 并关联行业类型
    cust_rows = db_session.execute(
        text("SELECT id, company_id FROM customers WHERE company_id IN (3001, 3002, 3003)")
    ).fetchall()

    for row in cust_rows:
        if row.company_id in (3001, 3002):
            industry_id = industry_map["房产ERP"]
        else:
            industry_id = industry_map["房产经纪"]
        db_session.execute(
            text("""
            INSERT INTO customer_profiles (customer_id, industry_type_id, created_at)
            VALUES (:customer_id, :industry_type_id, NOW())
            """),
            {"customer_id": row.id, "industry_type_id": industry_id},
        )
    db_session.commit()

    # 测试：按 industry=房产ERP 筛选
    request, response = await test_client.get(
        "/api/v1/customers?industry=房产ERP",
        headers=auth_headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert data["data"]["total"] == 2, f"Expected 2 房产ERP customers, got {data['data']['total']}"

    names = [item["name"] for item in data["data"]["list"]]
    assert "房产ERP客户A" in names
    assert "房产ERP客户B" in names
    assert "房产经纪客户C" not in names

    # 验证返回的行业字段正确
    for item in data["data"]["list"]:
        assert item["industry"] == "房产ERP"

    # 清理
    db_session.execute(text("TRUNCATE customers CASCADE"))
    db_session.execute(text("TRUNCATE industry_types CASCADE"))
    db_session.execute(text("TRUNCATE customer_profiles CASCADE"))
    db_session.commit()
    await cache_service.invalidate_customer_cache()


@pytest.mark.asyncio
async def test_list_customers_by_industry_erp_empty(test_client, auth_headers, db_session):
    """测试按行业类型「房产ERP」筛选 — 无匹配客户时返回空列表"""
    db_session.execute(text("TRUNCATE customers CASCADE"))
    db_session.execute(text("TRUNCATE industry_types CASCADE"))
    db_session.execute(text("TRUNCATE customer_profiles CASCADE"))
    db_session.commit()
    await cache_service.invalidate_customer_cache()

    # 插入行业类型但不插入房产ERP的任何客户
    db_session.execute(
        text("""
        INSERT INTO industry_types (name, sort_order, created_at)
        VALUES ('房产ERP', 3, NOW())
        """),
    )
    db_session.commit()

    # 插入 1 个不匹配的客户
    db_session.execute(
        text("""
        INSERT INTO customers (company_id, name, account_type,
            settlement_type, is_key_customer, email, created_at)
        VALUES (3004, '非ERP客户', '正式账号', 'prepaid', false, 'no_erp@example.com', NOW())
        """),
    )
    db_session.commit()

    request, response = await test_client.get(
        "/api/v1/customers?industry=房产ERP",
        headers=auth_headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert data["data"]["total"] == 0
    assert len(data["data"]["list"]) == 0

    # 清理
    db_session.execute(text("TRUNCATE customers CASCADE"))
    db_session.execute(text("TRUNCATE industry_types CASCADE"))
    db_session.commit()
    await cache_service.invalidate_customer_cache()


@pytest.mark.asyncio
async def test_update_customer_erp_system(test_client, auth_headers, db_session):
    """测试更新客户的 erp_system 字段 — 确保字段可写入和读取"""
    db_session.execute(text("TRUNCATE customers CASCADE"))
    db_session.commit()

    # 创建测试客户
    db_session.execute(
        text("""
        INSERT INTO customers (company_id, name, account_type,
            settlement_type, is_key_customer, email, created_at)
        VALUES (3005, 'ERP测试客户', '正式账号', 'prepaid', false, 'erp_test@example.com', NOW())
        """),
    )
    db_session.commit()

    result = db_session.execute(text("SELECT id FROM customers WHERE company_id = 3005"))
    customer_id = result.scalar_one()

    # 更新 erp_system 字段
    request, response = await test_client.put(
        f"/api/v1/customers/{customer_id}",
        json={"erp_system": "房产ERP客户A"},
        headers=auth_headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0

    # 验证通过 GET 接口读取
    request, response = await test_client.get(
        f"/api/v1/customers/{customer_id}",
        headers=auth_headers,
    )

    assert response.status == 200
    data = response.json
    assert data["data"]["erp_system"] == "房产ERP客户A"

    # 清理
    db_session.execute(text("TRUNCATE customers CASCADE"))
    db_session.commit()


# ============================================================
# 数据可见性测试（customers:view_all 权限）
# 服务端强制：无 customers:view_all 的用户仅能看到自己负责的客户
# ============================================================


@pytest.mark.asyncio
async def test_list_customers_mine_scope_only(test_client, db_session):
    """无 customers:view_all 的用户仅能看到自己负责（运营经理/销售经理）的客户

    场景：受限用户 A 拥有 customers:view 但无 customers:view_all；
    客户 1 的 manager_id=A，客户 2 的 manager_id=其他用户 B。
    断言：列表只包含客户 1；访问客户 2 详情返回 403；访问客户 1 详情成功。
    """
    from app.cache import permissions as perm_module

    # 创建受限用户 A
    username_a = "scope_user_a"
    password = "test123456"
    db_session.execute(
        text("DELETE FROM users WHERE username = :username"),
        {"username": username_a},
    )
    password_hash = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
    db_session.execute(
        text("""
        INSERT INTO users (username, password_hash, email, is_active, created_at)
        VALUES (:username, :password_hash, :email, :is_active, NOW())
        """),
        {
            "username": username_a,
            "password_hash": password_hash,
            "email": "scopea@example.com",
            "is_active": True,
        },
    )
    db_session.commit()
    uid_a = db_session.execute(
        text("SELECT id FROM users WHERE username = :username"),
        {"username": username_a},
    ).scalar_one()

    # 创建另一用户 B（作为「其他经理」）
    username_b = "scope_user_b"
    db_session.execute(
        text("DELETE FROM users WHERE username = :username"),
        {"username": username_b},
    )
    db_session.execute(
        text("""
        INSERT INTO users (username, password_hash, email, is_active, created_at)
        VALUES (:username, :password_hash, :email, :is_active, NOW())
        """),
        {
            "username": username_b,
            "password_hash": password_hash,
            "email": "scopeb@example.com",
            "is_active": True,
        },
    )
    db_session.commit()
    uid_b = db_session.execute(
        text("SELECT id FROM users WHERE username = :username"),
        {"username": username_b},
    ).scalar_one()

    # 创建两个客户：客户 1 归 A，客户 2 归 B
    db_session.execute(text("TRUNCATE customers CASCADE"))
    db_session.execute(
        text("""
        INSERT INTO customers (company_id, name, account_type, settlement_type,
            is_key_customer, email, manager_id, created_at)
        VALUES (:company_id, :name, '正式账号', 'prepaid', false, :email, :manager_id, NOW())
        """),
        {
            "company_id": 9001,
            "name": "A负责的客户",
            "email": "a@example.com",
            "manager_id": uid_a,
        },
    )
    db_session.execute(
        text("""
        INSERT INTO customers (company_id, name, account_type, settlement_type,
            is_key_customer, email, manager_id, created_at)
        VALUES (:company_id, :name, '正式账号', 'prepaid', false, :email, :manager_id, NOW())
        """),
        {
            "company_id": 9002,
            "name": "B负责的客户",
            "email": "b@example.com",
            "manager_id": uid_b,
        },
    )
    db_session.commit()
    cust_a_id = db_session.execute(
        text("SELECT id FROM customers WHERE company_id = 9001")
    ).scalar_one()
    cust_b_id = db_session.execute(
        text("SELECT id FROM customers WHERE company_id = 9002")
    ).scalar_one()

    try:
        # 登录受限用户 A
        login_request, login_response = await test_client.post(
            "/api/v1/auth/login",
            json={"username": username_a, "password": password},
        )
        assert login_response.status == 200
        token = login_response.json["data"]["access_token"]

        # patch 权限缓存：A 仅有 customers:view（无 customers:view_all）
        original_get = perm_module.permission_cache.get_permissions
        perm_module.permission_cache.get_permissions = AsyncMock(return_value={"customers:view"})

        try:
            # 列表：应只包含 A 负责的客户
            request, response = await test_client.get(
                "/api/v1/customers",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert response.status == 200
            ids = [item["id"] for item in response.json["data"]["list"]]
            assert cust_a_id in ids
            assert cust_b_id not in ids

            # 详情：A 不能查看 B 负责的客户 → 403
            request, response = await test_client.get(
                f"/api/v1/customers/{cust_b_id}",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert response.status == 403

            # 详情：A 可查看自己负责的客户 → 200
            request, response = await test_client.get(
                f"/api/v1/customers/{cust_a_id}",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert response.status == 200
        finally:
            perm_module.permission_cache.get_permissions = original_get
    finally:
        db_session.execute(text("TRUNCATE customers CASCADE"))
        db_session.execute(
            text("DELETE FROM users WHERE username IN (:a, :b)"),
            {"a": username_a, "b": username_b},
        )
        db_session.commit()


@pytest.mark.asyncio
async def test_role_view_all_permission_assignment_flow(test_client, db_session, auth_token):
    """端到端：给角色配置 customers:view_all 前后，用户可见客户范围变化

    场景：
    - 创建角色 R（仅 customers:view，无 customers:view_all），创建用户 U 关联角色 R
    - 客户 1 的 manager_id=U，客户 2 的 manager_id=另一用户 B
    - patch 权限缓存为 None（强制走数据库 get_user_permissions 真实链路）
    - 阶段 1：U 调用 /customers 仅见客户 1（无 view_all → 服务端强制 mine）
    - 阶段 2：admin 调用 POST /roles/{R}/permissions 给角色 R 分配 customers:view_all
    - 阶段 3：U 再次调用 /customers 可见客户 1+2（view_all → 全部）
    """
    from unittest.mock import AsyncMock

    from app.cache import permissions as perm_module

    # 创建用户 U 与用户 B
    username_u = "role_view_all_user"
    username_b = "role_view_all_other"
    password = "test123456"
    password_hash = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()

    db_session.execute(
        text("DELETE FROM users WHERE username IN (:u, :b)"),
        {"u": username_u, "b": username_b},
    )
    db_session.execute(
        text("DELETE FROM roles WHERE name = :r"),
        {"r": "view_all_测试角色"},
    )
    db_session.execute(
        text("""
        INSERT INTO users (username, password_hash, email, is_active, created_at)
        VALUES (:username, :password_hash, :email, :is_active, NOW())
        """),
        {
            "username": username_u,
            "password_hash": password_hash,
            "email": "rvu@example.com",
            "is_active": True,
        },
    )
    db_session.execute(
        text("""
        INSERT INTO users (username, password_hash, email, is_active, created_at)
        VALUES (:username, :password_hash, :email, :is_active, NOW())
        """),
        {
            "username": username_b,
            "password_hash": password_hash,
            "email": "rvb@example.com",
            "is_active": True,
        },
    )
    # 创建角色 R（仅 customers:view）
    db_session.execute(
        text("""
        INSERT INTO roles (name, description, created_at)
        VALUES (:name, :description, NOW())
        """),
        {"name": "view_all_测试角色", "description": "端到端测试角色"},
    )
    db_session.commit()

    uid_u = db_session.execute(
        text("SELECT id FROM users WHERE username = :username"),
        {"username": username_u},
    ).scalar_one()
    uid_b = db_session.execute(
        text("SELECT id FROM users WHERE username = :username"),
        {"username": username_b},
    ).scalar_one()
    role_id = db_session.execute(
        text("SELECT id FROM roles WHERE name = :name"),
        {"name": "view_all_测试角色"},
    ).scalar_one()

    # 关联角色 R 与用户 U；给角色 R 授 customers:view
    db_session.execute(
        text("INSERT INTO user_roles (user_id, role_id) VALUES (:uid, :rid)"),
        {"uid": uid_u, "rid": role_id},
    )
    perm_view = db_session.execute(
        text("SELECT id FROM permissions WHERE code = :code"),
        {"code": "customers:view"},
    ).scalar_one()
    db_session.execute(
        text("INSERT INTO role_permissions (role_id, permission_id) VALUES (:rid, :pid)"),
        {"rid": role_id, "pid": perm_view},
    )
    # 创建两个客户
    db_session.execute(text("TRUNCATE customers CASCADE"))
    db_session.execute(
        text("""
        INSERT INTO customers (company_id, name, account_type, settlement_type,
            is_key_customer, is_disabled, email, manager_id, created_at)
        VALUES (:company_id, :name, '正式账号', 'prepaid', false, false, :email, :manager_id, NOW())
        """),
        {
            "company_id": 9201,
            "name": "配置前A客户",
            "email": "cfg_a@example.com",
            "manager_id": uid_u,
        },
    )
    db_session.execute(
        text("""
        INSERT INTO customers (company_id, name, account_type, settlement_type,
            is_key_customer, is_disabled, email, manager_id, created_at)
        VALUES (:company_id, :name, '正式账号', 'prepaid', false, false, :email, :manager_id, NOW())
        """),
        {
            "company_id": 9202,
            "name": "配置后他人客户",
            "email": "cfg_b@example.com",
            "manager_id": uid_b,
        },
    )
    db_session.commit()

    # 查询客户 ID
    cust_u_id = db_session.execute(
        text("SELECT id FROM customers WHERE company_id = 9201")
    ).scalar_one()
    cust_b_id = db_session.execute(
        text("SELECT id FROM customers WHERE company_id = 9202")
    ).scalar_one()

    # 权限缓存强制 None：走真实数据库 get_user_permissions 链路
    original_get = perm_module.permission_cache.get_permissions
    perm_module.permission_cache.get_permissions = AsyncMock(return_value=None)

    try:
        # U 登录
        login_request, login_response = await test_client.post(
            "/api/v1/auth/login",
            json={"username": username_u, "password": password},
        )
        assert login_response.status == 200
        token_u = login_response.json["data"]["access_token"]
        headers_u = {"Authorization": f"Bearer {token_u}"}
        headers_admin = {"Authorization": f"Bearer {auth_token}"}

        # 阶段 1：无 view_all → 仅见客户 1
        request, response = await test_client.get("/api/v1/customers", headers=headers_u)
        assert response.status == 200
        ids = [item["id"] for item in response.json["data"]["list"]]
        assert cust_u_id in ids
        assert cust_b_id not in ids, "无 view_all 时不应看到他人负责的客户"

        # 阶段 2：admin 给角色 R 分配 customers:view_all
        perm_view_all = db_session.execute(
            text("SELECT id FROM permissions WHERE code = :code"),
            {"code": "customers:view_all"},
        ).scalar_one()
        request, response = await test_client.post(
            f"/api/v1/roles/{role_id}/permissions",
            json={"permission_ids": [perm_view, perm_view_all]},
            headers=headers_admin,
        )
        assert response.status == 200
        assert response.json["code"] == 0

        # 阶段 3：重新查询（权限缓存已失效为 None，走数据库）→ 可见全部
        request, response = await test_client.get("/api/v1/customers", headers=headers_u)
        assert response.status == 200
        ids = [item["id"] for item in response.json["data"]["list"]]
        assert cust_u_id in ids
        assert cust_b_id in ids, "配置 customers:view_all 后应能看到全部客户"
    finally:
        perm_module.permission_cache.get_permissions = original_get
        db_session.execute(text("TRUNCATE customers CASCADE"))
        db_session.execute(
            text("DELETE FROM users WHERE username IN (:u, :b)"),
            {"u": username_u, "b": username_b},
        )
        db_session.execute(text("DELETE FROM roles WHERE name = :r"), {"r": "view_all_测试角色"})
        db_session.commit()


@pytest.mark.asyncio
async def test_kpi_stats_mine_scope_only(test_client, db_session, auth_token):
    """无 customers:view_all 的用户，客户总数/重点客户/待完善画像仅统计自己负责的客户

    场景：受限用户 A（无 customers:view_all），客户 1 归 A（重点客户、无画像=待完善），
    客户 2 归 B（重点客户、有完整画像）。
    断言：A 视角 KPI = {total:1, key_customers:1, incomplete_profile:1}；
    admin（含 view_all）视角 = {total:2, key_customers:2, incomplete_profile:1}。
    """
    from app.cache import permissions as perm_module

    # 创建受限用户 A 与用户 B
    username_a = "kpi_scope_user_a"
    username_b = "kpi_scope_user_b"
    password = "test123456"
    for uname in (username_a, username_b):
        db_session.execute(text("DELETE FROM users WHERE username = :u"), {"u": uname})
        db_session.execute(
            text("""
            INSERT INTO users (username, password_hash, email, is_active, created_at)
            VALUES (:username, :password_hash, :email, :is_active, NOW())
            """),
            {
                "username": uname,
                "password_hash": bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode(),
                "email": f"{uname}@example.com",
                "is_active": True,
            },
        )
    db_session.commit()
    uid_a = db_session.execute(
        text("SELECT id FROM users WHERE username = :u"), {"u": username_a}
    ).scalar_one()
    uid_b = db_session.execute(
        text("SELECT id FROM users WHERE username = :u"), {"u": username_b}
    ).scalar_one()

    # 两个客户：客户 1 归 A（重点、无画像），客户 2 归 B（重点、画像完善）
    db_session.execute(text("TRUNCATE customers CASCADE"))
    db_session.execute(
        text("""
        INSERT INTO customers (company_id, name, account_type, settlement_type,
            is_key_customer, email, manager_id, is_disabled, created_at)
        VALUES (:company_id, :name, '正式账号', 'prepaid', true, :email, :manager_id, false, NOW())
        """),
        {
            "company_id": 9101,
            "name": "KPI客户1归A",
            "email": "kpi1@example.com",
            "manager_id": uid_a,
        },
    )
    db_session.execute(
        text("""
        INSERT INTO customers (company_id, name, account_type, settlement_type,
            is_key_customer, email, manager_id, is_disabled, created_at)
        VALUES (:company_id, :name, '正式账号', 'prepaid', true, :email, :manager_id, false, NOW())
        """),
        {
            "company_id": 9102,
            "name": "KPI客户2归B",
            "email": "kpi2@example.com",
            "manager_id": uid_b,
        },
    )
    db_session.commit()
    cust2_id = db_session.execute(
        text("SELECT id FROM customers WHERE company_id = 9102")
    ).scalar_one()

    # 客户 2 的画像完善（客户 1 无画像 → 待完善）
    db_session.execute(
        text("""
        INSERT INTO customer_profiles (customer_id, scale_level, consume_level)
        VALUES (:customer_id, '大型', 'C1')
        """),
        {"customer_id": cust2_id},
    )
    db_session.commit()

    try:
        # 登录受限用户 A
        login_request, login_response = await test_client.post(
            "/api/v1/auth/login",
            json={"username": username_a, "password": password},
        )
        assert login_response.status == 200
        token_a = login_response.json["data"]["access_token"]

        # patch 权限缓存：A 仅有 customers:view（无 customers:view_all）
        original_get = perm_module.permission_cache.get_permissions
        perm_module.permission_cache.get_permissions = AsyncMock(return_value={"customers:view"})

        try:
            # A 视角：KPI 仅统计自己负责的客户 1
            request, response = await test_client.get(
                "/api/v1/customers/kpi-stats?force_refresh=true",
                headers={"Authorization": f"Bearer {token_a}"},
            )
            assert response.status == 200
            data_a = response.json["data"]
            assert data_a["total"] == 1, f"A 客户总数应=1，实际={data_a['total']}"
            assert data_a["key_customers"] == 1, f"A 重点客户应=1，实际={data_a['key_customers']}"
            assert data_a["incomplete_profile"] == 1, (
                f"A 待完善画像应=1，实际={data_a['incomplete_profile']}"
            )
            assert data_a["my_customers"] == 1

            # 受限用户 + mine=true：三个卡片与 my_customers 均按归属统计
            request, response = await test_client.get(
                "/api/v1/customers/kpi-stats?force_refresh=true&mine=true",
                headers={"Authorization": f"Bearer {token_a}"},
            )
            assert response.status == 200
            data_a_mine = response.json["data"]
            assert data_a_mine["total"] == 1, (
                f"A+mine=true 客户总数应=1，实际={data_a_mine['total']}"
            )
            assert data_a_mine["my_customers"] == 1
        finally:
            perm_module.permission_cache.get_permissions = original_get

        # admin（含 view_all）视角：全量统计（权限缓存已恢复，不受 patch 影响）
        request, response = await test_client.get(
            "/api/v1/customers/kpi-stats?force_refresh=true",
            headers={"Authorization": f"Bearer {auth_token}"},
        )
        assert response.status == 200
        data_admin = response.json["data"]
        assert data_admin["total"] == 2, f"admin 客户总数应=2，实际={data_admin['total']}"
        assert data_admin["key_customers"] == 2, (
            f"admin 重点客户应=2，实际={data_admin['key_customers']}"
        )
        assert data_admin["incomplete_profile"] == 1, (
            f"admin 待完善画像应=1，实际={data_admin['incomplete_profile']}"
        )

        # 回归：前端始终传 mine=true，admin（有 view_all）的全量卡片必须不受影响
        # （此前 mine=true 会把 total/key/incomplete 误过滤为 admin 名下客户数）
        request, response = await test_client.get(
            "/api/v1/customers/kpi-stats?force_refresh=true&mine=true",
            headers={"Authorization": f"Bearer {auth_token}"},
        )
        assert response.status == 200
        data_admin_mine = response.json["data"]
        assert data_admin_mine["total"] == 2, (
            f"admin+mine=true 客户总数应=2，实际={data_admin_mine['total']}"
        )
        assert data_admin_mine["key_customers"] == 2, (
            f"admin+mine=true 重点客户应=2，实际={data_admin_mine['key_customers']}"
        )
        assert data_admin_mine["incomplete_profile"] == 1, (
            f"admin+mine=true 待完善画像应=1，实际={data_admin_mine['incomplete_profile']}"
        )
        # my_customers 卡片语义保留：mine=true 时统计 admin 名下客户（无 → 0）
        assert data_admin_mine["my_customers"] == 0
    finally:
        db_session.execute(text("TRUNCATE customers CASCADE"))
        db_session.execute(
            text("DELETE FROM users WHERE username IN (:a, :b)"),
            {"a": username_a, "b": username_b},
        )
        db_session.commit()


class TestImportManagerColumns:
    """测试导入运营经理/销售经理（中文姓名 → user_id）"""

    @pytest.mark.asyncio
    async def test_import_with_manager_names(self, test_client, auth_headers, db_session):
        """中文姓名正确解析为 manager_id / sales_manager_id 落库"""
        from openpyxl import Workbook

        db_session.execute(
            text(
                "INSERT INTO industry_types (name, sort_order, created_at) "
                "VALUES ('经理测试行业', 3, NOW()) ON CONFLICT (name) DO NOTHING"
            )
        )
        db_session.execute(
            text(
                "INSERT INTO users (username, real_name, password_hash, is_active, created_at) "
                "VALUES ('op_manager', '运营甲', 'x', TRUE, NOW()), "
                "('sales_manager', '销售乙', 'x', TRUE, NOW()) "
                "ON CONFLICT (username) DO UPDATE SET real_name = EXCLUDED.real_name, is_active = TRUE"
            )
        )
        db_session.commit()

        wb = Workbook()
        ws = wb.active
        ws.append(["company_id", "name", "manager", "sales_manager", "industry"])
        ws.append([1001001, "经理映射公司", "运营甲", "销售乙", "经理测试行业"])
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)

        try:
            request, response = await test_client.post(
                "/api/v1/customers/import",
                headers=auth_headers,
                files={
                    "file": (
                        "managers.xlsx",
                        output.getvalue(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
            )
            assert response.status == 200
            data = response.json["data"]
            assert data["errors"] == [], f"导入不应有错误: {data['errors']}"
            assert data["success_count"] == 1

            # 落库校验：中文姓名 → user_id
            row = db_session.execute(
                text(
                    "SELECT c.manager_id, c.sales_manager_id, "
                    "um.real_name AS manager_name, us.real_name AS sales_name "
                    "FROM customers c "
                    "LEFT JOIN users um ON um.id = c.manager_id "
                    "LEFT JOIN users us ON us.id = c.sales_manager_id "
                    "WHERE c.company_id = 1001001"
                )
            ).first()
            assert row is not None
            assert row[0] is not None, "manager_id 未落库"
            assert row[1] is not None, "sales_manager_id 未落库"
            assert row[2] == "运营甲"
            assert row[3] == "销售乙"
        finally:
            db_session.execute(
                text("DELETE FROM customers WHERE company_id = :cid"), {"cid": 1001001}
            )
            db_session.execute(text("DELETE FROM industry_types WHERE name = '经理测试行业'"))
            db_session.execute(
                text("DELETE FROM users WHERE username IN ('op_manager', 'sales_manager')")
            )
            db_session.commit()

    @pytest.mark.asyncio
    async def test_import_unknown_manager_reports_row_error(
        self, test_client, auth_headers, db_session
    ):
        """经理姓名不存在时行级报错（含行号），但不影响其它行入库"""
        from openpyxl import Workbook

        db_session.execute(
            text(
                "INSERT INTO industry_types (name, sort_order, created_at) "
                "VALUES ('经理测试行业2', 4, NOW()) ON CONFLICT (name) DO NOTHING"
            )
        )
        db_session.commit()

        wb = Workbook()
        ws = wb.active
        ws.append(["company_id", "name", "manager", "sales_manager", "industry"])
        ws.append([1001002, "好行", "", "", "经理测试行业2"])
        ws.append([1001003, "坏行", "不存在的经理", "不存在的销售", "经理测试行业2"])
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)

        try:
            request, response = await test_client.post(
                "/api/v1/customers/import",
                headers=auth_headers,
                files={
                    "file": (
                        "managers_err.xlsx",
                        output.getvalue(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
            )
            assert response.status == 200
            data = response.json["data"]
            # 好行入库、坏行被拒：行级错误含行号（第 2 行数据 = Excel 行 3，
            # 本文件无中文说明行，第 1 行表头、第 2 行起为数据）
            assert data["success_count"] == 1
            assert data["error_count"] == 2
            err_text = "\n".join(data["errors"])
            assert "行3" in err_text, f"错误应含行号: {err_text}"
            assert "运营经理" in err_text
            assert "销售经理" in err_text
        finally:
            db_session.execute(text("DELETE FROM customers WHERE company_id IN (1001002, 1001003)"))
            db_session.execute(text("DELETE FROM industry_types WHERE name = '经理测试行业2'"))
            db_session.commit()

    @pytest.mark.asyncio
    async def test_import_ambiguous_manager_name_reports_row_error(
        self, test_client, auth_headers, db_session
    ):
        """real_name 重名（多个启用用户同名）时行级报错，引导改用用户名

        回归：Bug fix——User.real_name 无唯一约束，重名时按姓名静默绑定
        会错配到任意同名人（manager_id 驱动数据可见性，错配影响归属）。
        """
        from openpyxl import Workbook

        db_session.execute(
            text(
                "INSERT INTO industry_types (name, sort_order, created_at) "
                "VALUES ('经理测试行业3', 5, NOW()) ON CONFLICT (name) DO NOTHING"
            )
        )
        db_session.execute(
            text(
                "INSERT INTO users (username, real_name, password_hash, is_active, created_at) "
                "VALUES ('op_dup_1', '张重名', 'x', TRUE, NOW()), "
                "('op_dup_2', '张重名', 'x', TRUE, NOW()) "
                "ON CONFLICT (username) DO UPDATE SET real_name = EXCLUDED.real_name, is_active = TRUE"
            )
        )
        db_session.commit()

        wb = Workbook()
        ws = wb.active
        ws.append(["company_id", "name", "manager", "industry"])
        ws.append([1001004, "重名行", "张重名", "经理测试行业3"])
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)

        try:
            request, response = await test_client.post(
                "/api/v1/customers/import",
                headers=auth_headers,
                files={
                    "file": (
                        "managers_dup.xlsx",
                        output.getvalue(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
            )
            assert response.status == 200
            data = response.json["data"]
            assert data["success_count"] == 0
            assert data["error_count"] == 1
            err_text = "\n".join(data["errors"])
            assert "行2" in err_text, f"错误应含行号: {err_text}"
            assert "对应多个启用用户" in err_text
            assert "改用用户名" in err_text
        finally:
            db_session.execute(text("DELETE FROM customers WHERE company_id IN (1001004)"))
            db_session.execute(text("DELETE FROM industry_types WHERE name = '经理测试行业3'"))
            db_session.execute(text("DELETE FROM users WHERE username IN ('op_dup_1', 'op_dup_2')"))
            db_session.commit()


class TestImportDryRun:
    """测试导入预检查（dry_run=true，不落库）"""

    @pytest.mark.asyncio
    async def test_dry_run_does_not_persist(self, test_client, auth_headers, db_session):
        """预检查返回可入库数/错误，但不写库"""
        from openpyxl import Workbook

        db_session.execute(
            text(
                "INSERT INTO industry_types (name, sort_order, created_at) "
                "VALUES ('预检行业', 5, NOW()) ON CONFLICT (name) DO NOTHING"
            )
        )
        db_session.commit()

        wb = Workbook()
        ws = wb.active
        ws.append(["company_id", "name", "industry"])
        ws.append([1002001, "预检好行", "预检行业"])
        ws.append([1002002, "预检坏行", "不存在的行业"])
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)

        try:
            request, response = await test_client.post(
                "/api/v1/customers/import?dry_run=true",
                headers=auth_headers,
                files={
                    "file": (
                        "dry_run.xlsx",
                        output.getvalue(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
            )
            assert response.status == 200
            data = response.json["data"]
            assert data["dry_run"] is True
            assert data["success_count"] == 1
            assert data["error_count"] == 1
            assert "行3" in data["errors"][0]  # 第 2 行数据 = Excel 行 3
            assert "不存在" in data["errors"][0]

            # 未落库
            count = db_session.execute(
                text("SELECT count(*) FROM customers WHERE company_id IN (1002001, 1002002)")
            ).scalar()
            assert count == 0, "dry_run 不应写库"

            # 同文件不带 dry_run → 真正入库
            request, response = await test_client.post(
                "/api/v1/customers/import",
                headers=auth_headers,
                files={
                    "file": (
                        "dry_run.xlsx",
                        output.getvalue(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
            )
            assert response.status == 200
            data = response.json["data"]
            assert data.get("dry_run") is not True
            assert data["success_count"] == 1
            count = db_session.execute(
                text("SELECT count(*) FROM customers WHERE company_id IN (1002001, 1002002)")
            ).scalar()
            assert count == 1
        finally:
            db_session.execute(text("DELETE FROM customers WHERE company_id IN (1002001, 1002002)"))
            db_session.execute(text("DELETE FROM industry_types WHERE name = '预检行业'"))
            db_session.commit()


class TestExportManagerColumns:
    """测试导出运营经理/销售经理中文姓名（user_id → 姓名，可回灌）"""

    @pytest.mark.asyncio
    async def test_export_contains_manager_names(self, test_client, auth_headers, db_session):
        """导出列含 manager/sales_manager 中文姓名"""
        from openpyxl import load_workbook

        db_session.execute(
            text(
                "INSERT INTO industry_types (name, sort_order, created_at) "
                "VALUES ('导出经理行业', 6, NOW()) ON CONFLICT (name) DO NOTHING"
            )
        )
        db_session.execute(
            text(
                "INSERT INTO users (username, real_name, password_hash, is_active, created_at) "
                "VALUES ('exp_op', '导出运营', 'x', TRUE, NOW()), "
                "('exp_sales', '导出销售', 'x', TRUE, NOW()) "
                "ON CONFLICT (username) DO UPDATE SET real_name = EXCLUDED.real_name, is_active = TRUE"
            )
        )
        db_session.commit()

        # 直接造客户 + 经理引用（走 SQL，避免权限/序列号副作用）
        db_session.execute(
            text(
                "INSERT INTO customers "
                "(company_id, name, manager_id, sales_manager_id, created_at, updated_at) "
                "SELECT 1003001, '导出经理公司', u1.id, u2.id, NOW(), NOW() "
                "FROM users u1, users u2 "
                "WHERE u1.username = 'exp_op' AND u2.username = 'exp_sales'"
            )
        )
        db_session.commit()

        try:
            request, response = await test_client.get(
                "/api/v1/customers/export?keyword=1003001",
                headers=auth_headers,
            )
            assert response.status == 200

            wb = load_workbook(io.BytesIO(response.body))
            ws = wb.active
            headers = [cell.value for cell in ws[1]]
            assert "manager" in headers
            assert "sales_manager" in headers

            # 数据行（表头后第一行）
            data_row = [cell.value for cell in ws[2]]
            manager_idx = headers.index("manager")
            sales_idx = headers.index("sales_manager")
            assert data_row[manager_idx] == "导出运营"
            assert data_row[sales_idx] == "导出销售"
        finally:
            db_session.execute(text("DELETE FROM customers WHERE company_id = 1003001"))
            db_session.execute(text("DELETE FROM industry_types WHERE name = '导出经理行业'"))
            db_session.execute(text("DELETE FROM users WHERE username IN ('exp_op', 'exp_sales')"))
            db_session.commit()


class TestImportBlankEnumAsUnfilled:
    """测试空白枚举单元格按未填写处理（Bug fix：空白字符串被误报无效值）"""

    @pytest.mark.asyncio
    async def test_blank_settlement_type_defaults_to_prepaid(
        self, test_client, auth_headers, db_session
    ):
        """settlement_type 为空白字符串 → 落库 prepaid 而非行级报错"""
        from openpyxl import Workbook

        db_session.execute(
            text(
                "INSERT INTO industry_types (name, sort_order, created_at) "
                "VALUES ('空白枚举行业', 6, NOW()) ON CONFLICT (name) DO NOTHING"
            )
        )
        db_session.commit()

        wb = Workbook()
        ws = wb.active
        ws.append(["company_id", "name", "settlement_type", "industry"])
        ws.append([1001005, "空白结算行", "   ", "空白枚举行业"])
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)

        try:
            request, response = await test_client.post(
                "/api/v1/customers/import",
                headers=auth_headers,
                files={
                    "file": (
                        "blank_enum.xlsx",
                        output.getvalue(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
            )
            assert response.status == 200
            data = response.json["data"]
            assert data["success_count"] == 1, f"空白枚举不应报错: {data['errors']}"
            assert data["error_count"] == 0

            row = db_session.execute(
                text("SELECT settlement_type FROM customers WHERE company_id = 1001005")
            ).first()
            assert row is not None
            assert row[0] == "prepaid"
        finally:
            db_session.execute(text("DELETE FROM customers WHERE company_id IN (1001005)"))
            db_session.execute(text("DELETE FROM industry_types WHERE name = '空白枚举行业'"))
            db_session.commit()


@pytest.mark.asyncio
async def test_update_customer_settlement_account_roundtrip(
    test_client, auth_headers, customer_data, db_session
):
    """测试更新客户 - 结算账户字段往返（API 写入 + GET 返回 id/name）"""
    from sqlalchemy import text

    customer_id = customer_data["customer_id"]

    # 创建第二个客户作为结算账户
    db_session.execute(
        text("""
        INSERT INTO customers (company_id, name, account_type, settlement_cycle,
                               settlement_type, created_at, updated_at)
        VALUES (:cid, :name, 'enterprise', 'monthly', 'prepaid', NOW(), NOW())
        """),
        {"cid": customer_id + 500000, "name": "结算账户客户"},
    )
    db_session.commit()
    account_id = db_session.execute(
        text("SELECT id FROM customers WHERE company_id = :cid"),
        {"cid": customer_id + 500000},
    ).scalar()

    request, response = await test_client.put(
        f"/api/v1/customers/{customer_id}",
        headers=auth_headers,
        json={"settlement_account_id": account_id},
    )
    assert response.status == 200

    request, response = await test_client.get(
        f"/api/v1/customers/{customer_id}",
        headers=auth_headers,
    )
    assert response.status == 200
    data = response.json["data"]
    assert data["settlement_account_id"] == account_id
    assert data["settlement_account_name"] == "结算账户客户"

    # 清理
    db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": account_id})
    db_session.commit()


@pytest.mark.asyncio
async def test_export_customers_contains_settlement_account_column(
    test_client, auth_headers, db_session
):
    """客户导出必须含 settlement_account_id 列，且值为结算账户客户的 company_id

    回归防护 —— 导出 26 列里完全没有「结算账户」列，导致该配置在文件链路中
    静默丢失：导出→回灌后所有客户退回「用自身余额」，用户无从察觉。
    """
    from openpyxl import load_workbook

    main_cid = 1000080
    account_cid = 1000081
    for stmt in (
        "DELETE FROM customers WHERE company_id IN (:a, :b)",
        "DELETE FROM customers WHERE company_id = :imp",
    ):
        db_session.execute(text(stmt), {"a": main_cid, "b": account_cid, "imp": 1000082})
    db_session.commit()

    # 结算账户客户 + 引用它的主客户
    db_session.execute(
        text(
            "INSERT INTO customers (company_id, name, account_type, settlement_cycle, "
            "settlement_type, created_at, updated_at) "
            "VALUES (:cid, '导出结算账户客户', 'enterprise', 'monthly', 'prepaid', NOW(), NOW())"
        ),
        {"cid": account_cid},
    )
    db_session.commit()
    account_pk = db_session.execute(
        text("SELECT id FROM customers WHERE company_id = :cid"), {"cid": account_cid}
    ).scalar()
    db_session.execute(
        text(
            "INSERT INTO customers (company_id, name, account_type, settlement_cycle, "
            "settlement_type, settlement_account_id, created_at, updated_at) "
            "VALUES (:cid, '导出主客户', 'enterprise', 'monthly', 'prepaid', :acc, NOW(), NOW())"
        ),
        {"cid": main_cid, "acc": account_pk},
    )
    db_session.commit()

    try:
        _request, response = await test_client.get(
            "/api/v1/customers/export",
            params={"keyword": "导出"},
            headers=auth_headers,
        )
        assert response.status == 200

        ws = load_workbook(io.BytesIO(response.body)).active
        columns = [cell.value for cell in ws[1]]
        assert "settlement_account_id" in columns, f"导出缺 settlement_account_id 列：{columns}"

        col_idx = columns.index("settlement_account_id") + 1
        values = {}
        for row in ws.iter_rows(min_row=2, values_only=True):
            if row[0] is not None:
                values[row[0]] = row[col_idx - 1]
        # 主客户输出结算账户的 company_id（用户可读主键），未配置的客户为空
        assert values.get(main_cid) == account_cid, values
        assert values.get(account_cid) is None, values
    finally:
        db_session.execute(
            text("DELETE FROM customers WHERE company_id IN (:a, :b, :c)"),
            {"a": main_cid, "b": account_cid, "c": 1000082},
        )
        db_session.commit()


@pytest.mark.asyncio
async def test_import_customers_settlement_account_roundtrip(test_client, auth_headers, db_session):
    """客户导入支持 settlement_account_id：company_id → customer.id 解析落库

    回归防护 —— 批量导入此前不读写该字段（PRD 明确「导入不支持」），而导出已
    输出该列，回灌即静默丢配置。解析语义与 update_customer 一致：自引用拒绝、
    目标必须存在，填错整行剔除而非静默留空。
    """
    from openpyxl import Workbook

    main_cid = 1000082
    account_cid = 1000083
    db_session.execute(
        text("DELETE FROM customers WHERE company_id IN (:a, :b)"),
        {"a": main_cid, "b": account_cid},
    )
    db_session.execute(
        text(
            "INSERT INTO customers (company_id, name, account_type, settlement_cycle, "
            "settlement_type, created_at, updated_at) "
            "VALUES (:cid, '导入结算账户客户', 'enterprise', 'monthly', 'prepaid', NOW(), NOW())"
        ),
        {"cid": account_cid},
    )
    db_session.commit()

    headers = [
        "company_id",
        "name",
        "account_type",
        "settlement_type",
        "settlement_cycle",
        "settlement_account_id",
    ]
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    ws.append(["必填", "必填", "可选", "可选", "可选", "可选：结算账户客户编号"])
    # 正常行：结算账户指向已存在客户
    ws.append([main_cid, "导入主客户", "正式账号", "预付费", "月结", account_cid])
    # 自引用行：结算账户 = 自身 → 整行剔除
    ws.append([1000084, "自引用客户", "正式账号", "预付费", "月结", 1000084])
    # 不存在行：结算账户编号不存在 → 整行剔除
    ws.append([1000085, "悬空客户", "正式账号", "预付费", "月结", 999999999])
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    try:
        request, response = await test_client.post(
            "/api/v1/customers/import",
            headers=auth_headers,
            files={
                "file": (
                    "settlement.xlsx",
                    output.getvalue(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert response.status == 200
        data = response.json["data"]
        assert data["success_count"] == 1, data
        assert data["error_count"] == 2, data
        assert any("不能为客户自身" in e for e in data["errors"]), data["errors"]
        assert any("结算账户客户编号 999999999 不存在" in e for e in data["errors"]), data["errors"]

        account_pk = db_session.execute(
            text("SELECT id FROM customers WHERE company_id = :cid"), {"cid": account_cid}
        ).scalar()
        stored = db_session.execute(
            text("SELECT settlement_account_id FROM customers WHERE company_id = :cid"),
            {"cid": main_cid},
        ).scalar()
        assert stored == account_pk, f"结算账户未正确落库：{stored} != {account_pk}"

        # 被剔除的两行不得落库
        for cid in (1000084, 1000085):
            assert (
                db_session.execute(
                    text("SELECT COUNT(*) FROM customers WHERE company_id = :cid"), {"cid": cid}
                ).scalar()
                == 0
            )
    finally:
        db_session.execute(
            text("DELETE FROM customers WHERE company_id IN (:a, :b, :c, :d)"),
            {"a": main_cid, "b": account_cid, "c": 1000084, "d": 1000085},
        )
        db_session.commit()


@pytest.mark.asyncio
async def test_import_customers_settlement_account_float_column(
    test_client, auth_headers, db_session
):
    """settlement_account_id 列含空单元格时 pandas 提升为 float64 的解析回归

    真实导出/备份文件中该列既有整数又有空单元格，pandas 读 Excel 后整列提升为
    float64（547 → 547.0）。旧实现 `int(str(547.0))` 抛 ValueError，导致所有
    填了合法整数的行被误报「不是有效整数」并整行剔除。修复后 float 分支直接
    `int(raw)`；非整小数（如 547.9）仍按原语义拒绝。
    """
    import pandas as pd
    from openpyxl import Workbook

    main_cid = 1000082
    account_cid = 1000083
    filler_cids = list(range(1000084, 1000104))  # 20 行空结算账户，强制整列 float64
    decimal_cid = 1000104

    db_session.execute(
        text("DELETE FROM customers WHERE company_id BETWEEN :a AND :b"),
        {"a": main_cid, "b": decimal_cid},
    )
    db_session.execute(
        text(
            "INSERT INTO customers (company_id, name, account_type, settlement_cycle, "
            "settlement_type, created_at, updated_at) "
            "VALUES (:cid, '浮动列结算账户客户', 'enterprise', 'monthly', 'prepaid', NOW(), NOW())"
        ),
        {"cid": account_cid},
    )
    db_session.commit()

    headers = [
        "company_id",
        "name",
        "account_type",
        "settlement_type",
        "settlement_cycle",
        "settlement_account_id",
    ]
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    # 说明行该列必须留空：填入中文说明会把整列拖成 object dtype（数值保持 int），
    # 无法复现真实备份文件「整数 + 空单元格 → float64」的列形态
    ws.append(["必填", "必填", "可选", "可选", "可选", None])
    # 正常行：结算账户指向已存在客户
    ws.append([main_cid, "浮动列主客户", "正式账号", "预付费", "月结", account_cid])
    # 大量空单元格：使 pandas 把 settlement_account_id 整列读成 float64（真实文件形态）
    for cid in filler_cids:
        ws.append([cid, f"填充客户{cid}", "正式账号", "预付费", "月结", None])
    # 非整小数：is_integer() 守卫仍应拒绝，行为不变
    ws.append([decimal_cid, "小数客户", "正式账号", "预付费", "月结", 547.9])
    output = io.BytesIO()
    wb.save(output)
    body = output.getvalue()

    # 前提自检：该列确为 float64（空单元格 NaN + 整数混合），否则测试失去回归意义
    df = pd.read_excel(io.BytesIO(body), engine="openpyxl")
    assert df["settlement_account_id"].dtype == "float64", df["settlement_account_id"].dtype

    files = {
        "file": (
            "settlement_float.xlsx",
            body,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    }

    try:
        # 预检查：float64 列的合法整数行不得误报「不是有效整数」，且不落库
        request, response = await test_client.post(
            "/api/v1/customers/import?dry_run=true",
            headers=auth_headers,
            files=files,
        )
        assert response.status == 200
        data = response.json["data"]
        assert data["dry_run"] is True
        assert data["success_count"] == 1 + len(filler_cids), data
        assert data["errors"] == ["行24: 结算账户客户编号 '547.9' 不是有效整数"], data["errors"]
        assert (
            db_session.execute(
                text("SELECT COUNT(*) FROM customers WHERE company_id = :cid"), {"cid": main_cid}
            ).scalar()
            == 0
        )

        # 真实导入：合法整数行落库，settlement_account_id 解析为 account 客户主键
        request, response = await test_client.post(
            "/api/v1/customers/import",
            headers=auth_headers,
            files=files,
        )
        assert response.status == 200
        data = response.json["data"]
        assert data["success_count"] == 1 + len(filler_cids), data
        assert data["error_count"] == 1, data

        account_pk = db_session.execute(
            text("SELECT id FROM customers WHERE company_id = :cid"), {"cid": account_cid}
        ).scalar()
        stored = db_session.execute(
            text("SELECT settlement_account_id FROM customers WHERE company_id = :cid"),
            {"cid": main_cid},
        ).scalar()
        assert stored == account_pk, f"结算账户未正确落库：{stored} != {account_pk}"

        # 空结算账户的填充行正常落库且该列为 NULL
        assert db_session.execute(
            text(
                "SELECT COUNT(*) FROM customers WHERE company_id BETWEEN :a AND :b "
                "AND settlement_account_id IS NULL"
            ),
            {"a": filler_cids[0], "b": filler_cids[-1]},
        ).scalar() == len(filler_cids)
        # 小数行被剔除，不得落库
        assert (
            db_session.execute(
                text("SELECT COUNT(*) FROM customers WHERE company_id = :cid"),
                {"cid": decimal_cid},
            ).scalar()
            == 0
        )
    finally:
        db_session.execute(
            text("DELETE FROM customers WHERE company_id BETWEEN :a AND :b"),
            {"a": main_cid, "b": decimal_cid},
        )
        db_session.commit()


@pytest.mark.asyncio
async def test_import_customers_settlement_account_intra_batch_reference(
    test_client, auth_headers, db_session
):
    """settlement_account_id 引用本批次内（尚未落库）客户的回归测试

    全量回灌场景：用整库导出备份导入时，结算账户引用的 company_id 就在同一份
    Excel 里，DB 中尚不存在。旧实现只查 DB 已有映射，把这类合法引用误报
    「结算账户客户编号 X 不存在」并整行剔除。修复后「DB 已有 或 本批次内」
    均视为有效引用，service 层 flush 后按 company_id → customer.id 回填。
    """
    import pandas as pd
    from openpyxl import Workbook

    main_cid = 1000200
    account_cid = 1000201
    dangling_cid = 1000202
    db_session.execute(
        text("DELETE FROM customers WHERE company_id BETWEEN :a AND :b"),
        {"a": main_cid, "b": dangling_cid},
    )
    db_session.commit()

    headers = [
        "company_id",
        "name",
        "account_type",
        "settlement_type",
        "settlement_cycle",
        "settlement_account_id",
    ]
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    # 说明行该列必须留空：填入中文说明会把整列拖成 object dtype，
    # 无法复现真实备份文件「整数 + 空单元格 → float64」的列形态
    ws.append(["必填", "必填", "可选", "可选", "可选", None])
    # 前向引用：主客户行在前，其结算账户客户行在后，两者均不在 DB 中
    ws.append([main_cid, "同批次主客户", "正式账号", "预付费", "月结", account_cid])
    ws.append([account_cid, "同批次账户客户", "正式账号", "预付费", "月结", None])
    # 悬空引用：DB 与本批次均不存在 → 仍整行剔除
    ws.append([dangling_cid, "悬空引用客户", "正式账号", "预付费", "月结", 999999999])
    output = io.BytesIO()
    wb.save(output)
    body = output.getvalue()

    # 前提自检：account 行空单元格使该列提升为 float64（真实备份文件形态）
    df = pd.read_excel(io.BytesIO(body), engine="openpyxl")
    assert df["settlement_account_id"].dtype == "float64", df["settlement_account_id"].dtype

    files = {
        "file": (
            "settlement_intra_batch.xlsx",
            body,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    }

    try:
        # 预检查：同批次引用不再误报「不存在」，仅悬空行被剔除
        request, response = await test_client.post(
            "/api/v1/customers/import?dry_run=true",
            headers=auth_headers,
            files=files,
        )
        assert response.status == 200
        data = response.json["data"]
        assert data["dry_run"] is True
        assert data["success_count"] == 2, data
        assert data["error_count"] == 1, data
        assert any("结算账户客户编号 999999999 不存在" in e for e in data["errors"]), data["errors"]

        # 真实导入：同批次引用解析为账户客户的 customer.id
        request, response = await test_client.post(
            "/api/v1/customers/import",
            headers=auth_headers,
            files=files,
        )
        assert response.status == 200
        data = response.json["data"]
        assert data["success_count"] == 2, data
        assert data["error_count"] == 1, data

        account_pk = db_session.execute(
            text("SELECT id FROM customers WHERE company_id = :cid"), {"cid": account_cid}
        ).scalar()
        stored = db_session.execute(
            text("SELECT settlement_account_id FROM customers WHERE company_id = :cid"),
            {"cid": main_cid},
        ).scalar()
        assert stored == account_pk, f"同批次结算账户未解析为 customer.id：{stored} != {account_pk}"
        # 账户客户自身未配置结算账户
        assert (
            db_session.execute(
                text("SELECT settlement_account_id FROM customers WHERE company_id = :cid"),
                {"cid": account_cid},
            ).scalar()
            is None
        )
        # 悬空行被剔除，不得落库
        assert (
            db_session.execute(
                text("SELECT COUNT(*) FROM customers WHERE company_id = :cid"),
                {"cid": dangling_cid},
            ).scalar()
            == 0
        )
    finally:
        db_session.execute(
            text("DELETE FROM customers WHERE company_id BETWEEN :a AND :b"),
            {"a": main_cid, "b": dangling_cid},
        )
        db_session.commit()


@pytest.mark.asyncio
async def test_create_follow_up_persists_audit(
    test_client, db_session, auth_headers, customer_data
):
    """POST /customers/{id}/follow-up 曾必然 500

    回归点：路由先 `db.get(Customer)` + `create_audit_entry`（autobegin 已开事务），
    再 `async with db.begin(): pass` → InvalidRequestError → 前端「系统繁忙」。
    修复后必须 200，且审计条目真的落库（不是假成功）。
    """
    customer_id = customer_data["customer_id"]
    _, response = await test_client.post(
        f"/api/v1/customers/{customer_id}/follow-up",
        json={"type": "general", "note": "集成测试跟进"},
        headers=auth_headers,
    )
    assert response.status == 200, response.json
    assert response.json["data"]["customer_id"] == customer_id

    row = db_session.execute(
        text(
            """
            SELECT changes FROM audit_logs
            WHERE action = 'customer_follow_up' AND record_id = :cid
            ORDER BY id DESC LIMIT 1
            """
        ),
        {"cid": customer_id},
    ).scalar_one()
    assert row["note"] == "集成测试跟进"


# ─── 全局搜索接口 GET /customers/search ──────────────────────────


@pytest.mark.asyncio
async def test_search_customers_by_name(test_client, auth_headers, customer_data):
    """按客户名称搜索：只返回 id/name/company_id 三列"""
    from urllib.parse import quote

    _, response = await test_client.get(
        f"/api/v1/customers/search?keyword={quote('测试公司 1')}",
        headers=auth_headers,
    )

    assert response.status == 200, response.json
    items = response.json["data"]["list"]
    assert [item["name"] for item in items] == ["测试公司 1"]
    assert set(items[0].keys()) == {"id", "name", "company_id"}


@pytest.mark.asyncio
async def test_search_customers_by_company_id(test_client, auth_headers, customer_data):
    """按公司 ID 搜索"""
    _, response = await test_client.get(
        "/api/v1/customers/search?keyword=1002",
        headers=auth_headers,
    )

    assert response.status == 200
    items = response.json["data"]["list"]
    assert len(items) == 1
    assert items[0]["company_id"] == 1002
    assert items[0]["name"] == "测试公司 2"


@pytest.mark.asyncio
async def test_search_customers_limit_and_order(test_client, auth_headers, customer_data):
    """limit 生效，名称前缀命中按名称升序"""
    from urllib.parse import quote

    _, response = await test_client.get(
        f"/api/v1/customers/search?keyword={quote('测试公司')}&limit=2",
        headers=auth_headers,
    )

    assert response.status == 200
    items = response.json["data"]["list"]
    assert [item["name"] for item in items] == ["测试公司 1", "测试公司 2"]


@pytest.mark.asyncio
async def test_search_customers_empty_keyword(test_client, auth_headers, customer_data):
    """空关键词直接返回空列表"""
    _, response = await test_client.get(
        "/api/v1/customers/search?keyword=%20",
        headers=auth_headers,
    )

    assert response.status == 200
    assert response.json["data"]["list"] == []


@pytest.mark.asyncio
async def test_search_customers_escapes_like_wildcards(test_client, auth_headers, customer_data):
    """% 作为字面量搜索，不能命中全表"""
    _, response = await test_client.get(
        "/api/v1/customers/search?keyword=%25",
        headers=auth_headers,
    )

    assert response.status == 200
    assert response.json["data"]["list"] == []


@pytest.mark.asyncio
async def test_search_customers_scope_filter(test_client, db_session, auth_headers, customer_data):
    """无 view_all 时只返回本人负责（运营/销售经理）的客户"""
    manager_id = db_session.execute(text("SELECT id FROM users ORDER BY id LIMIT 1")).scalar_one()
    db_session.execute(
        text(
            "UPDATE customers SET manager_id = :uid, sales_manager_id = NULL "
            "WHERE company_id = 1001"
        ),
        {"uid": manager_id},
    )
    db_session.commit()

    from urllib.parse import quote

    with patch(
        "app.routes.customers.customer_scope_user_id", new=AsyncMock(return_value=manager_id)
    ):
        _, response = await test_client.get(
            f"/api/v1/customers/search?keyword={quote('测试公司')}",
            headers=auth_headers,
        )

    assert response.status == 200
    items = response.json["data"]["list"]
    assert [item["name"] for item in items] == ["测试公司 1"]


@pytest.mark.asyncio
async def test_search_customers_without_permission(test_client, auth_headers, customer_data):
    """缺少 customers:view 时返回 403"""
    from app.cache import permissions as perm_module

    original_get = perm_module.permission_cache.get_permissions
    perm_module.permission_cache.get_permissions = AsyncMock(return_value={"customers:export"})
    try:
        _, response = await test_client.get(
            "/api/v1/customers/search?keyword=test",
            headers=auth_headers,
        )
        assert response.status == 403
    finally:
        perm_module.permission_cache.get_permissions = original_get
