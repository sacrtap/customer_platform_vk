"""
Billing API 集成测试

测试覆盖：
1. GET /api/v1/billing/balances - 获取余额列表
2. GET /api/v1/billing/customers/:id/balance - 获取客户余额
3. POST /api/v1/billing/recharge - 充值
4. GET /api/v1/billing/invoices - 结算单列表
5. POST /api/v1/billing/invoices/generate - 生成结算单
6. POST /api/v1/billing/invoices/:id/submit - 提交结算单
7. POST /api/v1/billing/invoices/:id/confirm - 确认结算单
8. POST /api/v1/billing/invoices/:id/pay - 付款
9. POST /api/v1/billing/invoices/:id/complete - 完成结算
"""

import json
import uuid
from datetime import date
from decimal import Decimal

import bcrypt
import pytest
from sqlalchemy import text

from app.utils.timezone import local_date_to_utc_start


def _unique_customer_id(base: int = 90000) -> int:
    """生成唯一的测试客户 ID，避免并行测试冲突"""
    return base + abs(hash(uuid.uuid4().hex[:8])) % 10000


@pytest.fixture
async def test_customer(db_session, test_user, worker_id):
    """创建测试客户

    使用 worker_id + 随机后缀确保并行测试时客户 ID 唯一，
    避免多个 pytest-xdist worker 互相冲突。
    """
    import random

    # worker_id 由 pytest-xdist 提供（如 gw0, gw1），本地运行为 "master"
    wid = worker_id if worker_id != "master" else "local"
    customer_id = int(f"{hash(wid) % 10000:04d}{random.randint(1000, 9999)}")
    company_id = customer_id
    customer_name = f"测试客户_{customer_id}"

    db_session.execute(
        text("DELETE FROM customers WHERE id = :id"),
        {"id": customer_id},
    )
    db_session.execute(
        text("""
        INSERT INTO customers (id, company_id, name, account_type,
                               settlement_cycle, settlement_type,
                               created_at, updated_at)
        VALUES (:id, :company_id, :name, :account_type,
                :cycle, :type, NOW(), NOW())
        """),
        {
            "id": customer_id,
            "company_id": company_id,
            "name": customer_name,
            "account_type": "enterprise",
            "cycle": "monthly",
            "type": "prepaid",
        },
    )
    db_session.commit()

    yield {"id": customer_id, "name": customer_name}

    # 使用 CASCADE 删除所有关联记录（按外键依赖顺序）
    db_session.execute(
        text(
            "DELETE FROM invoice_items WHERE invoice_id IN (SELECT id FROM invoices WHERE customer_id = :id)"
        ),
        {"id": customer_id},
    )
    db_session.execute(
        text("DELETE FROM consumption_records WHERE customer_id = :id"),
        {"id": customer_id},
    )
    db_session.execute(
        text("DELETE FROM invoices WHERE customer_id = :id"),
        {"id": customer_id},
    )
    db_session.execute(
        text("DELETE FROM recharge_records WHERE customer_id = :id"),
        {"id": customer_id},
    )
    db_session.execute(
        text("DELETE FROM pricing_rules WHERE customer_id = :id"),
        {"id": customer_id},
    )
    db_session.execute(
        text("DELETE FROM daily_consumptions WHERE customer_id = :id"),
        {"id": customer_id},
    )
    db_session.execute(
        text("DELETE FROM customer_balances WHERE customer_id = :id"),
        {"id": customer_id},
    )
    db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": customer_id})
    db_session.commit()


@pytest.fixture
async def test_customer_with_balance(db_session, test_customer):
    """创建有余额的测试客户"""
    customer_id = test_customer["id"]

    db_session.execute(
        text("DELETE FROM customer_balances WHERE customer_id = :cid"),
        {"cid": customer_id},
    )
    db_session.execute(
        text("""
        INSERT INTO customer_balances
            (customer_id, total_amount, real_amount, bonus_amount,
             used_total, used_real, used_bonus, created_at, updated_at)
        VALUES (:cid, :total, :real, :bonus, :used_total, :used_real, :used_bonus, NOW(), NOW())
        """),
        {
            "cid": customer_id,
            "total": 50000.00,
            "real": 40000.00,
            "bonus": 10000.00,
            "used_total": 5000.00,
            "used_real": 4000.00,
            "used_bonus": 1000.00,
        },
    )
    db_session.commit()

    yield test_customer

    db_session.execute(
        text("DELETE FROM customer_balances WHERE customer_id = :cid"),
        {"cid": customer_id},
    )
    db_session.commit()


# ==================== 余额管理测试 ====================


@pytest.mark.asyncio
@pytest.mark.smoke
async def test_get_balances_list(test_client, auth_token, test_customer_with_balance):
    """测试获取余额列表 API"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    request, response = await test_client.get(
        "/api/v1/billing/balances",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert "list" in data["data"]
    assert "total" in data["data"]


@pytest.mark.asyncio
async def test_get_balances_filter_is_real_estate_true(test_client, auth_token, db_session):
    """测试余额列表筛选 — is_real_estate=true"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    cid_true = _unique_customer_id(95000)
    cid_false = _unique_customer_id(96000)

    for cid, is_re in [(cid_true, True), (cid_false, False)]:
        db_session.execute(
            text("""
            INSERT INTO customers (id, company_id, name, account_type,
                                   settlement_cycle, settlement_type, is_real_estate,
                                   created_at, updated_at)
            VALUES (:id, :company_id, :name, :account_type,
                    :cycle, :type, :is_real_estate, NOW(), NOW())
            """),
            {
                "id": cid,
                "company_id": cid,
                "name": f"测试客户_{cid}",
                "account_type": "enterprise",
                "cycle": "monthly",
                "type": "prepaid",
                "is_real_estate": is_re,
            },
        )
        db_session.execute(
            text("""
            INSERT INTO customer_balances
                (customer_id, total_amount, real_amount, bonus_amount,
                 used_total, used_real, used_bonus, created_at, updated_at)
            VALUES (:cid, 100.0, 100.0, 0, 0, 0, 0, NOW(), NOW())
            """),
            {"cid": cid},
        )

    db_session.commit()

    request, response = await test_client.get(
        "/api/v1/billing/balances?is_real_estate=true",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    customer_ids = [item["customer_id"] for item in data["data"]["list"]]
    assert cid_true in customer_ids
    assert cid_false not in customer_ids
    assert data["data"]["total"] == 1


@pytest.mark.asyncio
async def test_get_balances_filter_is_real_estate_false(test_client, auth_token, db_session):
    """测试余额列表筛选 — is_real_estate=false"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    cid_true = _unique_customer_id(95000)
    cid_false = _unique_customer_id(96000)

    for cid, is_re in [(cid_true, True), (cid_false, False)]:
        db_session.execute(
            text("""
            INSERT INTO customers (id, company_id, name, account_type,
                                   settlement_cycle, settlement_type, is_real_estate,
                                   created_at, updated_at)
            VALUES (:id, :company_id, :name, :account_type,
                    :cycle, :type, :is_real_estate, NOW(), NOW())
            """),
            {
                "id": cid,
                "company_id": cid,
                "name": f"测试客户_{cid}",
                "account_type": "enterprise",
                "cycle": "monthly",
                "type": "prepaid",
                "is_real_estate": is_re,
            },
        )
        db_session.execute(
            text("""
            INSERT INTO customer_balances
                (customer_id, total_amount, real_amount, bonus_amount,
                 used_total, used_real, used_bonus, created_at, updated_at)
            VALUES (:cid, 100.0, 100.0, 0, 0, 0, 0, NOW(), NOW())
            """),
            {"cid": cid},
        )

    db_session.commit()

    request, response = await test_client.get(
        "/api/v1/billing/balances?is_real_estate=false",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    customer_ids = [item["customer_id"] for item in data["data"]["list"]]
    assert cid_true not in customer_ids
    assert cid_false in customer_ids
    assert data["data"]["total"] == 1


@pytest.mark.asyncio
async def test_get_balances_filter_settlement_type_prepaid(test_client, auth_token, db_session):
    """测试余额列表筛选 — settlement_type=prepaid"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    cid_prepaid = _unique_customer_id(95000)
    cid_postpaid = _unique_customer_id(96000)

    for cid, st in [(cid_prepaid, "prepaid"), (cid_postpaid, "postpaid")]:
        db_session.execute(
            text("""
            INSERT INTO customers (id, company_id, name, account_type,
                                   settlement_cycle, settlement_type,
                                   created_at, updated_at)
            VALUES (:id, :company_id, :name, :account_type,
                    :cycle, :type, NOW(), NOW())
            """),
            {
                "id": cid,
                "company_id": cid,
                "name": f"测试客户_{cid}",
                "account_type": "enterprise",
                "cycle": "monthly",
                "type": st,
            },
        )
        db_session.execute(
            text("""
            INSERT INTO customer_balances
                (customer_id, total_amount, real_amount, bonus_amount,
                 used_total, used_real, used_bonus, created_at, updated_at)
            VALUES (:cid, 100.0, 100.0, 0, 0, 0, 0, NOW(), NOW())
            """),
            {"cid": cid},
        )

    db_session.commit()

    request, response = await test_client.get(
        "/api/v1/billing/balances?settlement_type=prepaid",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    customer_ids = [item["customer_id"] for item in data["data"]["list"]]
    assert cid_prepaid in customer_ids
    assert cid_postpaid not in customer_ids
    assert data["data"]["total"] == 1


@pytest.mark.asyncio
async def test_get_balances_filter_settlement_type_postpaid(test_client, auth_token, db_session):
    """测试余额列表筛选 — settlement_type=postpaid"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    cid_prepaid = _unique_customer_id(95000)
    cid_postpaid = _unique_customer_id(96000)

    for cid, st in [(cid_prepaid, "prepaid"), (cid_postpaid, "postpaid")]:
        db_session.execute(
            text("""
            INSERT INTO customers (id, company_id, name, account_type,
                                   settlement_cycle, settlement_type,
                                   created_at, updated_at)
            VALUES (:id, :company_id, :name, :account_type,
                    :cycle, :type, NOW(), NOW())
            """),
            {
                "id": cid,
                "company_id": cid,
                "name": f"测试客户_{cid}",
                "account_type": "enterprise",
                "cycle": "monthly",
                "type": st,
            },
        )
        db_session.execute(
            text("""
            INSERT INTO customer_balances
                (customer_id, total_amount, real_amount, bonus_amount,
                 used_total, used_real, used_bonus, created_at, updated_at)
            VALUES (:cid, 100.0, 100.0, 0, 0, 0, 0, NOW(), NOW())
            """),
            {"cid": cid},
        )

    db_session.commit()

    request, response = await test_client.get(
        "/api/v1/billing/balances?settlement_type=postpaid",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    customer_ids = [item["customer_id"] for item in data["data"]["list"]]
    assert cid_prepaid not in customer_ids
    assert cid_postpaid in customer_ids
    assert data["data"]["total"] == 1


@pytest.mark.asyncio
async def test_get_balances_filter_settlement_group_prepaid_includes_unset(
    test_client, auth_token, db_session
):
    """测试余额列表筛选 — settlement_group=prepaid 包含未设置结算类型的客户"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    cid_prepaid = _unique_customer_id(95000)
    cid_unset = _unique_customer_id(96000)
    cid_postpaid = _unique_customer_id(97000)

    for cid, st in [(cid_prepaid, "prepaid"), (cid_unset, None), (cid_postpaid, "postpaid")]:
        db_session.execute(
            text("""
            INSERT INTO customers (id, company_id, name, account_type,
                                   settlement_cycle, settlement_type,
                                   created_at, updated_at)
            VALUES (:id, :company_id, :name, 'enterprise', 'monthly', :type, NOW(), NOW())
            """),
            {"id": cid, "company_id": cid, "name": f"测试客户_{cid}", "type": st},
        )
        db_session.execute(
            text("""
            INSERT INTO customer_balances
                (customer_id, total_amount, real_amount, bonus_amount,
                 used_total, used_real, used_bonus, created_at, updated_at)
            VALUES (:cid, 100.0, 100.0, 0, 0, 0, 0, NOW(), NOW())
            """),
            {"cid": cid},
        )

    db_session.commit()

    request, response = await test_client.get(
        "/api/v1/billing/balances?settlement_group=prepaid",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    customer_ids = [item["customer_id"] for item in data["data"]["list"]]
    assert cid_prepaid in customer_ids
    # 未设置结算类型的客户按业务默认归入预付费
    assert cid_unset in customer_ids
    assert cid_postpaid not in customer_ids
    assert data["data"]["total"] == 2


@pytest.mark.asyncio
async def test_get_balances_filter_settlement_group_postpaid(test_client, auth_token, db_session):
    """测试余额列表筛选 — settlement_group=postpaid 仅返回后付费客户"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    cid_prepaid = _unique_customer_id(95000)
    cid_unset = _unique_customer_id(96000)
    cid_postpaid = _unique_customer_id(97000)

    for cid, st in [(cid_prepaid, "prepaid"), (cid_unset, None), (cid_postpaid, "postpaid")]:
        db_session.execute(
            text("""
            INSERT INTO customers (id, company_id, name, account_type,
                                   settlement_cycle, settlement_type,
                                   created_at, updated_at)
            VALUES (:id, :company_id, :name, 'enterprise', 'monthly', :type, NOW(), NOW())
            """),
            {"id": cid, "company_id": cid, "name": f"测试客户_{cid}", "type": st},
        )
        db_session.execute(
            text("""
            INSERT INTO customer_balances
                (customer_id, total_amount, real_amount, bonus_amount,
                 used_total, used_real, used_bonus, created_at, updated_at)
            VALUES (:cid, 100.0, 100.0, 0, 0, 0, 0, NOW(), NOW())
            """),
            {"cid": cid},
        )

    db_session.commit()

    request, response = await test_client.get(
        "/api/v1/billing/balances?settlement_group=postpaid",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    customer_ids = [item["customer_id"] for item in data["data"]["list"]]
    assert cid_postpaid in customer_ids
    assert cid_prepaid not in customer_ids
    assert cid_unset not in customer_ids
    assert data["data"]["total"] == 1


@pytest.mark.asyncio
async def test_get_balances_filter_settlement_group_invalid(test_client, auth_token):
    """测试余额列表筛选 — settlement_group 非法取值返回 400"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    request, response = await test_client.get(
        "/api/v1/billing/balances?settlement_group=unknown",
        headers=headers,
    )

    assert response.status == 400
    assert "settlement_group" in response.json["message"]


@pytest.mark.asyncio
async def test_balance_stats_burning_soon_includes_unset_settlement(
    test_client, auth_token, db_session
):
    """测试「即将耗尽」统计：未设置结算类型的客户归入预付费，同样参与预警"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    # 余额 50 / 近 30 天消费 100 → 预计可支撑 3.5 天（≤7），应命中预警
    for st in (None, "postpaid"):
        cid = _unique_customer_id(98000)
        db_session.execute(
            text("""
            INSERT INTO customers (id, company_id, name, account_type,
                                   settlement_cycle, settlement_type,
                                   created_at, updated_at)
            VALUES (:id, :company_id, :name, 'enterprise', 'monthly', :type, NOW(), NOW())
            """),
            {"id": cid, "company_id": cid, "name": f"燃尽测试_{cid}", "type": st},
        )
        db_session.execute(
            text("""
            INSERT INTO customer_balances
                (customer_id, total_amount, real_amount, bonus_amount,
                 used_total, used_real, used_bonus, created_at, updated_at)
            VALUES (:cid, 50.0, 50.0, 0, 0, 0, 0, NOW(), NOW())
            """),
            {"cid": cid},
        )
        db_session.execute(
            text("""
            INSERT INTO daily_consumptions
                (customer_id, consumption_date, device_type, layer_type,
                 total_cost, created_at, updated_at)
            VALUES (:cid, NOW() - INTERVAL '10 days', 'PC', 'L1', 100.0, NOW(), NOW())
            """),
            {"cid": cid},
        )
    db_session.commit()

    request, response = await test_client.get(
        "/api/v1/billing/balance-stats",
        headers=headers,
    )

    assert response.status == 200
    data = response.json["data"]
    # 仅未设置结算类型的客户（归预付费）计入，后付费客户不计入
    assert data["burning_soon_count"] == 1


@pytest.mark.asyncio
async def test_get_balances_filter_settlement_enabled(test_client, auth_token, db_session):
    """测试余额列表/统计筛选 — is_settlement_enabled 是否结算"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    cid_on = _unique_customer_id(94000)
    cid_off = _unique_customer_id(94500)

    for cid, enabled in [(cid_on, True), (cid_off, False)]:
        db_session.execute(
            text("""
            INSERT INTO customers (id, company_id, name, account_type,
                                   settlement_cycle, settlement_type, is_settlement_enabled,
                                   created_at, updated_at)
            VALUES (:id, :company_id, :name, 'enterprise', 'monthly', 'prepaid', :enabled,
                    NOW(), NOW())
            """),
            {"id": cid, "company_id": cid, "name": f"结算筛选_{cid}", "enabled": enabled},
        )
        db_session.execute(
            text("""
            INSERT INTO customer_balances
                (customer_id, total_amount, real_amount, bonus_amount,
                 used_total, used_real, used_bonus, created_at, updated_at)
            VALUES (:cid, 100.0, 100.0, 0, 0, 0, 0, NOW(), NOW())
            """),
            {"cid": cid},
        )
    db_session.commit()

    # 列表只返回开启结算的客户
    request, response = await test_client.get(
        "/api/v1/billing/balances?is_settlement_enabled=true",
        headers=headers,
    )
    assert response.status == 200
    data = response.json
    customer_ids = [item["customer_id"] for item in data["data"]["list"]]
    assert cid_on in customer_ids
    assert cid_off not in customer_ids
    assert data["data"]["total"] == 1

    # 统计跟随筛选：仅开启结算的客户计入预付费总余额
    request, response = await test_client.get(
        "/api/v1/billing/balance-stats?is_settlement_enabled=true",
        headers=headers,
    )
    assert response.status == 200
    stats_data = response.json["data"]
    assert stats_data["prepaid_customers"] == 1
    assert stats_data["total_balance_prepaid"] == 100.00

    # 非法取值返回 400
    request, response = await test_client.get(
        "/api/v1/billing/balances?is_settlement_enabled=yes",
        headers=headers,
    )
    assert response.status == 400
    assert "is_settlement_enabled" in response.json["message"]


@pytest.mark.asyncio
async def test_get_balances_filter_erp_system_and_cooperation_status(
    test_client, auth_token, db_session
):
    """测试余额列表/统计筛选 — erp_system + cooperation_status（字符串精确匹配）"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    cid_match = _unique_customer_id(96000)
    cid_other = _unique_customer_id(96500)

    for cid, erp, coop in [(cid_match, "yonyou", "active"), (cid_other, "kingdee", "paused")]:
        db_session.execute(
            text("""
            INSERT INTO customers (id, company_id, name, account_type,
                                   settlement_cycle, settlement_type,
                                   erp_system, cooperation_status,
                                   created_at, updated_at)
            VALUES (:id, :company_id, :name, 'enterprise', 'monthly', 'prepaid',
                    :erp, :coop, NOW(), NOW())
            """),
            {"id": cid, "company_id": cid, "name": f"ERP筛选_{cid}", "erp": erp, "coop": coop},
        )
        db_session.execute(
            text("""
            INSERT INTO customer_balances
                (customer_id, total_amount, real_amount, bonus_amount,
                 used_total, used_real, used_bonus, created_at, updated_at)
            VALUES (:cid, 100.0, 100.0, 0, 0, 0, 0, NOW(), NOW())
            """),
            {"cid": cid},
        )
    db_session.commit()

    # ERP 系统筛选
    request, response = await test_client.get(
        "/api/v1/billing/balances?erp_system=yonyou",
        headers=headers,
    )
    assert response.status == 200
    customer_ids = [item["customer_id"] for item in response.json["data"]["list"]]
    assert cid_match in customer_ids
    assert cid_other not in customer_ids

    # 合作状态筛选
    request, response = await test_client.get(
        "/api/v1/billing/balances?cooperation_status=active",
        headers=headers,
    )
    assert response.status == 200
    customer_ids = [item["customer_id"] for item in response.json["data"]["list"]]
    assert cid_match in customer_ids
    assert cid_other not in customer_ids

    # 统计跟随筛选
    request, response = await test_client.get(
        "/api/v1/billing/balance-stats?erp_system=yonyou",
        headers=headers,
    )
    assert response.status == 200
    assert response.json["data"]["prepaid_customers"] == 1


@pytest.mark.asyncio
async def test_get_balances_filter_is_disabled_null_compat(test_client, auth_token, db_session):
    """测试余额列表筛选 — is_disabled 历史 NULL 视为未停用"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    cid_true = _unique_customer_id(98000)
    cid_null = _unique_customer_id(98500)
    cid_false = _unique_customer_id(98800)

    for cid, val in [(cid_true, True), (cid_null, None), (cid_false, False)]:
        db_session.execute(
            text("""
            INSERT INTO customers (id, company_id, name, account_type,
                                   settlement_cycle, settlement_type,
                                   is_disabled, created_at, updated_at)
            VALUES (:id, :company_id, :name, 'enterprise', 'monthly', 'prepaid',
                    :val, NOW(), NOW())
            """),
            {"id": cid, "company_id": cid, "name": f"停用筛选_{cid}", "val": val},
        )
        db_session.execute(
            text("""
            INSERT INTO customer_balances
                (customer_id, total_amount, real_amount, bonus_amount,
                 used_total, used_real, used_bonus, created_at, updated_at)
            VALUES (:cid, 100.0, 100.0, 0, 0, 0, 0, NOW(), NOW())
            """),
            {"cid": cid},
        )
    db_session.commit()

    # 「是」→ 仅 True 命中
    request, response = await test_client.get(
        "/api/v1/billing/balances?is_disabled=true",
        headers=headers,
    )
    assert response.status == 200
    customer_ids = [item["customer_id"] for item in response.json["data"]["list"]]
    assert cid_true in customer_ids
    assert cid_null not in customer_ids
    assert cid_false not in customer_ids

    # 「否」→ False 与 NULL 都命中
    request, response = await test_client.get(
        "/api/v1/billing/balances?is_disabled=false",
        headers=headers,
    )
    assert response.status == 200
    customer_ids = [item["customer_id"] for item in response.json["data"]["list"]]
    assert cid_false in customer_ids
    assert cid_null in customer_ids
    assert cid_true not in customer_ids


@pytest.mark.asyncio
async def test_get_balances_filter_combined(test_client, auth_token, db_session):
    """测试余额列表筛选 — 组合筛选 is_real_estate + settlement_type"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    # 四种组合：is_real_estate x settlement_type
    configs = [
        (True, "prepaid"),
        (True, "postpaid"),
        (False, "prepaid"),
        (False, "postpaid"),
    ]
    cids = []
    for is_re, st in configs:
        cid = _unique_customer_id(95000)
        cids.append(cid)
        db_session.execute(
            text("""
            INSERT INTO customers (id, company_id, name, account_type,
                                   settlement_cycle, settlement_type, is_real_estate,
                                   created_at, updated_at)
            VALUES (:id, :company_id, :name, :account_type,
                    :cycle, :type, :is_real_estate, NOW(), NOW())
            """),
            {
                "id": cid,
                "company_id": cid,
                "name": f"测试客户_{cid}",
                "account_type": "enterprise",
                "cycle": "monthly",
                "type": st,
                "is_real_estate": is_re,
            },
        )
        db_session.execute(
            text("""
            INSERT INTO customer_balances
                (customer_id, total_amount, real_amount, bonus_amount,
                 used_total, used_real, used_bonus, created_at, updated_at)
            VALUES (:cid, 100.0, 100.0, 0, 0, 0, 0, NOW(), NOW())
            """),
            {"cid": cid},
        )

    db_session.commit()

    request, response = await test_client.get(
        "/api/v1/billing/balances?is_real_estate=true&settlement_type=prepaid",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    customer_ids = [item["customer_id"] for item in data["data"]["list"]]
    assert cids[0] in customer_ids  # True + prepaid
    assert cids[1] not in customer_ids  # True + postpaid
    assert cids[2] not in customer_ids  # False + prepaid
    assert cids[3] not in customer_ids  # False + postpaid
    assert data["data"]["total"] == 1


@pytest.mark.asyncio
@pytest.mark.smoke
async def test_get_customer_balance_exists(test_client, auth_token, test_customer_with_balance):
    """测试获取客户余额 - 余额存在"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer_with_balance["id"]

    request, response = await test_client.get(
        f"/api/v1/billing/customers/{customer_id}/balance",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert data["data"]["real_amount"] == 40000.00
    assert data["data"]["bonus_amount"] == 10000.00
    assert data["data"]["total_amount"] == 50000.00


@pytest.mark.asyncio
async def test_get_customer_balance_not_exists(test_client, auth_token, test_customer):
    """测试获取客户余额 - 余额不存在（返回 0）"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    request, response = await test_client.get(
        f"/api/v1/billing/customers/{customer_id}/balance",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert data["data"]["real_amount"] == 0
    assert data["data"]["bonus_amount"] == 0
    assert data["data"]["total_amount"] == 0


@pytest.mark.asyncio
@pytest.mark.smoke
async def test_balance_stats_this_month_amount_includes_bonus(
    test_client, auth_token, test_customer
):
    """测试 balance-stats 本月充值金额包含实充+赠送金额"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    # 充值：实充 1000 + 赠送 200 = 1200
    await test_client.post(
        "/api/v1/billing/recharge",
        json={
            "customer_id": customer_id,
            "real_amount": 1000.00,
            "bonus_amount": 200.00,
        },
        headers=headers,
    )

    # 查询 balance-stats
    request, response = await test_client.get(
        "/api/v1/billing/balance-stats",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    # this_month_amount 应包含 real_amount + bonus_amount = 1200
    assert data["data"]["this_month_amount"] == 1200.00
    # this_month_count 应为 1（一笔充值交易）
    assert data["data"]["this_month_count"] == 1


@pytest.mark.asyncio
async def test_balance_stats_this_month_amount_multiple_recharges(
    test_client, auth_token, test_customer
):
    """测试 balance-stats 本月多笔充值的金额累计"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    # 第一笔：实充 1000 + 赠送 200 = 1200
    await test_client.post(
        "/api/v1/billing/recharge",
        json={
            "customer_id": customer_id,
            "real_amount": 1000.00,
            "bonus_amount": 200.00,
        },
        headers=headers,
    )

    # 第二笔：实充 500 + 赠送 100 = 600
    await test_client.post(
        "/api/v1/billing/recharge",
        json={
            "customer_id": customer_id,
            "real_amount": 500.00,
            "bonus_amount": 100.00,
        },
        headers=headers,
    )

    request, response = await test_client.get(
        "/api/v1/billing/balance-stats",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    # 总额 = 1200 + 600 = 1800（含赠送金额）
    assert data["data"]["this_month_amount"] == 1800.00
    assert data["data"]["this_month_count"] == 2


@pytest.mark.asyncio
async def test_balance_stats_total_balance(test_client, auth_token, test_customer):
    """测试 balance-stats 预付费总余额计算"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    # 充值 10000 + 2000 赠送
    await test_client.post(
        "/api/v1/billing/recharge",
        json={
            "customer_id": customer_id,
            "real_amount": 10000.00,
            "bonus_amount": 2000.00,
        },
        headers=headers,
    )

    request, response = await test_client.get(
        "/api/v1/billing/balance-stats",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    # 测试客户为预付费，total_balance_prepaid 应包含 real + bonus
    assert data["data"]["total_balance_prepaid"] == 12000.00
    assert data["data"]["prepaid_customers"] == 1
    # 无后付费客户
    assert data["data"]["total_balance_postpaid"] == 0.0
    assert data["data"]["postpaid_customers"] == 0
    assert data["data"]["postpaid_receivable"] == 0.0


@pytest.mark.asyncio
async def test_balance_stats_splits_prepaid_and_postpaid(test_client, auth_token, db_session):
    """测试 balance-stats 按结算类型拆分：未设置结算类型归入预付费，后付费余额为负即应收款"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    # (结算类型, 余额)：预付费 5000、未设置 7000、后付费欠款 -3000
    configs: list[tuple[str | None, float]] = [
        ("prepaid", 5000.0),
        (None, 7000.0),
        ("postpaid", -3000.0),
    ]
    for st, amount in configs:
        cid = _unique_customer_id(97000)
        db_session.execute(
            text("""
            INSERT INTO customers (id, company_id, name, account_type,
                                   settlement_cycle, settlement_type,
                                   created_at, updated_at)
            VALUES (:id, :company_id, :name, 'enterprise', 'monthly', :type, NOW(), NOW())
            """),
            {"id": cid, "company_id": cid, "name": f"分组统计_{cid}", "type": st},
        )
        db_session.execute(
            text("""
            INSERT INTO customer_balances
                (customer_id, total_amount, real_amount, bonus_amount,
                 used_total, used_real, used_bonus, created_at, updated_at)
            VALUES (:cid, :amount, :amount, 0, 0, 0, 0, NOW(), NOW())
            """),
            {"cid": cid, "amount": amount},
        )
    db_session.commit()

    request, response = await test_client.get(
        "/api/v1/billing/balance-stats",
        headers=headers,
    )

    assert response.status == 200
    data = response.json["data"]
    # 预付费卡片 = 预付费 + 未设置（NULL）
    assert data["total_balance_prepaid"] == 12000.00
    assert data["prepaid_customers"] == 2
    # 后付费卡片 = 欠款负数，应收款为其相反数
    assert data["total_balance_postpaid"] == -3000.00
    assert data["postpaid_customers"] == 1
    assert data["postpaid_receivable"] == 3000.00
    # 余额不足（<10000）仅统计预付费：5000 与 7000 命中，后付费欠款不计入
    assert data["low_balance_count"] == 2


@pytest.mark.asyncio
async def test_balance_stats_low_balance_count(test_client, auth_token, test_customer):
    """测试 balance-stats 余额不足客户数"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    # 充值 5000（余额 < 10000 且 > 0 → 余额不足）
    await test_client.post(
        "/api/v1/billing/recharge",
        json={
            "customer_id": customer_id,
            "real_amount": 5000.00,
            "bonus_amount": 0,
        },
        headers=headers,
    )

    request, response = await test_client.get(
        "/api/v1/billing/balance-stats",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    # 该客户余额 5000 > 0 且 < 10000 → 余额不足
    assert data["data"]["low_balance_count"] >= 1


@pytest.mark.asyncio
@pytest.mark.smoke
async def test_recharge_success(test_client, auth_token, test_customer):
    """测试充值 API - 成功"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    request, response = await test_client.post(
        "/api/v1/billing/recharge",
        json={
            "customer_id": customer_id,
            "real_amount": 10000.00,
            "bonus_amount": 2000.00,
            "remark": "测试充值",
        },
        headers=headers,
    )

    assert response.status == 201
    data = response.json
    assert data["code"] == 0
    assert data["message"] == "充值成功"
    assert data["data"]["real_amount"] == 10000.00
    assert data["data"]["bonus_amount"] == 2000.00
    assert data["data"]["total_amount"] == 12000.00


@pytest.mark.asyncio
async def test_recharge_missing_customer_id(test_client, auth_token):
    """测试充值 API - 缺少客户 ID"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    request, response = await test_client.post(
        "/api/v1/billing/recharge",
        json={
            "real_amount": 10000.00,
        },
        headers=headers,
    )

    assert response.status == 400
    data = response.json
    assert data["code"] == 40001
    assert "客户 ID" in data["message"]


@pytest.mark.asyncio
async def test_recharge_zero_amount(test_client, auth_token, test_customer):
    """测试充值 API - 金额不能为 0"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    request, response = await test_client.post(
        "/api/v1/billing/recharge",
        json={
            "customer_id": customer_id,
            "real_amount": 0,
        },
        headers=headers,
    )

    assert response.status == 400
    data = response.json
    assert data["code"] == 40001


@pytest.mark.asyncio
async def test_recharge_negative_amount_no_bonus(test_client, auth_token, test_customer):
    """测试充值 API - 负数金额，赠送为 0"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    request, response = await test_client.post(
        "/api/v1/billing/recharge",
        json={
            "customer_id": customer_id,
            "real_amount": -5000.00,
            "bonus_amount": 0,
            "remark": "测试负数充值-无赠送",
        },
        headers=headers,
    )

    assert response.status == 201
    data = response.json
    assert data["code"] == 0
    assert data["data"]["real_amount"] == -5000.00
    assert data["data"]["bonus_amount"] == 0
    assert data["data"]["total_amount"] == -5000.00


@pytest.mark.asyncio
async def test_recharge_negative_amount_negative_bonus(test_client, auth_token, test_customer):
    """测试充值 API - 负数金额，赠送也为负数"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    request, response = await test_client.post(
        "/api/v1/billing/recharge",
        json={
            "customer_id": customer_id,
            "real_amount": -5000.00,
            "bonus_amount": -1000.00,
            "remark": "测试负数充值-赠送也为负数",
        },
        headers=headers,
    )

    assert response.status == 201
    data = response.json
    assert data["code"] == 0
    assert data["data"]["real_amount"] == -5000.00
    assert data["data"]["bonus_amount"] == -1000.00
    assert data["data"]["total_amount"] == -6000.00


@pytest.mark.asyncio
async def test_recharge_negative_amount_positive_bonus(test_client, auth_token, test_customer):
    """测试充值 API - 负数金额，赠送为正数"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    request, response = await test_client.post(
        "/api/v1/billing/recharge",
        json={
            "customer_id": customer_id,
            "real_amount": -5000.00,
            "bonus_amount": 1000.00,
            "remark": "测试负数充值-赠送为正数",
        },
        headers=headers,
    )

    assert response.status == 201
    data = response.json
    assert data["code"] == 0
    assert data["data"]["real_amount"] == -5000.00
    assert data["data"]["bonus_amount"] == 1000.00
    assert data["data"]["total_amount"] == -4000.00


# ==================== 结算单管理测试 ====================


@pytest.mark.asyncio
async def test_get_invoices_list(test_client, auth_token):
    """测试获取结算单列表 API"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    request, response = await test_client.get(
        "/api/v1/billing/invoices",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert "list" in data["data"]
    assert "total" in data["data"]


@pytest.mark.asyncio
async def test_get_invoices_filter_industry_type_and_erp_system(
    test_client, auth_token, db_session
):
    """测试结算单列表筛选 — industry_type（按行业名称）+ erp_system（按 ERP value）"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    cid_a = _unique_customer_id(96000)
    cid_b = _unique_customer_id(96500)

    # 行业字典（唯一名，避免与其它并行测试冲突）
    industry_a = f"互联网_{uuid.uuid4().hex[:6]}"
    industry_b = f"房地产_{uuid.uuid4().hex[:6]}"
    db_session.execute(
        text("""
        INSERT INTO industry_types (name, sort_order, created_at)
        VALUES (:a, 1, NOW()), (:b, 2, NOW())
        """),
        {"a": industry_a, "b": industry_b},
    )
    db_session.commit()
    industry_map = {
        row.name: row.id
        for row in db_session.execute(
            text("SELECT id, name FROM industry_types WHERE name IN (:a, :b)"),
            {"a": industry_a, "b": industry_b},
        )
    }

    # 客户A：ERP=yonyou + 行业A；客户B：ERP=kingdee + 行业B
    for cid, erp, industry in [(cid_a, "yonyou", industry_a), (cid_b, "kingdee", industry_b)]:
        db_session.execute(
            text("""
            INSERT INTO customers (id, company_id, name, account_type,
                                   settlement_cycle, settlement_type,
                                   erp_system, created_at, updated_at)
            VALUES (:id, :company_id, :name, 'enterprise', 'monthly', 'prepaid',
                    :erp, NOW(), NOW())
            """),
            {"id": cid, "company_id": cid, "name": f"行业ERP筛选_{cid}", "erp": erp},
        )
        db_session.execute(
            text("""
            INSERT INTO customer_profiles (customer_id, industry_type_id, created_at)
            VALUES (:cid, :industry_id, NOW())
            """),
            {"cid": cid, "industry_id": industry_map[industry]},
        )
        db_session.execute(
            text("""
            INSERT INTO invoices (invoice_no, customer_id, period_start, period_end,
                                  total_amount, discount_amount, status, is_auto_generated,
                                  detail_file_status, created_at, updated_at)
            VALUES (:no, :cid, '2026-01-01', '2026-01-31', 100, 0, 'draft', FALSE,
                    'pending', NOW(), NOW())
            """),
            {"no": f"INV-FILTER-{uuid.uuid4().hex[:8]}", "cid": cid},
        )
    db_session.commit()

    async def _fetch(**params):
        query = "&".join(f"{k}={v}" for k, v in params.items())
        _request, response = await test_client.get(
            f"/api/v1/billing/invoices?{query}",
            headers=headers,
        )
        assert response.status == 200
        assert response.json["code"] == 0
        return response.json["data"]

    # 行业筛选（按名称）：仅含客户A
    data = await _fetch(industry_type=industry_a)
    customer_ids = [item["customer_id"] for item in data["list"]]
    assert cid_a in customer_ids
    assert cid_b not in customer_ids

    # ERP 筛选（按 value）：仅含客户B
    data = await _fetch(erp_system="kingdee")
    customer_ids = [item["customer_id"] for item in data["list"]]
    assert cid_b in customer_ids
    assert cid_a not in customer_ids

    # 组合筛选：互斥条件应为空
    data = await _fetch(industry_type=industry_a, erp_system="kingdee")
    assert data["list"] == []

    # 无筛选：两条都在（outerjoin 不产生重复、不遗漏）
    data = await _fetch()
    customer_ids = [item["customer_id"] for item in data["list"]]
    assert cid_a in customer_ids
    assert cid_b in customer_ids

    # total 与列表长度一致（join/where 同时作用于计数）
    assert data["total"] >= 2


@pytest.mark.asyncio
async def test_get_invoices_filter_period_month_cst_boundary(test_client, auth_token, db_session):
    """月份筛选：按周期开始日所在 CST 自然月，跨月账期只归属开始月

    回归点：period_start 存 aware UTC，月份边界必须按 CST 换算后再比较。
    CST 2026-01-01 00:00 存为 UTC 2025-12-31T16:00Z；若按 UTC 自然月切分，
    这条会被错误排除在 1 月之外。
    """
    headers = {"Authorization": f"Bearer {auth_token}"}
    cid = _unique_customer_id(97000)
    db_session.execute(
        text("""
        INSERT INTO customers (id, company_id, name, account_type,
                               settlement_cycle, settlement_type, created_at, updated_at)
        VALUES (:id, :id, :name, 'enterprise', 'monthly', 'prepaid', NOW(), NOW())
        """),
        {"id": cid, "name": f"月份筛选_{cid}"},
    )

    rows = [
        # CST 1/1 00:00 —— 时区换算写错就会漏掉这条
        ("INV-MONTH-JAN-START", "2026-01-01T00:00:00+08:00", "2026-01-31T23:59:59+08:00"),
        ("INV-MONTH-FEB", "2026-02-01T00:00:00+08:00", "2026-02-28T23:59:59+08:00"),
        # 跨月账期：开始日 1 月、结束日 2 月
        ("INV-MONTH-SPANS", "2026-01-26T00:00:00+08:00", "2026-02-25T23:59:59+08:00"),
    ]
    for no, start, end in rows:
        db_session.execute(
            text("""
            INSERT INTO invoices (invoice_no, customer_id, period_start, period_end,
                                  total_amount, discount_amount, status, is_auto_generated,
                                  detail_file_status, created_at, updated_at)
            VALUES (:no, :cid, :start, :end, 100, 0, 'draft', FALSE,
                    'pending', NOW(), NOW())
            """),
            {"no": no, "cid": cid, "start": start, "end": end},
        )
    db_session.commit()

    async def _fetch(month: str) -> set[str]:
        _request, response = await test_client.get(
            f"/api/v1/billing/invoices?customer_id={cid}&period_month={month}",
            headers=headers,
        )
        assert response.status == 200
        assert response.json["code"] == 0
        return {item["invoice_no"] for item in response.json["data"]["list"]}

    # 1 月：月初零点边界单 + 跨月单；2 月单不出现
    assert await _fetch("2026-01") == {"INV-MONTH-JAN-START", "INV-MONTH-SPANS"}
    # 2 月：跨月单不重复出现（归属开始月）
    assert await _fetch("2026-02") == {"INV-MONTH-FEB"}
    # 未选月份：不过滤
    _request, response = await test_client.get(
        f"/api/v1/billing/invoices?customer_id={cid}",
        headers=headers,
    )
    assert {item["invoice_no"] for item in response.json["data"]["list"]} == {
        "INV-MONTH-JAN-START",
        "INV-MONTH-FEB",
        "INV-MONTH-SPANS",
    }

    # 非法格式必须 400，而不是静默忽略筛选
    _request, response = await test_client.get(
        "/api/v1/billing/invoices?period_month=2026-1",
        headers=headers,
    )
    assert response.status == 400
    assert response.json["code"] == 40001


@pytest.mark.asyncio
async def test_get_invoices_sort_by_total_amount_asc(test_client, auth_token):
    """测试结算单列表按总金额升序排序"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    request, response = await test_client.get(
        "/api/v1/billing/invoices?sort_by=total_amount&sort_order=asc",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    amounts = [item["total_amount"] for item in data["data"]["list"]]
    assert amounts == sorted(amounts)


@pytest.mark.asyncio
async def test_get_invoices_sort_by_total_amount_desc(test_client, auth_token):
    """测试结算单列表按总金额降序排序"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    request, response = await test_client.get(
        "/api/v1/billing/invoices?sort_by=total_amount&sort_order=desc",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    amounts = [item["total_amount"] for item in data["data"]["list"]]
    assert amounts == sorted(amounts, reverse=True)


@pytest.mark.asyncio
async def test_get_invoices_sort_by_invoice_no(test_client, auth_token):
    """测试结算单列表按结算单号排序"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    request, response = await test_client.get(
        "/api/v1/billing/invoices?sort_by=invoice_no&sort_order=asc",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    nos = [item["invoice_no"] for item in data["data"]["list"]]
    assert nos == sorted(nos)


@pytest.mark.asyncio
async def test_get_invoices_sort_by_final_amount_desc(test_client, auth_token):
    """测试结算单列表按实付金额降序排序"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    request, response = await test_client.get(
        "/api/v1/billing/invoices?sort_by=final_amount&sort_order=desc",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    amounts = [item["final_amount"] for item in data["data"]["list"]]
    assert amounts == sorted(amounts, reverse=True)


@pytest.mark.asyncio
async def test_get_invoices_sort_by_created_at_desc(test_client, auth_token):
    """测试结算单列表按创建时间降序排序（默认排序）"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    request, response = await test_client.get(
        "/api/v1/billing/invoices?sort_by=created_at&sort_order=desc",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    dates = [item["created_at"] for item in data["data"]["list"]]
    assert dates == sorted(dates, reverse=True)


@pytest.mark.asyncio
async def test_get_invoices_invalid_sort_order_fallback(test_client, auth_token):
    """测试无效排序方向回退到默认值"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    request, response = await test_client.get(
        "/api/v1/billing/invoices?sort_by=total_amount&sort_order=invalid",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0


@pytest.mark.asyncio
@pytest.mark.smoke
async def test_generate_invoice_success(test_client, auth_token, test_customer):
    """测试生成结算单 API - 成功"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    request, response = await test_client.post(
        "/api/v1/billing/invoices/generate",
        json={
            "customer_id": customer_id,
            "period_start": "2026-03-01",
            "period_end": "2026-03-31",
            "items": [
                {
                    "device_type": "X",
                    "layer_type": "single",
                    "quantity": 100,
                    "unit_price": 10.00,
                }
            ],
        },
        headers=headers,
    )

    assert response.status == 201
    data = response.json
    assert data["code"] == 0
    assert data["message"] == "生成成功"
    assert "id" in data["data"]
    assert "invoice_no" in data["data"]
    assert data["data"]["total_amount"] == 1000.00

    return data["data"]["id"]


@pytest.mark.asyncio
async def test_generate_invoice_empty_items(test_client, auth_token, test_customer):
    """测试生成结算单 API - 结算项为空"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    request, response = await test_client.post(
        "/api/v1/billing/invoices/generate",
        json={
            "customer_id": customer_id,
            "period_start": "2026-03-01",
            "period_end": "2026-03-31",
            "items": [],
        },
        headers=headers,
    )

    assert response.status == 400
    data = response.json
    assert data["code"] == 40001
    assert "结算项" in data["message"]


@pytest.mark.asyncio
@pytest.mark.smoke
async def test_invoice_workflow_full(test_client, auth_token, test_customer_with_balance):
    """测试结算单完整工作流：生成 -> 提交 -> 确认（自动扣款 -> 完成）

    新流程中 confirm 步骤会自动执行余额扣款，成功后直接进入 completed 状态，
    不再需要单独的 pay 和 complete 步骤。
    """
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer_with_balance["id"]

    # 1. 生成结算单
    gen_req, gen_res = await test_client.post(
        "/api/v1/billing/invoices/generate",
        json={
            "customer_id": customer_id,
            "period_start": "2026-03-01",
            "period_end": "2026-03-31",
            "items": [
                {
                    "device_type": "X",
                    "layer_type": "single",
                    "quantity": 50,
                    "unit_price": 10.00,
                }
            ],
        },
        headers=headers,
    )
    assert gen_res.status == 201
    invoice_id = gen_res.json["data"]["id"]

    # 2. 提交结算单（无 manager_id 时回退到 pending_customer）
    submit_req, submit_res = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/submit",
        headers=headers,
    )
    assert submit_res.status == 200
    assert submit_res.json["code"] == 0

    # 3. 确认结算单（自动扣款 -> completed）
    confirm_req, confirm_res = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/confirm",
        headers=headers,
    )
    assert confirm_res.status == 200
    assert confirm_res.json["code"] == 0

    # 4. 验证最终状态为 completed（confirm 已自动完成扣款）
    detail_req, detail_res = await test_client.get(
        f"/api/v1/billing/invoices/{invoice_id}",
        headers=headers,
    )
    assert detail_res.status == 200
    assert detail_res.json["data"]["status"] == "completed"


@pytest.mark.asyncio
async def test_submit_invoice_invalid_state(test_client, auth_token, test_customer):
    """测试提交结算单 - 状态不允许"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    # 先生成结算单
    gen_req, gen_res = await test_client.post(
        "/api/v1/billing/invoices/generate",
        json={
            "customer_id": customer_id,
            "period_start": "2026-03-01",
            "period_end": "2026-03-31",
            "items": [
                {
                    "device_type": "X",
                    "layer_type": "single",
                    "quantity": 10,
                    "unit_price": 10.00,
                }
            ],
        },
        headers=headers,
    )
    invoice_id = gen_res.json["data"]["id"]

    # 提交一次（成功）
    submit_req, submit_res = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/submit",
        headers=headers,
    )
    assert submit_res.status == 200

    # 再次提交（应该失败，因为状态已变更）
    submit_req2, submit_res2 = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/submit",
        headers=headers,
    )
    assert submit_res2.status == 400
    assert submit_res2.json["code"] == 40001


@pytest.mark.asyncio
async def test_confirm_invoice_invalid_state(test_client, auth_token, test_customer):
    """测试确认结算单 - 状态不允许"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    # 生成结算单后直接确认（不先提交）
    gen_req, gen_res = await test_client.post(
        "/api/v1/billing/invoices/generate",
        json={
            "customer_id": customer_id,
            "period_start": "2026-03-01",
            "period_end": "2026-03-31",
            "items": [
                {
                    "device_type": "X",
                    "layer_type": "single",
                    "quantity": 10,
                    "unit_price": 10.00,
                }
            ],
        },
        headers=headers,
    )
    invoice_id = gen_res.json["data"]["id"]

    # 直接确认（应该失败，因为状态是 draft）
    confirm_req, confirm_res = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/confirm",
        headers=headers,
    )
    assert confirm_res.status == 400
    assert confirm_res.json["code"] == 40001


@pytest.mark.asyncio
async def test_get_invoice_detail(test_client, auth_token, test_customer):
    """测试获取结算单详情 API"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    # 先生成结算单
    gen_req, gen_res = await test_client.post(
        "/api/v1/billing/invoices/generate",
        json={
            "customer_id": customer_id,
            "period_start": "2026-03-01",
            "period_end": "2026-03-31",
            "items": [
                {
                    "device_type": "X",
                    "layer_type": "single",
                    "quantity": 10,
                    "unit_price": 10.00,
                }
            ],
        },
        headers=headers,
    )
    invoice_id = gen_res.json["data"]["id"]

    # 获取详情
    detail_req, detail_res = await test_client.get(
        f"/api/v1/billing/invoices/{invoice_id}",
        headers=headers,
    )

    assert detail_res.status == 200
    data = detail_res.json
    assert data["code"] == 0
    assert "data" in data
    assert data["data"]["id"] == invoice_id
    # items 由 calculate_items_from_rules 按客户用量 + 定价规则动态计算，
    # 与 generate 时传入的 items 无关；无用量/无规则客户返回空列表
    assert "items" in data["data"]
    assert isinstance(data["data"]["items"], list)
    # 客户与状态字段应存在
    assert data["data"]["customer_id"] == customer_id
    assert data["data"]["status"] in (
        "draft",
        "pending_ops",
        "pending_sales",
        "pending_customer",
        "completed",
    )


@pytest.mark.asyncio
async def test_get_invoice_not_found(test_client, auth_token):
    """测试获取结算单详情 - 不存在"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    request, response = await test_client.get(
        "/api/v1/billing/invoices/999999",
        headers=headers,
    )

    assert response.status == 404
    data = response.json
    assert data["code"] == 40401
    assert "不存在" in data["message"]


@pytest.mark.asyncio
async def test_apply_discount(test_client, auth_token, test_customer):
    """测试应用减免 API"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    # 生成结算单
    gen_req, gen_res = await test_client.post(
        "/api/v1/billing/invoices/generate",
        json={
            "customer_id": customer_id,
            "period_start": "2026-03-01",
            "period_end": "2026-03-31",
            "items": [
                {
                    "device_type": "X",
                    "layer_type": "single",
                    "quantity": 100,
                    "unit_price": 10.00,
                }
            ],
        },
        headers=headers,
    )
    invoice_id = gen_res.json["data"]["id"]

    # 应用减免
    discount_req, discount_res = await test_client.put(
        f"/api/v1/billing/invoices/{invoice_id}/discount",
        json={
            "discount_amount": 100.00,
            "discount_reason": "大客户优惠",
        },
        headers=headers,
    )
    assert discount_res.status == 200
    assert discount_res.json["code"] == 0
    assert discount_res.json["message"] == "减免应用成功"


@pytest.mark.asyncio
async def test_discount_approval_workflow(test_client, auth_token, test_customer_with_balance):
    """减免审批全流程：有减免单提交后进入待减免审批 → 审批通过 → 客户确认 → completed"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer_with_balance["id"]

    # 1. 生成结算单（无经理配置，不进经理确认环节）
    gen_req, gen_res = await test_client.post(
        "/api/v1/billing/invoices/generate",
        json={
            "customer_id": customer_id,
            "period_start": "2026-03-01",
            "period_end": "2026-03-31",
            "items": [
                {"device_type": "X", "layer_type": "single", "quantity": 100, "unit_price": 10.00}
            ],
        },
        headers=headers,
    )
    assert gen_res.status == 201
    invoice_id = gen_res.json["data"]["id"]

    # 2. 设置减免（draft 状态允许）
    discount_req, discount_res = await test_client.put(
        f"/api/v1/billing/invoices/{invoice_id}/discount",
        json={"discount_amount": 100.00, "discount_reason": "大客户优惠"},
        headers=headers,
    )
    assert discount_res.status == 200

    # 3. 提交：有减免 → pending_discount_approval（而非 pending_customer）
    submit_req, submit_res = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/submit",
        headers=headers,
    )
    assert submit_res.status == 200

    detail_req, detail_res = await test_client.get(
        f"/api/v1/billing/invoices/{invoice_id}",
        headers=headers,
    )
    assert detail_res.json["data"]["status"] == "pending_discount_approval"

    # 4. 审批节点可重新提交申请（清空审批痕迹，视为重新申请）
    discount2_req, discount2_res = await test_client.put(
        f"/api/v1/billing/invoices/{invoice_id}/discount",
        json={"discount_amount": 50.00, "discount_reason": "改申请"},
        headers=headers,
    )
    assert discount2_res.status == 200, discount2_res.json

    detail_req, detail_res = await test_client.get(
        f"/api/v1/billing/invoices/{invoice_id}",
        headers=headers,
    )
    assert detail_res.json["data"]["status"] == "pending_discount_approval"
    assert detail_res.json["data"]["discount_amount"] == 50.00
    assert detail_res.json["data"]["discount_approval_comment"] is None
    assert detail_res.json["data"]["discount_approved_at"] is None

    # 5. 审批通过（超管拥有 billing:discount_approve）→ pending_customer
    approve_req, approve_res = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/approve-discount",
        json={"comment": "同意减免"},
        headers=headers,
    )
    assert approve_res.status == 200

    detail_req, detail_res = await test_client.get(
        f"/api/v1/billing/invoices/{invoice_id}",
        headers=headers,
    )
    assert detail_res.json["data"]["status"] == "pending_customer"
    assert detail_res.json["data"]["discount_approval_comment"] == "同意减免"
    assert detail_res.json["data"]["discount_approved_at"] is not None

    # 6. 审批通过后不允许再改减免
    discount3_req, discount3_res = await test_client.put(
        f"/api/v1/billing/invoices/{invoice_id}/discount",
        json={"discount_amount": 50.00, "discount_reason": "绕过审批"},
        headers=headers,
    )
    assert discount3_res.status == 400

    # 7. 客户确认 → 自动扣款 → completed
    confirm_req, confirm_res = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/confirm",
        headers=headers,
    )
    assert confirm_res.status == 200

    detail_req, detail_res = await test_client.get(
        f"/api/v1/billing/invoices/{invoice_id}",
        headers=headers,
    )
    assert detail_res.json["data"]["status"] == "completed"


@pytest.mark.asyncio
async def test_discount_reject_requires_comment_and_reverts(test_client, auth_token, test_customer):
    """减免审批驳回：理由必填；驳回后回到 draft 可重新提交"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    # 1. 生成 + 设置减免 + 提交 → pending_discount_approval
    gen_req, gen_res = await test_client.post(
        "/api/v1/billing/invoices/generate",
        json={
            "customer_id": customer_id,
            "period_start": "2026-04-01",
            "period_end": "2026-04-30",
            "items": [
                {"device_type": "X", "layer_type": "single", "quantity": 50, "unit_price": 10.00}
            ],
        },
        headers=headers,
    )
    invoice_id = gen_res.json["data"]["id"]

    await test_client.put(
        f"/api/v1/billing/invoices/{invoice_id}/discount",
        json={"discount_amount": 100.00, "discount_reason": "大客户优惠"},
        headers=headers,
    )
    await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/submit",
        headers=headers,
    )

    # 2. 无理由驳回 → 400
    reject_no_req, reject_no_res = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/reject-discount",
        json={},
        headers=headers,
    )
    assert reject_no_res.status == 400
    assert "驳回必须填写理由" in reject_no_res.json["message"]

    # 3. 带理由驳回 → 退回 draft（测试客户无经理、不对账）
    reject_req, reject_res = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/reject-discount",
        json={"comment": "减免幅度超出授权范围"},
        headers=headers,
    )
    assert reject_res.status == 200

    detail_req, detail_res = await test_client.get(
        f"/api/v1/billing/invoices/{invoice_id}",
        headers=headers,
    )
    assert detail_res.json["data"]["status"] == "draft"
    assert detail_res.json["data"]["discount_approval_comment"] == "减免幅度超出授权范围"

    # 4. 驳回后仍可改减免并重新提交
    await test_client.put(
        f"/api/v1/billing/invoices/{invoice_id}/discount",
        json={"discount_amount": 50.00, "discount_reason": "调整幅度"},
        headers=headers,
    )
    resubmit_req, resubmit_res = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/submit",
        headers=headers,
    )
    assert resubmit_res.status == 200

    detail_req, detail_res = await test_client.get(
        f"/api/v1/billing/invoices/{invoice_id}",
        headers=headers,
    )
    assert detail_res.json["data"]["status"] == "pending_discount_approval"


@pytest.mark.asyncio
async def test_rollback_to_previous_step(test_client, auth_token, db_session):
    """回退至上一步：pending_ops→draft；pending_sales→pending_ops；draft/空理由 → 400"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    admin_id = db_session.execute(
        text("SELECT id FROM users WHERE username = 'admin'")
    ).scalar_one()

    # 造「对账 + admin 兼运营/销售经理」客户：submit → pending_ops
    customer_id = _unique_customer_id()
    db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": customer_id})
    db_session.execute(
        text("""
        INSERT INTO customers (id, company_id, name, account_type, require_reconciliation,
                               manager_id, sales_manager_id, settlement_cycle, settlement_type,
                               created_at, updated_at)
        VALUES (:id, :id, :name, 'enterprise', true, :mid, :mid, 'monthly', 'prepaid',
                NOW(), NOW())
        """),
        {"id": customer_id, "name": f"回退测试客户_{customer_id}", "mid": admin_id},
    )
    db_session.commit()

    try:
        gen_req, gen_res = await test_client.post(
            "/api/v1/billing/invoices/generate",
            json={
                "customer_id": customer_id,
                "period_start": "2026-06-01",
                "period_end": "2026-06-30",
                "items": [
                    {
                        "device_type": "X",
                        "layer_type": "single",
                        "quantity": 100,
                        "unit_price": 10.00,
                    }
                ],
            },
            headers=headers,
        )
        assert gen_res.status == 201
        invoice_id = gen_res.json["data"]["id"]

        submit_req, submit_res = await test_client.post(
            f"/api/v1/billing/invoices/{invoice_id}/submit",
            headers=headers,
        )
        assert submit_res.status == 200

        detail_req, detail_res = await test_client.get(
            f"/api/v1/billing/invoices/{invoice_id}",
            headers=headers,
        )
        assert detail_res.json["data"]["status"] == "pending_ops"

        # pending_ops 回退 → draft
        rollback_req, rollback_res = await test_client.post(
            f"/api/v1/billing/invoices/{invoice_id}/rollback",
            json={"comment": "信息有误"},
            headers=headers,
        )
        assert rollback_res.status == 200, rollback_res.json

        detail_req, detail_res = await test_client.get(
            f"/api/v1/billing/invoices/{invoice_id}",
            headers=headers,
        )
        assert detail_res.json["data"]["status"] == "draft"

        # 重新提交 → pending_ops → 运营确认 → pending_sales
        await test_client.post(
            f"/api/v1/billing/invoices/{invoice_id}/submit",
            headers=headers,
        )
        await test_client.post(
            f"/api/v1/billing/invoices/{invoice_id}/confirm-ops",
            headers=headers,
        )
        detail_req, detail_res = await test_client.get(
            f"/api/v1/billing/invoices/{invoice_id}",
            headers=headers,
        )
        assert detail_res.json["data"]["status"] == "pending_sales"

        # pending_sales 回退 → pending_ops
        rollback_req, rollback_res = await test_client.post(
            f"/api/v1/billing/invoices/{invoice_id}/rollback",
            json={"comment": "信息有误"},
            headers=headers,
        )
        assert rollback_res.status == 200, rollback_res.json

        detail_req, detail_res = await test_client.get(
            f"/api/v1/billing/invoices/{invoice_id}",
            headers=headers,
        )
        assert detail_res.json["data"]["status"] == "pending_ops"

        # 再回退 → draft 后，draft 不支持回退 → 400
        await test_client.post(
            f"/api/v1/billing/invoices/{invoice_id}/rollback",
            json={"comment": "信息有误"},
            headers=headers,
        )
        rollback_req, rollback_res = await test_client.post(
            f"/api/v1/billing/invoices/{invoice_id}/rollback",
            json={"comment": "信息有误"},
            headers=headers,
        )
        assert rollback_res.status == 400
        assert "不支持回退" in rollback_res.json["message"]

        # 空理由 → 400（必填校验先于状态校验）
        rollback_req, rollback_res = await test_client.post(
            f"/api/v1/billing/invoices/{invoice_id}/rollback",
            json={},
            headers=headers,
        )
        assert rollback_res.status == 400
        assert rollback_res.json["message"] == "回退必须填写理由"
    finally:
        for stmt in (
            "DELETE FROM invoice_discount_histories WHERE invoice_id IN "
            "(SELECT id FROM invoices WHERE customer_id = :id)",
            "DELETE FROM invoice_items WHERE invoice_id IN "
            "(SELECT id FROM invoices WHERE customer_id = :id)",
            "DELETE FROM consumption_records WHERE invoice_id IN "
            "(SELECT id FROM invoices WHERE customer_id = :id)",
            "DELETE FROM invoices WHERE customer_id = :id",
            "DELETE FROM customer_balances WHERE customer_id = :id",
            "DELETE FROM customers WHERE id = :id",
        ):
            db_session.execute(text(stmt), {"id": customer_id})
        db_session.commit()


@pytest.mark.asyncio
async def test_rollback_rejects_non_manager(test_client, auth_token, db_session):
    """非客户指定运营经理回退 → 400 身份文案（admin 持权限但非指定经理）"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    other_username = f"rollback_other_{uuid.uuid4().hex[:8]}"
    db_session.execute(
        text("""
        INSERT INTO users (username, password_hash, real_name, is_active,
                           created_at, updated_at)
        VALUES (:username, 'x', '其他运营', true, NOW(), NOW())
        """),
        {"username": other_username},
    )
    other_user_id = db_session.execute(
        text("SELECT id FROM users WHERE username = :username"), {"username": other_username}
    ).scalar_one()
    db_session.commit()

    # 造「对账 + 运营经理为其他用户」客户：admin 非指定运营经理
    customer_id = _unique_customer_id()
    db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": customer_id})
    db_session.execute(
        text("""
        INSERT INTO customers (id, company_id, name, account_type, require_reconciliation,
                               manager_id, settlement_cycle, settlement_type,
                               created_at, updated_at)
        VALUES (:id, :id, :name, 'enterprise', true, :mid, 'monthly', 'prepaid',
                NOW(), NOW())
        """),
        {"id": customer_id, "name": f"回退身份客户_{customer_id}", "mid": other_user_id},
    )
    db_session.commit()

    try:
        gen_req, gen_res = await test_client.post(
            "/api/v1/billing/invoices/generate",
            json={
                "customer_id": customer_id,
                "period_start": "2026-07-01",
                "period_end": "2026-07-31",
                "items": [
                    {
                        "device_type": "X",
                        "layer_type": "single",
                        "quantity": 100,
                        "unit_price": 10.00,
                    }
                ],
            },
            headers=headers,
        )
        assert gen_res.status == 201
        invoice_id = gen_res.json["data"]["id"]

        await test_client.post(
            f"/api/v1/billing/invoices/{invoice_id}/submit",
            headers=headers,
        )

        # admin 有 ops_approve 权限（mock 全权限）但非指定运营经理 → service 身份校验 400
        rollback_req, rollback_res = await test_client.post(
            f"/api/v1/billing/invoices/{invoice_id}/rollback",
            json={"comment": "信息有误"},
            headers=headers,
        )
        assert rollback_res.status == 400
        assert rollback_res.json["message"] == "您不是该客户指定的运营经理，无权回退"

        detail_req, detail_res = await test_client.get(
            f"/api/v1/billing/invoices/{invoice_id}",
            headers=headers,
        )
        assert detail_res.json["data"]["status"] == "pending_ops"
    finally:
        for stmt in (
            "DELETE FROM invoice_discount_histories WHERE invoice_id IN "
            "(SELECT id FROM invoices WHERE customer_id = :id)",
            "DELETE FROM invoice_items WHERE invoice_id IN "
            "(SELECT id FROM invoices WHERE customer_id = :id)",
            "DELETE FROM invoices WHERE customer_id = :id",
            "DELETE FROM customers WHERE id = :id",
            "DELETE FROM users WHERE id = :uid",
        ):
            db_session.execute(text(stmt), {"id": customer_id, "uid": other_user_id})
        db_session.commit()


@pytest.mark.asyncio
async def test_no_discount_submit_skips_approval(test_client, auth_token, test_customer):
    """无减免单：提交后直接 pending_customer（不进审批节点）"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    gen_req, gen_res = await test_client.post(
        "/api/v1/billing/invoices/generate",
        json={
            "customer_id": customer_id,
            "period_start": "2026-05-01",
            "period_end": "2026-05-31",
            "items": [
                {"device_type": "X", "layer_type": "single", "quantity": 50, "unit_price": 10.00}
            ],
        },
        headers=headers,
    )
    invoice_id = gen_res.json["data"]["id"]

    submit_req, submit_res = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/submit",
        headers=headers,
    )
    assert submit_res.status == 200

    detail_req, detail_res = await test_client.get(
        f"/api/v1/billing/invoices/{invoice_id}",
        headers=headers,
    )
    assert detail_res.json["data"]["status"] == "pending_customer"

    # 无减免单不应出现审批时间
    assert detail_res.json["data"]["discount_approved_at"] is None


@pytest.mark.asyncio
async def test_delete_invoice(test_client, auth_token, test_customer):
    """测试删除结算单 API"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    # 生成结算单
    gen_req, gen_res = await test_client.post(
        "/api/v1/billing/invoices/generate",
        json={
            "customer_id": customer_id,
            "period_start": "2026-03-01",
            "period_end": "2026-03-31",
            "items": [
                {
                    "device_type": "X",
                    "layer_type": "single",
                    "quantity": 10,
                    "unit_price": 10.00,
                }
            ],
        },
        headers=headers,
    )
    invoice_id = gen_res.json["data"]["id"]

    # 删除
    del_req, del_res = await test_client.delete(
        f"/api/v1/billing/invoices/{invoice_id}",
        headers=headers,
    )

    assert del_res.status == 200
    assert del_res.json["code"] == 0
    assert del_res.json["message"] == "删除成功"


@pytest.mark.asyncio
async def test_delete_invoice_writes_audit_log(test_client, auth_token, test_customer, db_session):
    """删除结算单必须落审计日志（回归 2026-11-10 审计静默丢失事故）

    Invoice 的 total_amount/discount_amount 等是 DECIMAL 列，before 快照若原样
    带进 audit_logs.changes，flush 时 json.dumps 抛 TypeError，而中间件把异常
    吞掉——删除返回 200，审计行却不存在。另需 record_id 正确关联到单据
    （嵌套路径 /billing/invoices/<id> 的 parts[3] 是资源名而非 ID）。
    """
    from sqlalchemy import text

    headers = {"Authorization": f"Bearer {auth_token}"}

    gen_req, gen_res = await test_client.post(
        "/api/v1/billing/invoices/generate",
        json={
            "customer_id": test_customer["id"],
            "period_start": "2026-04-01",
            "period_end": "2026-04-30",
            "items": [
                {
                    "device_type": "X",
                    "layer_type": "single",
                    "quantity": 10,
                    "unit_price": 10.00,
                }
            ],
        },
        headers=headers,
    )
    invoice_id = gen_res.json["data"]["id"]

    del_req, del_res = await test_client.delete(
        f"/api/v1/billing/invoices/{invoice_id}",
        headers=headers,
    )
    assert del_res.status == 200

    audit = db_session.execute(
        text(
            "SELECT action, record_type, record_id, changes FROM audit_logs "
            "WHERE record_id = :id AND action = 'delete' ORDER BY id DESC LIMIT 1"
        ),
        {"id": invoice_id},
    ).first()
    assert audit is not None, "删除结算单未写入审计日志（before 快照含 Decimal 曾致静默失败）"
    assert audit[0] == "delete"
    assert audit[1] == "invoice"
    assert audit[2] == invoice_id
    # DECIMAL 列以十进制文本入库，且能被 JSON 解析回来
    before = audit[3]["before"]
    assert before["invoice_no"] == gen_res.json["data"]["invoice_no"]
    assert Decimal(str(before["total_amount"])) == Decimal(
        str(gen_res.json["data"]["total_amount"])
    )


@pytest.mark.asyncio
@pytest.mark.smoke
async def test_cancel_invoice_success(test_client, auth_token, test_customer):
    """测试取消结算单 API - 成功"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    # 生成结算单（草稿状态）
    gen_req, gen_res = await test_client.post(
        "/api/v1/billing/invoices/generate",
        json={
            "customer_id": customer_id,
            "period_start": "2026-03-01",
            "period_end": "2026-03-31",
            "items": [
                {
                    "device_type": "X",
                    "layer_type": "single",
                    "quantity": 10,
                    "unit_price": 10.00,
                }
            ],
        },
        headers=headers,
    )
    invoice_id = gen_res.json["data"]["id"]

    # 提交到 pending_customer 状态
    await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/submit",
        headers=headers,
    )

    # 取消
    cancel_req, cancel_res = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/cancel",
        headers=headers,
    )

    assert cancel_res.status == 200
    assert cancel_res.json["code"] == 0
    assert "取消成功" in cancel_res.json["message"]

    # 验证状态已更新
    detail_req, detail_res = await test_client.get(
        f"/api/v1/billing/invoices/{invoice_id}",
        headers=headers,
    )
    assert detail_res.json["data"]["status"] == "cancelled"
    assert detail_res.json["data"]["cancelled_at"] is not None


@pytest.mark.asyncio
async def test_cancel_invoice_wrong_state(test_client, auth_token, test_customer_with_balance):
    """测试取消结算单 API - 错误状态

    新流程中 confirm 步骤会自动扣款并进入 completed 状态，
    completed 状态不可取消，因此 cancel 应返回 400。
    """
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer_with_balance["id"]

    # 生成结算单
    gen_req, gen_res = await test_client.post(
        "/api/v1/billing/invoices/generate",
        json={
            "customer_id": customer_id,
            "period_start": "2026-03-01",
            "period_end": "2026-03-31",
            "items": [
                {
                    "device_type": "X",
                    "layer_type": "single",
                    "quantity": 10,
                    "unit_price": 10.00,
                }
            ],
        },
        headers=headers,
    )
    invoice_id = gen_res.json["data"]["id"]

    # 提交并确认（confirm 自动扣款 -> completed）
    submit_req, submit_res = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/submit",
        headers=headers,
    )
    assert submit_res.status == 200, f"Submit failed: {submit_res.json}"

    confirm_req, confirm_res = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/confirm",
        headers=headers,
    )
    assert confirm_res.status == 200, f"Confirm failed: {confirm_res.json}"

    # 验证状态已变为 completed（confirm 自动完成扣款）
    detail_req, detail_res = await test_client.get(
        f"/api/v1/billing/invoices/{invoice_id}",
        headers=headers,
    )
    assert detail_res.json["data"]["status"] == "completed"

    # 尝试取消（应该失败）
    cancel_req, cancel_res = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/cancel",
        headers=headers,
    )

    assert cancel_res.status == 400
    assert cancel_res.json["code"] == 40001
    assert "不能取消" in cancel_res.json["message"]


@pytest.mark.asyncio
async def test_get_recharge_records(test_client, auth_token, test_customer_with_balance):
    """测试获取充值记录 API"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer_with_balance["id"]

    request, response = await test_client.get(
        f"/api/v1/billing/recharge-records?customer_id={customer_id}",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert "list" in data["data"]


@pytest.mark.asyncio
async def test_get_consumption_records(test_client, auth_token):
    """测试获取消费记录 API"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    request, response = await test_client.get(
        "/api/v1/billing/consumption-records",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert data["code"] == 0
    assert "list" in data["data"]


@pytest.mark.asyncio
async def test_get_pricing_rules(test_client, auth_token):
    """测试获取定价规则 API（分页格式）"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    request, response = await test_client.get(
        "/api/v1/billing/pricing-rules",
        headers=headers,
    )

    assert response.status == 200
    data = response.json
    assert "list" in data["data"]
    assert "total" in data["data"]
    assert isinstance(data["data"]["list"], list)


@pytest.mark.asyncio
async def test_create_pricing_rule(test_client, auth_token):
    """测试创建定价规则 API"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    request, response = await test_client.post(
        "/api/v1/billing/pricing-rules",
        json={
            "device_type": "X",
            "pricing_type": "fixed",
            "unit_price": 10.00,
            "effective_date": "2026-04-01",
            "expiry_date": "2026-12-31",
        },
        headers=headers,
    )

    assert response.status == 201
    data = response.json
    assert data["code"] == 0
    assert data["message"] == "创建成功"
    assert data["data"]["device_type"] == "X"
    assert data["data"]["pricing_type"] == "fixed"


@pytest.fixture
def pricing_rule_customer(db_session):
    """创建独立客户供定价规则写入用例使用（返回 customer_id）

    必须真实落库：定价规则对 customers 有外键约束，凭空构造的 id 会在写库时报 500。
    独立客户同时避免与其他用例的规则发生同客户重叠冲突。
    """
    customer_id = _unique_customer_id(99000)
    db_session.execute(
        text("DELETE FROM pricing_rules WHERE customer_id = :id"), {"id": customer_id}
    )
    db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": customer_id})
    db_session.execute(
        text(
            """
            INSERT INTO customers (id, company_id, name, account_type,
                                   settlement_cycle, settlement_type,
                                   created_at, updated_at)
            VALUES (:id, :cid, :name, 'enterprise', 'monthly', 'prepaid', NOW(), NOW())
            """
        ),
        {"id": customer_id, "cid": customer_id, "name": f"首档校验客户_{customer_id}"},
    )
    db_session.commit()

    try:
        yield customer_id
    finally:
        db_session.execute(
            text("DELETE FROM pricing_rules WHERE customer_id = :id"), {"id": customer_id}
        )
        db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": customer_id})
        db_session.commit()


@pytest.mark.asyncio
async def test_create_pricing_rule_rejects_non_zero_first_tier_min(
    test_client, auth_token, pricing_rule_customer
):
    """创建定价规则：首档 min 非 0 返回 40001

    首档起点非 0 时计费语义不明确：`cost_calc._calc_tiered` 不减去该偏移，超档用量会落到
    更便宜的下一档（静默少收），单档无上界时 min 更是完全不参与计算。写入侧必须拒绝，
    否则脏规则落库后由结算阶段静默承担。
    """
    headers = {"Authorization": f"Bearer {auth_token}"}

    request, response = await test_client.post(
        "/api/v1/billing/pricing-rules",
        json={
            "customer_id": pricing_rule_customer,
            "device_type": "X",
            "pricing_type": "tiered",
            "tiers": [
                {"min": 5, "max": 100, "price": 10},
                {"min": 101, "max": None, "price": 8},
            ],
            "effective_date": "2026-07-01",
        },
        headers=headers,
    )

    assert response.status == 400
    assert response.json["code"] == 40001
    assert "首档阶梯 min 必须为 0" in response.json["message"]


@pytest.mark.asyncio
async def test_update_pricing_rule_rejects_non_zero_first_tier_min(
    test_client, auth_token, db_session, pricing_rule_customer
):
    """更新定价规则：首档 min 非 0 同样被拒绝，且原规则未被改写"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    _request, created = await test_client.post(
        "/api/v1/billing/pricing-rules",
        json={
            "customer_id": pricing_rule_customer,
            "device_type": "X",
            "layer_type": "single",
            "pricing_type": "tiered",
            "tiers": [
                {"min": 0, "max": 100, "price": 10},
                {"min": 101, "max": None, "price": 8},
            ],
            "effective_date": "2026-08-01",
        },
        headers=headers,
    )
    assert created.status == 201, f"创建规则失败: {created.json}"
    rule_id = created.json["data"]["id"]

    _request, response = await test_client.put(
        f"/api/v1/billing/pricing-rules/{rule_id}",
        json={"tiers": [{"min": 5, "max": None, "price": 10}]},
        headers=headers,
    )

    assert response.status == 400
    assert response.json["code"] == 40001
    assert "首档阶梯 min 必须为 0" in response.json["message"]

    # 拒绝必须发生在落库前：原规则仍保持合法形态
    stored = db_session.execute(
        text("SELECT tiers FROM pricing_rules WHERE id = :id"), {"id": rule_id}
    ).scalar()
    assert stored is not None
    assert stored[0]["min"] == 0
    assert stored[0]["max"] == 100


@pytest.mark.asyncio
async def test_pricing_rule_list_dates_round_trip_to_edit(
    test_client, auth_token, db_session, pricing_rule_customer
):
    """计费规则编辑回填契约：列表输出的日期必须能原样回灌编辑接口

    DB 里 effective_date 存的是 UTC 时刻（CST 当日 00:00 -> UTC 前一日 16:00）。
    列表若用 isoformat() 输出，前端编辑弹窗会把 "2026-03-31T16:00:00+00:00" 回填进
    日期选择器并原样提交，而 check-conflict / PUT 用 date.fromisoformat() 解析（只接受
    "YYYY-MM-DD"），于是改任何字段（如单价）都报「参数格式错误」。列表必须按 CST
    日期串输出，保证「列表 → 编辑提交」往返闭合。
    """
    headers = {"Authorization": f"Bearer {auth_token}"}

    _request, created = await test_client.post(
        "/api/v1/billing/pricing-rules",
        json={
            "customer_id": pricing_rule_customer,
            "device_type": "X",
            "layer_type": "single",
            "pricing_type": "fixed",
            "unit_price": 10.0,
            "effective_date": "2026-04-01",
            "expiry_date": "2026-12-31",
        },
        headers=headers,
    )
    assert created.status == 201, created.json
    rule_id = created.json["data"]["id"]

    _request, listed = await test_client.get(
        "/api/v1/billing/pricing-rules",
        params={"customer_id": pricing_rule_customer},
        headers=headers,
    )
    assert listed.status == 200
    rule = next(r for r in listed.json["data"]["list"] if r["id"] == rule_id)
    assert rule["effective_date"] == "2026-04-01"
    assert rule["expiry_date"] == "2026-12-31"

    # 前端编辑流程：先冲突检查，再提交（单价 10 -> 12.5），日期一律原样回填
    _request, conflict = await test_client.get(
        "/api/v1/billing/pricing-rules/check-conflict",
        params={
            "customer_id": pricing_rule_customer,
            "pricing_type": rule["pricing_type"],
            "device_type": rule["device_type"],
            "layer_type": rule["layer_type"],
            "effective_date": rule["effective_date"],
            "expiry_date": rule["expiry_date"],
            "exclude_id": rule_id,
        },
        headers=headers,
    )
    assert conflict.status == 200, conflict.json
    assert conflict.json["data"]["has_conflict"] is False

    _request, updated = await test_client.put(
        f"/api/v1/billing/pricing-rules/{rule_id}",
        json={
            "customer_id": pricing_rule_customer,
            "device_type": rule["device_type"],
            "layer_type": rule["layer_type"],
            "pricing_type": rule["pricing_type"],
            "unit_price": 12.5,
            "effective_date": rule["effective_date"],
            "expiry_date": rule["expiry_date"],
        },
        headers=headers,
    )
    assert updated.status == 200, updated.json

    # 有效期往返闭合：仍是 CST 2026-04-01（UTC 2026-03-31T16:00）
    stored = db_session.execute(
        text("SELECT unit_price, effective_date FROM pricing_rules WHERE id = :id"),
        {"id": rule_id},
    ).fetchone()
    assert float(stored[0]) == 12.5
    assert stored[1] == local_date_to_utc_start("2026-04-01")


@pytest.mark.asyncio
async def test_update_pricing_rule_changes_customer(
    test_client, auth_token, db_session, pricing_rule_customer
):
    """编辑弹窗改「客户名称」必须真正落库，并被目标客户的冲突校验约束

    回归：update_pricing_rule 的可更新字段白名单缺 customer_id，前端（PricingRuleModal
    客户选择器）提交了却被静默丢弃，接口仍返回「更新成功」。
    """
    headers = {"Authorization": f"Bearer {auth_token}"}
    target_customer_id = _unique_customer_id(88000)
    db_session.execute(
        text("DELETE FROM pricing_rules WHERE customer_id = :id"), {"id": target_customer_id}
    )
    db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": target_customer_id})
    db_session.execute(
        text(
            """
            INSERT INTO customers (id, company_id, name, account_type,
                                   settlement_cycle, settlement_type,
                                   created_at, updated_at)
            VALUES (:id, :cid, :name, 'enterprise', 'monthly', 'prepaid', NOW(), NOW())
            """
        ),
        {
            "id": target_customer_id,
            "cid": target_customer_id,
            "name": f"改挂目标客户_{target_customer_id}",
        },
    )
    db_session.commit()

    try:
        _request, created = await test_client.post(
            "/api/v1/billing/pricing-rules",
            json={
                "customer_id": pricing_rule_customer,
                "device_type": "Y",
                "layer_type": "single",
                "pricing_type": "fixed",
                "unit_price": 10.0,
                "effective_date": "2026-05-01",
                "expiry_date": "2026-12-31",
            },
            headers=headers,
        )
        assert created.status == 201, created.json
        rule_id = created.json["data"]["id"]

        # 改挂到另一个客户：单价与客户一起提交，客户必须落库
        _request, updated = await test_client.put(
            f"/api/v1/billing/pricing-rules/{rule_id}",
            json={
                "customer_id": target_customer_id,
                "device_type": "Y",
                "layer_type": "single",
                "pricing_type": "fixed",
                "unit_price": 10.0,
                "effective_date": "2026-05-01",
                "expiry_date": "2026-12-31",
            },
            headers=headers,
        )
        assert updated.status == 200, updated.json

        stored = db_session.execute(
            text("SELECT customer_id FROM pricing_rules WHERE id = :id"), {"id": rule_id}
        ).scalar()
        assert stored == target_customer_id

        # 列表归属跟随：只能在新客户下查到
        _request, listed = await test_client.get(
            "/api/v1/billing/pricing-rules",
            params={"customer_id": target_customer_id},
            headers=headers,
        )
        assert listed.status == 200
        assert any(r["id"] == rule_id for r in listed.json["data"]["list"])

        _request, old_listed = await test_client.get(
            "/api/v1/billing/pricing-rules",
            params={"customer_id": pricing_rule_customer},
            headers=headers,
        )
        assert old_listed.status == 200
        assert all(r["id"] != rule_id for r in old_listed.json["data"]["list"])

        # 目标客户已有重叠规则时，改挂必须被拒绝且不落库
        _request, conflict_rule = await test_client.post(
            "/api/v1/billing/pricing-rules",
            json={
                "customer_id": pricing_rule_customer,
                "device_type": "Y",
                "layer_type": "single",
                "pricing_type": "fixed",
                "unit_price": 20.0,
                "effective_date": "2026-06-01",
                "expiry_date": "2026-12-31",
            },
            headers=headers,
        )
        assert conflict_rule.status == 201, conflict_rule.json
        second_rule_id = conflict_rule.json["data"]["id"]

        _request, rejected = await test_client.put(
            f"/api/v1/billing/pricing-rules/{second_rule_id}",
            json={"customer_id": target_customer_id},
            headers=headers,
        )
        assert rejected.status == 400
        assert rejected.json["code"] == 40001

        still_old = db_session.execute(
            text("SELECT customer_id FROM pricing_rules WHERE id = :id"), {"id": second_rule_id}
        ).scalar()
        assert still_old == pricing_rule_customer
    finally:
        db_session.execute(
            text("DELETE FROM pricing_rules WHERE customer_id IN (:a, :b)"),
            {"a": pricing_rule_customer, "b": target_customer_id},
        )
        db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": target_customer_id})
        db_session.commit()


@pytest.mark.asyncio
async def test_pricing_rule_list_returns_company_id(
    test_client, auth_token, db_session, pricing_rule_customer
):
    """列表必须返回 company_id（客户编号）供前端客户ID列展示

    前端客户ID列展示 company_id 而非 DB 内部主键 customer_id（与余额列表口径一致）。
    该 fixture 的 customers 行 id 与 company_id 故意取同值，无法区分两者——
    故此处显式改写 company_id，确保断言真在校验「客户编号」字段本身。
    """
    headers = {"Authorization": f"Bearer {auth_token}"}
    company_id = pricing_rule_customer + 500000
    db_session.execute(
        text("UPDATE customers SET company_id = :cid WHERE id = :id"),
        {"cid": company_id, "id": pricing_rule_customer},
    )
    db_session.commit()

    _request, created = await test_client.post(
        "/api/v1/billing/pricing-rules",
        json={
            "customer_id": pricing_rule_customer,
            "device_type": "X",
            "layer_type": "single",
            "pricing_type": "fixed",
            "unit_price": 10.0,
            "effective_date": "2026-04-01",
        },
        headers=headers,
    )
    assert created.status == 201, created.json
    rule_id = created.json["data"]["id"]

    _request, listed = await test_client.get(
        "/api/v1/billing/pricing-rules",
        params={"customer_id": pricing_rule_customer},
        headers=headers,
    )
    assert listed.status == 200
    rule = next(r for r in listed.json["data"]["list"] if r["id"] == rule_id)
    assert rule["company_id"] == company_id  # 客户编号，非 DB 主键 customer_id
    assert rule["customer_id"] == pricing_rule_customer
    assert rule["customer_name"] == f"首档校验客户_{pricing_rule_customer}"


@pytest.mark.asyncio
async def test_unauthorized_access(test_client):
    """测试未授权访问"""
    request, response = await test_client.get("/api/v1/billing/balances")

    assert response.status in [401, 403]


@pytest.mark.asyncio
async def test_invalid_token(test_client):
    """测试无效 Token"""
    headers = {"Authorization": "Bearer invalid_token_xyz123"}

    request, response = await test_client.get(
        "/api/v1/billing/balances",
        headers=headers,
    )

    assert response.status == 401


# ==================== 定价规则冲突检查测试 ====================


@pytest.mark.asyncio
@pytest.mark.smoke
async def test_check_pricing_rule_conflict_has_conflict(test_client, auth_token, db_session):
    """测试冲突检查 API — 有冲突"""
    # 先创建一个客户（使用子查询获取 manager_id）
    from sqlalchemy import text

    # 获取第一个用户的 ID
    result = db_session.execute(text("SELECT id FROM users LIMIT 1"))
    user_row = result.fetchone()
    manager_id = user_row[0] if user_row else 1

    customer_id = _unique_customer_id(99998)
    company_id = customer_id

    # 清理旧数据
    db_session.execute(
        text("DELETE FROM pricing_rules WHERE customer_id = :id"), {"id": customer_id}
    )
    db_session.execute(
        text("DELETE FROM customer_balances WHERE customer_id = :id"), {"id": customer_id}
    )
    db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": customer_id})
    db_session.commit()

    # 创建客户
    db_session.execute(
        text("""
        INSERT INTO customers (id, company_id, name, account_type,
                               manager_id, settlement_cycle, settlement_type,
                               created_at, updated_at)
        VALUES (:id, :company_id, :name, :account_type,
                :manager_id, :cycle, :type, NOW(), NOW())
        """),
        {
            "id": customer_id,
            "company_id": company_id,
            "name": f"测试客户_{customer_id}",
            "account_type": "enterprise",
            "manager_id": manager_id,
            "cycle": "monthly",
            "type": "prepaid",
        },
    )
    db_session.commit()

    # 先创建一条规则（指定 customer_id）
    create_req, create_resp = await test_client.post(
        "/api/v1/billing/pricing-rules",
        json={
            "customer_id": customer_id,
            "device_type": "X",
            "layer_type": "single",
            "pricing_type": "fixed",
            "unit_price": 10.0,
            "effective_date": "2026-01-01",
            "expiry_date": "2026-12-31",
        },
        headers={"Authorization": f"Bearer {auth_token}"},
    )
    assert create_resp.status == 201, f"创建规则失败: {create_resp.json}"

    # 检查冲突（使用相同的 customer_id, device_type 和 layer_type，但不同时间段）
    check_req, check_resp = await test_client.get(
        "/api/v1/billing/pricing-rules/check-conflict",
        params={
            "customer_id": customer_id,
            "pricing_type": "fixed",
            "device_type": "X",
            "layer_type": "single",
            "effective_date": "2026-06-01",
            "expiry_date": "2026-09-30",
        },
        headers={"Authorization": f"Bearer {auth_token}"},
    )

    assert check_resp.status == 200
    data = check_resp.json
    assert data["code"] == 0
    assert data["data"]["has_conflict"] is True
    assert len(data["data"]["conflicting_rules"]) > 0

    # 清理
    db_session.execute(
        text("DELETE FROM pricing_rules WHERE customer_id = :id"), {"id": customer_id}
    )
    db_session.commit()


@pytest.mark.asyncio
@pytest.mark.smoke
async def test_check_pricing_rule_conflict_no_conflict(test_client, auth_token, db_session):
    """测试冲突检查 API — 无冲突"""
    # 先创建一个客户（使用子查询获取 manager_id）
    from sqlalchemy import text

    # 获取第一个用户的 ID
    result = db_session.execute(text("SELECT id FROM users LIMIT 1"))
    user_row = result.fetchone()
    manager_id = user_row[0] if user_row else 1

    customer_id = _unique_customer_id(99997)
    company_id = customer_id

    # 清理旧数据
    db_session.execute(
        text("DELETE FROM pricing_rules WHERE customer_id = :id"), {"id": customer_id}
    )
    db_session.execute(
        text("DELETE FROM customer_balances WHERE customer_id = :id"), {"id": customer_id}
    )
    db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": customer_id})
    db_session.commit()

    # 创建客户
    db_session.execute(
        text("""
        INSERT INTO customers (id, company_id, name, account_type,
                               manager_id, settlement_cycle, settlement_type,
                               created_at, updated_at)
        VALUES (:id, :company_id, :name, :account_type,
                :manager_id, :cycle, :type, NOW(), NOW())
        """),
        {
            "id": customer_id,
            "company_id": company_id,
            "name": f"测试客户_{customer_id}",
            "account_type": "enterprise",
            "manager_id": manager_id,
            "cycle": "monthly",
            "type": "prepaid",
        },
    )
    db_session.commit()

    response_req, response_resp = await test_client.get(
        "/api/v1/billing/pricing-rules/check-conflict",
        params={
            "customer_id": customer_id,
            "pricing_type": "fixed",
            "device_type": "Y",  # 使用不同的 device_type，确保无冲突
            "layer_type": "single",
            "effective_date": "2027-01-01",
            "expiry_date": "2027-12-31",
        },
        headers={"Authorization": f"Bearer {auth_token}"},
    )

    assert response_resp.status == 200
    data = response_resp.json
    assert data["code"] == 0
    assert data["data"]["has_conflict"] is False
    assert len(data["data"]["conflicting_rules"]) == 0

    # 清理
    db_session.execute(
        text("DELETE FROM pricing_rules WHERE customer_id = :id"), {"id": customer_id}
    )
    db_session.execute(
        text("DELETE FROM customer_balances WHERE customer_id = :id"), {"id": customer_id}
    )
    db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": customer_id})
    db_session.commit()


# ==================== Settlement Account (代扣余额) Integration ====================


@pytest.fixture
async def test_customers_pair(db_session, test_user, worker_id):
    """创建一对测试客户：被结算客户 A + 结算账户客户 B"""
    import random

    wid = worker_id if worker_id != "master" else "local"
    base = int(f"{hash(wid) % 10000:04d}{random.randint(1000, 9999)}")
    ids = {"a": base, "b": base + 1}

    for key, cid in ids.items():
        db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": cid})
        db_session.execute(
            text("""
            INSERT INTO customers (id, company_id, name, account_type,
                                   settlement_cycle, settlement_type,
                                   created_at, updated_at)
            VALUES (:id, :company_id, :name, :account_type,
                    :cycle, :type, NOW(), NOW())
            """),
            {
                "id": cid,
                "company_id": cid,
                "name": f"结算测试客户_{key.upper()}_{cid}",
                "account_type": "enterprise",
                "cycle": "monthly",
                "type": "prepaid",
            },
        )
    db_session.commit()

    yield ids

    for cid in ids.values():
        db_session.execute(
            text(
                "DELETE FROM invoice_items WHERE invoice_id IN "
                "(SELECT id FROM invoices WHERE customer_id = :id)"
            ),
            {"id": cid},
        )
        # 代扣笔的 consumption_records.customer_id 可能是结算账户客户，
        # 须按关联 invoice 删除，否则外键阻塞 invoices 清理
        db_session.execute(
            text(
                "DELETE FROM consumption_records WHERE invoice_id IN "
                "(SELECT id FROM invoices WHERE customer_id = :id)"
            ),
            {"id": cid},
        )
        db_session.execute(
            text("DELETE FROM consumption_records WHERE customer_id = :id"), {"id": cid}
        )
        db_session.execute(text("DELETE FROM invoices WHERE customer_id = :id"), {"id": cid})
        db_session.execute(
            text("DELETE FROM customer_balances WHERE customer_id = :id"), {"id": cid}
        )
        db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": cid})
    db_session.commit()


async def _set_balance(db_session, customer_id: int, total: float, real: float, bonus: float):
    """直接写入客户余额（测试专用）"""
    db_session.execute(
        text("DELETE FROM customer_balances WHERE customer_id = :cid"), {"cid": customer_id}
    )
    db_session.execute(
        text("""
        INSERT INTO customer_balances
            (customer_id, total_amount, real_amount, bonus_amount,
             used_total, used_real, used_bonus, created_at, updated_at)
        VALUES (:cid, :total, :real, :bonus, 0, 0, 0, NOW(), NOW())
        """),
        {"cid": customer_id, "total": total, "real": real, "bonus": bonus},
    )
    db_session.commit()


async def _get_balance(test_client, auth_token, customer_id: int) -> dict:
    req, resp = await test_client.get(
        f"/api/v1/billing/customers/{customer_id}/balance",
        headers={"Authorization": f"Bearer {auth_token}"},
    )
    assert resp.status == 200
    return resp.json["data"]


@pytest.mark.asyncio
async def test_customer_settlement_account_roundtrip(test_client, auth_token, test_customers_pair):
    """客户配置往返：PUT 成功 + GET 返回 id/name；自引用 400"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    a, b = test_customers_pair["a"], test_customers_pair["b"]

    req, resp = await test_client.put(
        f"/api/v1/customers/{a}",
        json={"settlement_account_id": b},
        headers=headers,
    )
    assert resp.status == 200
    assert resp.json["code"] == 0

    req, resp = await test_client.get(
        f"/api/v1/customers/{a}",
        headers=headers,
    )
    assert resp.status == 200
    data = resp.json["data"]
    assert data["settlement_account_id"] == b
    assert data["settlement_account_name"] is not None

    # 自引用拒绝
    req, resp = await test_client.put(
        f"/api/v1/customers/{a}",
        json={"settlement_account_id": a},
        headers=headers,
    )
    assert resp.status == 400

    # 目标不存在拒绝
    req, resp = await test_client.put(
        f"/api/v1/customers/{a}",
        json={"settlement_account_id": 999999999},
        headers=headers,
    )
    assert resp.status == 400


@pytest.mark.asyncio
async def test_generate_invoice_snapshots_settlement_account(
    test_client, auth_token, db_session, test_customers_pair
):
    """生成快照：客户配置结算账户后，生成的结算单详情/列表均含结算账户字段"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    a, b = test_customers_pair["a"], test_customers_pair["b"]

    db_session.execute(
        text("UPDATE customers SET settlement_account_id = :b WHERE id = :a"),
        {"a": a, "b": b},
    )
    db_session.commit()

    req, resp = await test_client.post(
        "/api/v1/billing/invoices/generate",
        json={
            "customer_id": a,
            "period_start": "2026-05-01",
            "period_end": "2026-05-31",
            "items": [
                {"device_type": "X", "layer_type": "single", "quantity": 5, "unit_price": 10}
            ],
        },
        headers=headers,
    )
    assert resp.status == 201
    invoice_id = resp.json["data"]["id"]

    req, resp = await test_client.get(
        f"/api/v1/billing/invoices/{invoice_id}",
        headers=headers,
    )
    assert resp.status == 200
    data = resp.json["data"]
    assert data["settlement_account_id"] == b
    assert data["settlement_account_name"] is not None

    req, resp = await test_client.get(
        "/api/v1/billing/invoices",
        params={"customer_id": a},
        headers=headers,
    )
    assert resp.status == 200
    row = next(i for i in resp.json["data"]["list"] if i["id"] == invoice_id)
    assert row["settlement_account_id"] == b


@pytest.mark.asyncio
async def test_update_invoice_settlement_account_lock_after_confirm(
    test_client, auth_token, db_session, test_customers_pair
):
    """详情修改：审批流中可改；customer_confirmed 后锁定 400"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    a, b = test_customers_pair["a"], test_customers_pair["b"]

    req, resp = await test_client.post(
        "/api/v1/billing/invoices/generate",
        json={
            "customer_id": a,
            "period_start": "2026-06-01",
            "period_end": "2026-06-30",
            "items": [
                {"device_type": "X", "layer_type": "single", "quantity": 5, "unit_price": 10}
            ],
        },
        headers=headers,
    )
    invoice_id = resp.json["data"]["id"]

    # draft 状态可改
    req, resp = await test_client.put(
        f"/api/v1/billing/invoices/{invoice_id}/settlement-account",
        json={"settlement_account_id": b},
        headers=headers,
    )
    assert resp.status == 200
    assert resp.json["data"]["settlement_account_id"] == b

    # 推进到 customer_confirmed
    await test_client.post(f"/api/v1/billing/invoices/{invoice_id}/submit", headers=headers)
    await test_client.post(f"/api/v1/billing/invoices/{invoice_id}/confirm", headers=headers)

    # 客户确认后锁定
    req, resp = await test_client.put(
        f"/api/v1/billing/invoices/{invoice_id}/settlement-account",
        json={"settlement_account_id": None},
        headers=headers,
    )
    assert resp.status == 400
    assert "不可修改" in resp.json["message"]


@pytest.mark.asyncio
async def test_update_invoice_settlement_account_rejects_self_and_missing(
    test_client, auth_token, test_customers_pair
):
    """详情修改：自引用与目标不存在均 400"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    a = test_customers_pair["a"]

    req, resp = await test_client.post(
        "/api/v1/billing/invoices/generate",
        json={
            "customer_id": a,
            "period_start": "2026-07-01",
            "period_end": "2026-07-31",
            "items": [
                {"device_type": "X", "layer_type": "single", "quantity": 5, "unit_price": 10}
            ],
        },
        headers=headers,
    )
    invoice_id = resp.json["data"]["id"]

    req, resp = await test_client.put(
        f"/api/v1/billing/invoices/{invoice_id}/settlement-account",
        json={"settlement_account_id": a},
        headers=headers,
    )
    assert resp.status == 400

    req, resp = await test_client.put(
        f"/api/v1/billing/invoices/{invoice_id}/settlement-account",
        json={"settlement_account_id": 999999999},
        headers=headers,
    )
    assert resp.status == 400


@pytest.mark.asyncio
async def test_deduction_via_settlement_account_e2e(
    test_client, auth_token, db_session, test_customers_pair
):
    """端到端核心：A（结算账户=B）确认后扣 B 余额，A 余额不变；消耗记录双方可见"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    a, b = test_customers_pair["a"], test_customers_pair["b"]

    await _set_balance(db_session, b, 1000.0, 1000.0, 0.0)
    await _set_balance(db_session, a, 500.0, 500.0, 0.0)

    db_session.execute(
        text("UPDATE customers SET settlement_account_id = :b WHERE id = :a"),
        {"a": a, "b": b},
    )
    db_session.commit()

    req, resp = await test_client.post(
        "/api/v1/billing/invoices/generate",
        json={
            "customer_id": a,
            "period_start": "2026-08-01",
            "period_end": "2026-08-31",
            "items": [
                {"device_type": "X", "layer_type": "single", "quantity": 30, "unit_price": 10}
            ],
        },
        headers=headers,
    )
    assert resp.status == 201
    invoice_id = resp.json["data"]["id"]

    await test_client.post(f"/api/v1/billing/invoices/{invoice_id}/submit", headers=headers)
    req, resp = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/confirm", headers=headers
    )
    assert resp.status == 200
    assert resp.json["code"] == 0

    # B 余额减 300，A 余额不变
    bal_b = await _get_balance(test_client, auth_token, b)
    bal_a = await _get_balance(test_client, auth_token, a)
    assert bal_b["total_amount"] == pytest.approx(700.0, abs=0.01)
    assert bal_a["total_amount"] == pytest.approx(500.0, abs=0.01)

    # 消耗记录：被结算客户 A 与结算账户客户 B 均可见该笔
    req, resp = await test_client.get(
        "/api/v1/billing/consumption-records",
        params={"customer_id": a, "page_size": 100},
        headers=headers,
    )
    assert resp.status == 200
    a_records = [r for r in resp.json["data"]["list"] if r["invoice_id"] == invoice_id]
    assert len(a_records) == 1
    assert a_records[0]["customer_id"] == b  # 实际扣款客户是 B

    req, resp = await test_client.get(
        "/api/v1/billing/consumption-records",
        params={"customer_id": b, "page_size": 100},
        headers=headers,
    )
    assert resp.status == 200
    b_records = [r for r in resp.json["data"]["list"] if r["invoice_id"] == invoice_id]
    assert len(b_records) == 1
    assert b_records[0]["customer_id"] == b


@pytest.fixture
async def test_customers_distinct_ids(db_session, test_user, worker_id):
    """id != company_id 的测试客户对：用于区分内部主键与外部编号的断言"""
    import random

    wid = worker_id if worker_id != "local" and worker_id != "master" else "local"
    base = int(f"{hash(wid) % 10000:04d}{random.randint(1000, 9999)}")
    # id 与 company_id 显式错开：真实生产中 id != company_id，
    # 旧 fixture id == company_id 会掩盖「字段名 vs 值」类 bug
    ids = {"a": base, "b": base + 1}
    companies = {"a": base + 100000, "b": base + 100001}

    for key, cid in ids.items():
        db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": cid})
        db_session.execute(
            text("""
            INSERT INTO customers (id, company_id, name, account_type,
                                   settlement_cycle, settlement_type,
                                   created_at, updated_at)
            VALUES (:id, :company_id, :name, :account_type,
                    :cycle, :type, NOW(), NOW())
            """),
            {
                "id": cid,
                "company_id": companies[key],
                "name": f"编号区分测试客户_{key.upper()}_{cid}",
                "account_type": "enterprise",
                "cycle": "monthly",
                "type": "prepaid",
            },
        )
    db_session.commit()

    yield {**ids, "a_company": companies["a"], "b_company": companies["b"]}

    for cid in ids.values():
        db_session.execute(
            text(
                "DELETE FROM invoice_items WHERE invoice_id IN "
                "(SELECT id FROM invoices WHERE customer_id = :id)"
            ),
            {"id": cid},
        )
        db_session.execute(
            text(
                "DELETE FROM consumption_records WHERE invoice_id IN "
                "(SELECT id FROM invoices WHERE customer_id = :id)"
            ),
            {"id": cid},
        )
        db_session.execute(
            text("DELETE FROM consumption_records WHERE customer_id = :id"), {"id": cid}
        )
        db_session.execute(text("DELETE FROM invoices WHERE customer_id = :id"), {"id": cid})
        db_session.execute(
            text("DELETE FROM customer_balances WHERE customer_id = :id"), {"id": cid}
        )
        db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": cid})
    db_session.commit()


@pytest.mark.asyncio
async def test_consumption_record_actual_company_id(
    test_client, auth_token, db_session, test_customers_distinct_ids
):
    """代扣场景：actual_company_id 返回结算账户客户的外部编号 company_id（非 PK）"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    a, b = test_customers_distinct_ids["a"], test_customers_distinct_ids["b"]
    a_company = test_customers_distinct_ids["a_company"]
    b_company = test_customers_distinct_ids["b_company"]
    assert a != a_company and b != b_company  # 前提：id 与 company_id 可区分

    await _set_balance(db_session, b, 1000.0, 1000.0, 0.0)
    await _set_balance(db_session, a, 500.0, 500.0, 0.0)

    db_session.execute(
        text("UPDATE customers SET settlement_account_id = :b WHERE id = :a"),
        {"a": a, "b": b},
    )
    db_session.commit()

    req, resp = await test_client.post(
        "/api/v1/billing/invoices/generate",
        json={
            "customer_id": a,
            "period_start": "2026-09-01",
            "period_end": "2026-09-30",
            "items": [
                {"device_type": "X", "layer_type": "single", "quantity": 30, "unit_price": 10}
            ],
        },
        headers=headers,
    )
    assert resp.status == 201
    invoice_id = resp.json["data"]["id"]

    await test_client.post(f"/api/v1/billing/invoices/{invoice_id}/submit", headers=headers)
    req, resp = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/confirm", headers=headers
    )
    assert resp.status == 200
    assert resp.json["code"] == 0

    req, resp = await test_client.get(
        "/api/v1/billing/consumption-records",
        params={"customer_id": a, "page_size": 100},
        headers=headers,
    )
    assert resp.status == 200
    records = [r for r in resp.json["data"]["list"] if r["invoice_id"] == invoice_id]
    assert len(records) == 1
    record = records[0]

    # 实际扣款客户是结算账户 B：name 与外部编号
    assert record["customer_id"] == b
    assert record["actual_customer_name"] == f"编号区分测试客户_B_{b}"
    assert record["actual_company_id"] == b_company  # 外部编号，非 PK b
    assert "actual_customer_id" not in record  # 旧键已移除


@pytest.mark.asyncio
async def test_get_invoices_filter_by_managers(test_client, auth_token, db_session):
    """测试结算单列表按运营/销售经理筛选"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    cid_a = _unique_customer_id(97000)
    cid_b = _unique_customer_id(97500)
    manager_a, sales_a = _unique_customer_id(97100), _unique_customer_id(97200)
    manager_b, sales_b = _unique_customer_id(97300), _unique_customer_id(97400)

    # 4 个经理用户 + 2 个客户
    for uid in (manager_a, sales_a, manager_b, sales_b):
        db_session.execute(text("DELETE FROM users WHERE id = :id"), {"id": uid})
        db_session.execute(
            text("""
            INSERT INTO users (id, username, password_hash, real_name, is_active,
                               created_at, updated_at)
            VALUES (:id, :username, 'x', :name, TRUE, NOW(), NOW())
            """),
            {"id": uid, "username": f"mgr_{uid}", "name": f"经理{uid}"},
        )
    for cid, mgr, sales in [(cid_a, manager_a, sales_a), (cid_b, manager_b, sales_b)]:
        db_session.execute(text("DELETE FROM invoices WHERE customer_id = :id"), {"id": cid})
        db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": cid})
        db_session.execute(
            text("""
            INSERT INTO customers (id, company_id, name, account_type,
                                   settlement_cycle, settlement_type,
                                   manager_id, sales_manager_id,
                                   created_at, updated_at)
            VALUES (:id, :company_id, :name, 'enterprise', 'monthly', 'prepaid',
                    :mgr, :sales, NOW(), NOW())
            """),
            {
                "id": cid,
                "company_id": cid,
                "name": f"经理筛选_{cid}",
                "mgr": mgr,
                "sales": sales,
            },
        )
        db_session.execute(
            text("""
            INSERT INTO invoices (invoice_no, customer_id, period_start, period_end,
                                  total_amount, discount_amount, status, is_auto_generated,
                                  detail_file_status, created_at, updated_at)
            VALUES (:no, :cid, '2026-01-01', '2026-01-31', 100, 0, 'draft', FALSE,
                    'pending', NOW(), NOW())
            """),
            {"no": f"INV-MGR-{uuid.uuid4().hex[:8]}", "cid": cid},
        )
    db_session.commit()

    try:

        async def _fetch(**params):
            query = "&".join(f"{k}={v}" for k, v in params.items())
            _request, response = await test_client.get(
                f"/api/v1/billing/invoices?{query}",
                headers=headers,
            )
            assert response.status == 200
            assert response.json["code"] == 0
            return response.json["data"]

        # 运营经理筛选：仅含客户A
        data = await _fetch(manager_id=manager_a)
        customer_ids = [item["customer_id"] for item in data["list"]]
        assert cid_a in customer_ids
        assert cid_b not in customer_ids

        # 销售经理筛选：仅含客户B
        data = await _fetch(sales_manager_id=sales_b)
        customer_ids = [item["customer_id"] for item in data["list"]]
        assert cid_b in customer_ids
        assert cid_a not in customer_ids

        # 组合筛选：互斥条件应为空
        data = await _fetch(manager_id=manager_a, sales_manager_id=sales_b)
        assert data["list"] == []
    finally:
        for cid in (cid_a, cid_b):
            db_session.execute(
                text(
                    "DELETE FROM invoice_items WHERE invoice_id IN "
                    "(SELECT id FROM invoices WHERE customer_id = :id)"
                ),
                {"id": cid},
            )
            db_session.execute(text("DELETE FROM invoices WHERE customer_id = :id"), {"id": cid})
            db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": cid})
        for uid in (manager_a, sales_a, manager_b, sales_b):
            db_session.execute(text("DELETE FROM users WHERE id = :id"), {"id": uid})
        db_session.commit()


@pytest.mark.asyncio
async def test_batch_submit_cancel_delete_invoices(test_client, auth_token, db_session):
    """测试结算单批量提交/取消/删除端点"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    cid = _unique_customer_id(98000)
    db_session.execute(text("DELETE FROM invoices WHERE customer_id = :id"), {"id": cid})
    db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": cid})
    db_session.execute(
        text("""
        INSERT INTO customers (id, company_id, name, account_type,
                               settlement_cycle, settlement_type,
                               created_at, updated_at)
        VALUES (:id, :company_id, :name, 'enterprise', 'monthly', 'prepaid', NOW(), NOW())
        """),
        {"id": cid, "company_id": cid, "name": f"批量操作_{cid}"},
    )
    db_session.commit()

    invoice_ids = []
    try:
        # 3 张 draft + 1 张 pending_ops（提交时应被跳过）
        for i, status in enumerate(["draft", "draft", "draft", "pending_ops"]):
            result = db_session.execute(
                text("""
                INSERT INTO invoices (invoice_no, customer_id, period_start, period_end,
                                      total_amount, discount_amount, status, is_auto_generated,
                                      detail_file_status, created_at, updated_at)
                VALUES (:no, :cid, '2026-01-01', '2026-01-31', 100, 0, :status, FALSE,
                        'pending', NOW(), NOW())
                RETURNING id
                """),
                {
                    "no": f"INV-BATCH-{uuid.uuid4().hex[:8]}",
                    "cid": cid,
                    "status": status,
                },
            )
            invoice_ids.append(result.scalar())
        db_session.commit()

        # 批量提交：3 success + 1 skipped
        _req, resp = await test_client.post(
            "/api/v1/billing/invoices/batch-submit",
            json={"ids": invoice_ids},
            headers=headers,
        )
        assert resp.status == 200
        assert resp.json["code"] == 0
        data = resp.json["data"]
        assert data["success_count"] == 3
        assert len(data["skipped"]) == 1
        assert data["skipped"][0]["id"] == invoice_ids[3]

        # 批量取消：3 张已提交的可取消成功
        _req, resp = await test_client.post(
            "/api/v1/billing/invoices/batch-cancel",
            json={"ids": invoice_ids[:3]},
            headers=headers,
        )
        assert resp.status == 200
        assert resp.json["data"]["success_count"] == 3

        # 批量删除：软删全部 4 张
        _req, resp = await test_client.post(
            "/api/v1/billing/invoices/batch-delete",
            json={"ids": invoice_ids},
            headers=headers,
        )
        assert resp.status == 200
        assert resp.json["data"]["success_count"] == 4

        remaining = db_session.execute(
            text("SELECT COUNT(*) FROM invoices WHERE customer_id = :id AND deleted_at IS NULL"),
            {"id": cid},
        ).scalar()
        assert remaining == 0
    finally:
        db_session.execute(
            text(
                "DELETE FROM invoice_items WHERE invoice_id IN "
                "(SELECT id FROM invoices WHERE customer_id = :id)"
            ),
            {"id": cid},
        )
        db_session.execute(text("DELETE FROM invoices WHERE customer_id = :id"), {"id": cid})
        db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": cid})
        db_session.commit()


@pytest.mark.asyncio
async def test_get_invoice_detail_logs_counts_and_default_filter(
    test_client, auth_token, db_session
):
    """测试明细文件生成日志：默认过滤 completed + counts 统计 + status 精筛"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    cid = _unique_customer_id(98500)
    db_session.execute(text("DELETE FROM invoices WHERE customer_id = :id"), {"id": cid})
    db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": cid})
    db_session.execute(
        text("""
        INSERT INTO customers (id, company_id, name, account_type,
                               settlement_cycle, settlement_type,
                               created_at, updated_at)
        VALUES (:id, :company_id, :name, 'enterprise', 'monthly', 'prepaid', NOW(), NOW())
        """),
        {"id": cid, "company_id": cid, "name": f"明细状态_{cid}"},
    )
    db_session.commit()

    try:
        # pending / failed / completed 各一张
        for file_status in ("pending", "failed", "completed"):
            db_session.execute(
                text("""
                INSERT INTO invoices (invoice_no, customer_id, period_start, period_end,
                                      total_amount, discount_amount, status, is_auto_generated,
                                      detail_file_status, created_at, updated_at)
                VALUES (:no, :cid, '2026-01-01', '2026-01-31', 100, 0, 'draft', FALSE,
                        :fs, NOW(), NOW())
                """),
                {
                    "no": f"INV-LOG-{uuid.uuid4().hex[:8]}",
                    "cid": cid,
                    "fs": file_status,
                },
            )
        db_session.commit()

        _req, resp = await test_client.get(
            "/api/v1/billing/invoices/detail-logs",
            params={"customer_id": cid},
            headers=headers,
        )
        assert resp.status == 200
        data = resp.json["data"]
        # 默认过滤：不含 completed
        assert all(item["detail_file_status"] != "completed" for item in data["list"])
        # counts：各状态统计正确（不受 status_filter 影响）
        assert data["counts"]["pending"] == 1
        assert data["counts"]["failed"] == 1
        assert data["counts"]["completed"] == 1

        # status=failed 精筛：仅失败
        _req, resp = await test_client.get(
            "/api/v1/billing/invoices/detail-logs",
            params={"customer_id": cid, "status": "failed"},
            headers=headers,
        )
        assert resp.status == 200
        data = resp.json["data"]
        assert len(data["list"]) == 1
        assert data["list"][0]["detail_file_status"] == "failed"

        # status=completed 显式查看：仅完成
        _req, resp = await test_client.get(
            "/api/v1/billing/invoices/detail-logs",
            params={"customer_id": cid, "status": "completed"},
            headers=headers,
        )
        assert resp.status == 200
        data = resp.json["data"]
        assert len(data["list"]) == 1
        assert data["list"][0]["detail_file_status"] == "completed"
    finally:
        db_session.execute(text("DELETE FROM invoices WHERE customer_id = :id"), {"id": cid})
        db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": cid})
        db_session.commit()


@pytest.mark.asyncio
async def test_regenerate_detail_batch(test_client, auth_token, db_session):
    """测试批量重新生成明细文件端点：triggered 计数 + 不存在单条计入 failed"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    cid = _unique_customer_id(99000)
    db_session.execute(text("DELETE FROM invoices WHERE customer_id = :id"), {"id": cid})
    db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": cid})
    db_session.execute(
        text("""
        INSERT INTO customers (id, company_id, name, account_type,
                               settlement_cycle, settlement_type,
                               created_at, updated_at)
        VALUES (:id, :company_id, :name, 'enterprise', 'monthly', 'prepaid', NOW(), NOW())
        """),
        {"id": cid, "company_id": cid, "name": f"批量重生成_{cid}"},
    )
    db_session.commit()

    try:
        result = db_session.execute(
            text("""
            INSERT INTO invoices (invoice_no, customer_id, period_start, period_end,
                                  total_amount, discount_amount, status, is_auto_generated,
                                  detail_file_status, created_at, updated_at)
            VALUES (:no, :cid, '2026-01-01', '2026-01-31', 100, 0, 'draft', FALSE,
                    'failed', NOW(), NOW())
            RETURNING id
            """),
            {"no": f"INV-REGEN-{uuid.uuid4().hex[:8]}", "cid": cid},
        )
        invoice_id = result.scalar()
        db_session.commit()

        missing_id = invoice_id + 100000
        _req, resp = await test_client.post(
            "/api/v1/billing/invoices/regenerate-detail-batch",
            json={"ids": [invoice_id, missing_id]},
            headers=headers,
        )
        assert resp.status == 200
        assert resp.json["code"] == 0
        data = resp.json["data"]
        assert data["triggered"] == 1
        assert len(data["failed"]) == 1
        assert data["failed"][0]["id"] == missing_id

        # 状态被重置为 pending
        status = db_session.execute(
            text("SELECT detail_file_status FROM invoices WHERE id = :id"), {"id": invoice_id}
        ).scalar()
        assert status == "pending"
    finally:
        db_session.execute(text("DELETE FROM invoices WHERE customer_id = :id"), {"id": cid})
        db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": cid})
        db_session.commit()


@pytest.mark.asyncio
async def test_batch_download_detail_meta(test_client, auth_token, db_session):
    """测试批量下载明细元数据端点：字段完整 + 未完成/不存在 id 不在结果中"""
    headers = {"Authorization": f"Bearer {auth_token}"}

    cid = _unique_customer_id(99100)
    db_session.execute(text("DELETE FROM invoices WHERE customer_id = :id"), {"id": cid})
    db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": cid})
    db_session.execute(
        text("""
        INSERT INTO customers (id, company_id, name, account_type,
                               settlement_cycle, settlement_type,
                               created_at, updated_at)
        VALUES (:id, :company_id, :name, 'enterprise', 'monthly', 'prepaid', NOW(), NOW())
        """),
        {"id": cid, "company_id": cid, "name": f"批量下载元数据_{cid}"},
    )
    db_session.commit()

    try:
        invoice_ids: list[int] = []
        for i, fs in enumerate(["completed", "pending", "failed"]):
            result = db_session.execute(
                text("""
                INSERT INTO invoices (invoice_no, customer_id, period_start, period_end,
                                      total_amount, discount_amount, status, is_auto_generated,
                                      detail_file_status, created_at, updated_at)
                VALUES (:no, :cid, '2026-01-01', '2026-01-31', 100, 0, 'draft', FALSE,
                        :fs, NOW(), NOW())
                RETURNING id
                """),
                {"no": f"INV-DLMETA-{i}-{uuid.uuid4().hex[:6]}", "cid": cid, "fs": fs},
            )
            invoice_ids.append(result.scalar())
        db_session.commit()

        # admin 有 customers:view_all，可见范围内全部返回（含未完成），仅过滤不存在的 id
        missing_id = invoice_ids[0] + 100000
        _req, resp = await test_client.post(
            "/api/v1/billing/invoices/batch-download-detail",
            json={"ids": invoice_ids + [missing_id]},
            headers=headers,
        )
        assert resp.status == 200
        assert resp.json["code"] == 0
        rows = resp.json["data"]["list"]
        by_id = {row["id"]: row for row in rows}
        assert set(by_id) == set(invoice_ids)
        assert missing_id not in by_id

        # 字段完整：命名所需 invoice_no / customer_name + 状态回退
        completed_row = by_id[invoice_ids[0]]
        assert completed_row["invoice_no"].startswith("INV-DLMETA-0-")
        assert completed_row["customer_name"] == f"批量下载元数据_{cid}"
        assert completed_row["customer_id"] == cid
        assert completed_row["detail_file_status"] == "completed"
        assert by_id[invoice_ids[1]]["detail_file_status"] == "pending"
        assert by_id[invoice_ids[2]]["detail_file_status"] == "failed"

        # 空 ids → 400
        _req, resp = await test_client.post(
            "/api/v1/billing/invoices/batch-download-detail",
            json={"ids": []},
            headers=headers,
        )
        assert resp.status == 400
        assert resp.json["code"] == 40004

        # 已软删的结算单不出现在结果中
        db_session.execute(
            text("UPDATE invoices SET deleted_at = NOW() WHERE id = :id"), {"id": invoice_ids[0]}
        )
        db_session.commit()
        _req, resp = await test_client.post(
            "/api/v1/billing/invoices/batch-download-detail",
            json={"ids": invoice_ids},
            headers=headers,
        )
        assert resp.status == 200
        assert invoice_ids[0] not in {row["id"] for row in resp.json["data"]["list"]}
    finally:
        db_session.execute(text("DELETE FROM invoices WHERE customer_id = :id"), {"id": cid})
        db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": cid})
        db_session.commit()


@pytest.mark.asyncio
async def test_batch_download_detail_meta_scope(test_client, db_session):
    """无 customers:view_all 的经理只能下载自己负责客户的结算单元数据"""
    from unittest.mock import AsyncMock

    from app.cache import permissions as perm_module
    from app.services.auth import AuthService

    password = "scope123456"
    password_hash = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()

    uid_mine = None
    uid_other = None
    cid_mine = _unique_customer_id(99200)
    cid_other = _unique_customer_id(99300)
    db_session.execute(
        text("DELETE FROM invoices WHERE customer_id IN (:a, :b)"), {"a": cid_mine, "b": cid_other}
    )
    db_session.execute(
        text("DELETE FROM customers WHERE id IN (:a, :b)"), {"a": cid_mine, "b": cid_other}
    )
    for username in ("scope_dl_mine", "scope_dl_other"):
        db_session.execute(text("DELETE FROM users WHERE username = :u"), {"u": username})
    db_session.commit()

    try:
        for username, email in (
            ("scope_dl_mine", "dl_mine@example.com"),
            ("scope_dl_other", "dl_other@example.com"),
        ):
            db_session.execute(
                text("""
                INSERT INTO users (username, password_hash, email, is_active, created_at)
                VALUES (:username, :password_hash, :email, :is_active, NOW())
                """),
                {
                    "username": username,
                    "password_hash": password_hash,
                    "email": email,
                    "is_active": True,
                },
            )
        db_session.commit()
        uid_mine = db_session.execute(
            text("SELECT id FROM users WHERE username = 'scope_dl_mine'")
        ).scalar_one()
        uid_other = db_session.execute(
            text("SELECT id FROM users WHERE username = 'scope_dl_other'")
        ).scalar_one()

        for cid, uid in ((cid_mine, uid_mine), (cid_other, uid_other)):
            db_session.execute(
                text("""
                INSERT INTO customers (id, company_id, name, account_type,
                                       settlement_cycle, settlement_type, manager_id,
                                       created_at, updated_at)
                VALUES (:id, :company_id, :name, 'enterprise', 'monthly', 'prepaid',
                        :mgr, NOW(), NOW())
                """),
                {"id": cid, "company_id": cid, "name": f"下载范围_{cid}", "mgr": uid},
            )
        db_session.commit()

        invoice_ids: list[int] = []
        for cid in (cid_mine, cid_other):
            result = db_session.execute(
                text("""
                INSERT INTO invoices (invoice_no, customer_id, period_start, period_end,
                                      total_amount, discount_amount, status, is_auto_generated,
                                      detail_file_status, created_at, updated_at)
                VALUES (:no, :cid, '2026-01-01', '2026-01-31', 100, 0, 'draft', FALSE,
                        'completed', NOW(), NOW())
                RETURNING id
                """),
                {"no": f"INV-DLSCOPE-{uuid.uuid4().hex[:8]}", "cid": cid},
            )
            invoice_ids.append(result.scalar())
        db_session.commit()

        token = AuthService.create_access_token(
            user_id=uid_mine, username="scope_dl_mine", roles=[]
        )

        # patch 权限缓存：仅有 billing:view + customers:view，无 customers:view_all
        original_get = perm_module.permission_cache.get_permissions
        perm_module.permission_cache.get_permissions = AsyncMock(
            return_value={"customers:view", "billing:view"}
        )
        try:
            _req, resp = await test_client.post(
                "/api/v1/billing/invoices/batch-download-detail",
                json={"ids": invoice_ids},
                headers={"Authorization": f"Bearer {token}"},
            )
            assert resp.status == 200
            rows = resp.json["data"]["list"]
            # 只能看到自己负责客户的结算单（含客户名，outerjoin 生效）
            assert [row["id"] for row in rows] == [invoice_ids[0]]
            assert rows[0]["customer_name"] == f"下载范围_{cid_mine}"
            assert rows[0]["detail_file_status"] == "completed"
        finally:
            perm_module.permission_cache.get_permissions = original_get
    finally:
        db_session.execute(
            text("DELETE FROM invoices WHERE customer_id IN (:a, :b)"),
            {"a": cid_mine, "b": cid_other},
        )
        db_session.execute(
            text("DELETE FROM customers WHERE id IN (:a, :b)"), {"a": cid_mine, "b": cid_other}
        )
        # 审计中间件会按 user_id 记录访问日志，先清引用再删用户（外键约束）
        db_session.execute(
            text("DELETE FROM audit_logs WHERE user_id IN (:a, :b)"),
            {"a": uid_mine, "b": uid_other},
        )
        db_session.execute(
            text("DELETE FROM users WHERE username IN (:a, :b)"),
            {"a": "scope_dl_mine", "b": "scope_dl_other"},
        )
        db_session.commit()


@pytest.mark.asyncio
async def test_generate_batch_triggers_detail_generation(
    test_client, auth_token, db_session, monkeypatch
):
    """批量生成必须为每张结算单触发明细异步生成（回归：key 名误用导致任务从未入队）

    历史 bug：route 从 generated 项取 "id"，而 service 返回的键名是 "invoice_id"，
    inv_id 恒为 None，任务从未 add_job，全部结算单卡在 pending。
    """
    from app.routes.billing import invoices as invoices_route

    headers = {"Authorization": f"Bearer {auth_token}"}

    cid = _unique_customer_id(99500)
    db_session.execute(text("DELETE FROM invoices WHERE customer_id = :id"), {"id": cid})
    db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": cid})
    db_session.execute(
        text("""
        INSERT INTO customers (id, company_id, name, account_type,
                               settlement_cycle, settlement_type,
                               created_at, updated_at)
        VALUES (:id, :company_id, :name, 'enterprise', 'monthly', 'prepaid', NOW(), NOW())
        """),
        {"id": cid, "company_id": cid, "name": f"触发明细_{cid}"},
    )
    db_session.commit()

    triggered_ids: list[int] = []

    async def fake_trigger(request, invoice_id):
        triggered_ids.append(invoice_id)

    monkeypatch.setattr(invoices_route, "_trigger_detail_generation", fake_trigger)

    try:
        # 只验证触发循环：service 层 mock 掉，直接构造两单 generated 返回
        from unittest.mock import AsyncMock, patch

        from app.services.billing import InvoiceService

        fake_result = {
            "success_count": 2,
            "skipped": [],
            "generated": [
                {"customer_id": cid, "name": "A", "invoice_id": 900001, "invoice_no": "INV-A"},
                {"customer_id": cid, "name": "B", "invoice_id": 900002, "invoice_no": "INV-B"},
            ],
        }
        with patch.object(
            InvoiceService, "generate_invoices_batch", AsyncMock(return_value=fake_result)
        ):
            _req, resp = await test_client.post(
                "/api/v1/billing/invoices/generate-batch",
                json={
                    "pricing_type": "fixed",
                    "period_start": "2026-09-01",
                    "period_end": "2026-09-30",
                },
                headers=headers,
            )

        assert resp.status == 200
        assert sorted(triggered_ids) == [900001, 900002]
    finally:
        db_session.execute(text("DELETE FROM invoices WHERE customer_id = :id"), {"id": cid})
        db_session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": cid})
        db_session.commit()


# ==================== 充值记录撤销 ====================


@pytest.mark.asyncio
async def test_recharge_revoke_soft_deletes_and_rolls_back_balance(
    test_client, auth_token, test_customer, db_session
):
    """撤销手动充值：余额回退、记录软删（列表消失）、审计留痕、原始凭据保留"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    _, charged = await test_client.post(
        "/api/v1/billing/recharge",
        json={
            "customer_id": customer_id,
            "real_amount": 10000.00,
            "bonus_amount": 2000.00,
            "remark": "误充测试",
            "payment_proof": "/uploads/mistake.png",
        },
        headers=headers,
    )
    assert charged.status == 201, charged.json

    record_id = db_session.execute(
        text("SELECT id FROM recharge_records WHERE customer_id = :cid ORDER BY id DESC LIMIT 1"),
        {"cid": customer_id},
    ).scalar_one()

    _, revoked = await test_client.post(
        f"/api/v1/billing/recharge-records/{record_id}/revoke",
        json={"reason": "填错客户"},
        headers=headers,
    )
    assert revoked.status == 200, revoked.json
    data = revoked.json["data"]
    assert data["needs_manual_reconciliation"] is False
    assert Decimal(data["balance"]["real_amount"]) == 0
    assert Decimal(data["balance"]["bonus_amount"]) == 0

    # 软删：记录仍在库中，原始凭据可追溯
    row = db_session.execute(
        text("SELECT deleted_at, payment_proof, remark FROM recharge_records WHERE id = :rid"),
        {"rid": record_id},
    ).one()
    assert row[0] is not None
    assert row[1] == "/uploads/mistake.png"
    assert row[2] == "误充测试"

    # 列表不再返回
    _, listed = await test_client.get(
        f"/api/v1/billing/recharge-records?customer_id={customer_id}", headers=headers
    )
    assert listed.status == 200, listed.json
    assert record_id not in [r["id"] for r in listed.json["data"]["list"]]

    # 客户余额已回退
    _, balance = await test_client.get(
        f"/api/v1/billing/customers/{customer_id}/balance", headers=headers
    )
    assert balance.status == 200, balance.json
    assert Decimal(str(balance.json["data"]["real_amount"])) == 0
    assert Decimal(str(balance.json["data"]["bonus_amount"])) == 0

    audits = db_session.execute(
        text("SELECT count(*) FROM audit_logs WHERE action = 'billing_recharge_revoke'")
    ).scalar_one()
    assert audits >= 1


@pytest.mark.asyncio
async def test_recharge_revoke_requires_reason_and_rejects_repeat(
    test_client, auth_token, test_customer, db_session
):
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    _, charged = await test_client.post(
        "/api/v1/billing/recharge",
        json={"customer_id": customer_id, "real_amount": 500.00, "bonus_amount": 0},
        headers=headers,
    )
    assert charged.status == 201, charged.json
    record_id = db_session.execute(
        text("SELECT id FROM recharge_records WHERE customer_id = :cid ORDER BY id DESC LIMIT 1"),
        {"cid": customer_id},
    ).scalar_one()

    _, no_reason = await test_client.post(
        f"/api/v1/billing/recharge-records/{record_id}/revoke", json={}, headers=headers
    )
    assert no_reason.status == 400
    assert "原因必填" in no_reason.json["message"]

    _, first = await test_client.post(
        f"/api/v1/billing/recharge-records/{record_id}/revoke",
        json={"reason": "重复点击测试"},
        headers=headers,
    )
    assert first.status == 200, first.json

    _, again = await test_client.post(
        f"/api/v1/billing/recharge-records/{record_id}/revoke",
        json={"reason": "重复点击测试"},
        headers=headers,
    )
    assert again.status == 400
    assert "已撤销" in again.json["message"]


@pytest.mark.asyncio
async def test_revoke_removes_recharge_from_balance_trend(
    test_client, auth_token, test_customer, db_session, test_user
):
    """余额趋势口径：已撤销的历史充值不得再抬高对应月份余额"""
    from dateutil.relativedelta import relativedelta

    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    operator_id = db_session.execute(
        text("SELECT id FROM users WHERE username = :u"), {"u": test_user["username"]}
    ).scalar_one()
    history_date = date.today().replace(day=1) - relativedelta(months=3)

    db_session.execute(
        text(
            "INSERT INTO customer_balances (customer_id, real_amount, bonus_amount, "
            "total_amount, used_total, used_real, used_bonus, created_at, updated_at) "
            "VALUES (:cid, 10000, 0, 10000, 0, 0, 0, NOW(), NOW())"
        ),
        {"cid": customer_id},
    )
    record_id = db_session.execute(
        text(
            "INSERT INTO recharge_records (customer_id, real_amount, bonus_amount, operator_id, "
            "recharge_date, created_at, updated_at) "
            "VALUES (:cid, 10000, 0, :op, :rdate, NOW(), NOW()) RETURNING id"
        ),
        {"cid": customer_id, "op": operator_id, "rdate": history_date},
    ).scalar_one()
    db_session.commit()

    month_key = history_date.strftime("%Y-%m")
    _, before = await test_client.get(
        f"/api/v1/billing/customers/{customer_id}/balance-trend?months=6", headers=headers
    )
    assert before.status == 200, before.json
    before_month = next(r for r in before.json["data"] if r["month"] == month_key)
    assert Decimal(str(before_month["real_amount"])) == 10000

    _, revoked = await test_client.post(
        f"/api/v1/billing/recharge-records/{record_id}/revoke",
        json={"reason": "口径验证"},
        headers=headers,
    )
    assert revoked.status == 200, revoked.json

    _, after = await test_client.get(
        f"/api/v1/billing/customers/{customer_id}/balance-trend?months=6", headers=headers
    )
    assert after.status == 200, after.json
    after_month = next(r for r in after.json["data"] if r["month"] == month_key)
    assert Decimal(str(after_month["real_amount"])) == 0


@pytest.mark.asyncio
@pytest.mark.smoke
async def test_invoice_package_expiry_straddle(test_client, auth_token, db_session, test_customer):
    """包年到期日落在账期内：预览 → 生成 → 详情三处按规则有效期分段计费

    复刻哈尔滨舜嘉地产（customer_id=1352）生产数据：
    - 包年规则 9980/年（不限量），CST 有效至 2026-11-20
      （库里存 2025-11-20T16:00Z ~ 2026-11-20T15:59:59Z）
    - 定价规则 L single/multi 18/单，CST 2026-11-21 起生效（无到期日）
    - 用量：CST 11-01~11-19 每日 L/single 1 单；11-21~11-27 每日 2 单；11-28 L/multi 1 单 2 层

    期望 816.80 = 包年 20 天 27.34×20 = 546.80 + 14×18 = 252 + 18
    （修复前：整期按包年 30 天 = 820.20 单条明细，后续定价规则被忽略）
    """
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]
    period = {"customer_id": customer_id, "period_start": "2026-11-01", "period_end": "2026-11-30"}

    db_session.execute(
        text("""
        INSERT INTO pricing_rules
            (customer_id, device_type, layer_type, pricing_type, unit_price,
             multi_floor_pricing_type, package_type, package_limits, tiers,
             effective_date, expiry_date, created_at, updated_at)
        VALUES
            (:cid, NULL, NULL, 'package', NULL, NULL, 'A',
             CAST(:pkg_limits AS JSON), CAST('[]' AS JSON),
             :pkg_effective, :pkg_expiry, NOW(), NOW()),
            (:cid, 'L', 'single', 'fixed', 18, 'unified', NULL, CAST('[]' AS JSON),
             CAST('[]' AS JSON), :fixed_effective, NULL, NOW(), NOW()),
            (:cid, 'L', 'multi', 'fixed', 18, 'unified', NULL, CAST('[]' AS JSON),
             CAST('[]' AS JSON), :fixed_effective, NULL, NOW(), NOW())
        """),
        {
            "cid": customer_id,
            "pkg_limits": json.dumps({"base_fee": 9980, "is_unlimited": True}),
            "pkg_effective": "2025-11-20T16:00:00+00:00",  # CST 2025-11-21 00:00
            "pkg_expiry": "2026-11-20T15:59:59+00:00",  # CST 2026-11-20 23:59:59
            "fixed_effective": "2026-11-20T16:00:00+00:00",  # CST 2026-11-21 00:00
        },
    )

    def _insert_usage(day: str, layer_type: str, order_count: int, floor_count: int, cost: float):
        db_session.execute(
            text("""
            INSERT INTO daily_consumptions
                (customer_id, consumption_date, device_type, layer_type,
                 order_count, total_floor_count, total_cost, created_at, updated_at)
            VALUES (:cid, :d, 'L', :layer, :orders, :floors, :cost, NOW(), NOW())
            """),
            {
                "cid": customer_id,
                "d": local_date_to_utc_start(day),
                "layer": layer_type,
                "orders": order_count,
                "floors": floor_count,
                "cost": cost,
            },
        )

    # 包年有效段：11-01~11-19 共 19 单（11-20 无用量，但包年按日计收 20 天）
    for day_of_month in range(1, 20):
        _insert_usage(f"2026-11-{day_of_month:02d}", "single", 1, 1, 27.34)
    # 定价有效段：11-21~11-27 每日 2 单 = 14 单，11-28 多层 1 单 2 层
    for day_of_month in range(21, 28):
        _insert_usage(f"2026-11-{day_of_month:02d}", "single", 2, 2, 36.0)
    _insert_usage("2026-11-28", "multi", 1, 2, 18.0)
    db_session.commit()

    # 1. 预览：分段计费，包年 20 天 + 定价两段
    _, preview = await test_client.post(
        "/api/v1/billing/invoices/calculate-items", json=period, headers=headers
    )
    assert preview.status == 200, preview.json
    preview_items = preview.json["data"]["items"]
    assert len(preview_items) == 3
    package_item = next(i for i in preview_items if i["pricing_type"] == "package")
    assert package_item["period_days"] == 20
    assert Decimal(str(package_item["subtotal"])) == Decimal("546.80")
    assert Decimal(str(preview.json["data"]["total_amount"])) == Decimal("816.80")

    # 2. 生成（不传 items，走同一计费逻辑）：金额与预览一致
    _, generated = await test_client.post(
        "/api/v1/billing/invoices/generate", json=period, headers=headers
    )
    assert generated.status == 201, generated.json
    invoice_id = generated.json["data"]["id"]
    assert Decimal(str(generated.json["data"]["total_amount"])) == Decimal("816.80")

    # 3. 详情：冻结快照的包年分量按规则有效期窗口还原（不再整期 30 天）
    _, detail = await test_client.get(f"/api/v1/billing/invoices/{invoice_id}", headers=headers)
    assert detail.status == 200, detail.json
    detail_items = detail.json["data"]["items"]
    assert len(detail_items) == 3
    detail_package = next(i for i in detail_items if i["pricing_type"] == "package")
    assert detail_package["period_days"] == 20
    assert Decimal(str(detail_package["subtotal"])) == Decimal("546.80")
    fixed_subtotals = {
        i["layer_type"]: Decimal(str(i["subtotal"]))
        for i in detail_items
        if i["pricing_type"] == "fixed"
    }
    assert fixed_subtotals == {"single": Decimal("252"), "multi": Decimal("18")}

    # 4. 软删守卫：覆盖全期的高额包年规则已软删，不得参与计费
    db_session.execute(
        text("""
        INSERT INTO pricing_rules
            (customer_id, device_type, layer_type, pricing_type, package_type,
             package_limits, tiers, effective_date, expiry_date,
             created_at, updated_at, deleted_at)
        VALUES (:cid, NULL, NULL, 'package', 'A', CAST(:limits AS JSON),
                CAST('[]' AS JSON), '2026-10-31T16:00:00+00:00', NULL,
                NOW(), NOW(), NOW())
        """),
        {"cid": customer_id, "limits": json.dumps({"base_fee": 999999, "is_unlimited": True})},
    )
    db_session.commit()

    _, preview_after = await test_client.post(
        "/api/v1/billing/invoices/calculate-items", json=period, headers=headers
    )
    assert preview_after.status == 200, preview_after.json
    assert Decimal(str(preview_after.json["data"]["total_amount"])) == Decimal("816.80")
    assert len(preview_after.json["data"]["items"]) == 3


@pytest.mark.asyncio
async def test_generate_invoice_package_item_missing_device_type_key(
    test_client, auth_token, test_customer
):
    """生成结算单：包年明细缺 device_type 键（前端序列化丢 null）不得 500

    包年明细的 device_type/layer_type 后端返回 null；前端曾把 null 清成 undefined，
    JSON.stringify 丢弃该键 → 服务层硬取 item["device_type"] 抛 KeyError（500）。
    该键缺失时应落库 NULL，与详情/Excel 的「—」展示一致。
    """
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer["id"]

    _, response = await test_client.post(
        "/api/v1/billing/invoices/generate",
        json={
            "customer_id": customer_id,
            "period_start": "2026-04-01",
            "period_end": "2026-04-30",
            "items": [
                {
                    # 无 device_type / layer_type 键（模拟前端丢 null）
                    "quantity": 20,
                    "unit_price": 27.34,
                    "subtotal": 546.8,
                    "order_count": 19,
                    "pricing_type": "package",
                    "package_type": "unlimited",
                    "base_fee": 9980,
                    "period_days": 20,
                }
            ],
        },
        headers=headers,
    )

    assert response.status == 201, response.json
    invoice_id = response.json["data"]["id"]
    assert Decimal(str(response.json["data"]["total_amount"])) == Decimal("546.80")

    _, detail = await test_client.get(f"/api/v1/billing/invoices/{invoice_id}", headers=headers)
    assert detail.status == 200, detail.json
    [item] = detail.json["data"]["items"]
    assert item["device_type"] is None
    assert item["layer_type"] is None
    assert Decimal(str(item["subtotal"])) == Decimal("546.80")


# ==================== 扣款口径：包年段不扣余额（B 口径） ====================


def _package_item(subtotal="546.80", quantity=20, unit_price="27.34", order_count=19):
    return {
        "device_type": None,
        "layer_type": None,
        "quantity": quantity,
        "unit_price": unit_price,
        "subtotal": subtotal,
        "order_count": order_count,
        "pricing_type": "package",
        "pricing_rule_id": None,
    }


def _fixed_item(subtotal="270.00", quantity=15, unit_price=18):
    return {
        "device_type": "L",
        "layer_type": "single",
        "quantity": quantity,
        "unit_price": unit_price,
        "subtotal": subtotal,
        "order_count": quantity,
        "pricing_type": "fixed",
        "pricing_rule_id": None,
    }


async def _generate_and_submit(
    test_client, headers, customer_id, items, period=("2026-11-01", "2026-11-30")
):
    """生成结算单并提交到待客户确认，返回 (invoice_id, 生成响应)"""
    _, gen_res = await test_client.post(
        "/api/v1/billing/invoices/generate",
        json={
            "customer_id": customer_id,
            "period_start": period[0],
            "period_end": period[1],
            "items": items,
        },
        headers=headers,
    )
    assert gen_res.status == 201, gen_res.json
    invoice_id = gen_res.json["data"]["id"]

    _, submit_res = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/submit", headers=headers
    )
    assert submit_res.status == 200, submit_res.json

    _, detail_res = await test_client.get(f"/api/v1/billing/invoices/{invoice_id}", headers=headers)
    assert detail_res.json["data"]["status"] == "pending_customer"
    return invoice_id, gen_res


def _balance_row(db_session, customer_id):
    return db_session.execute(
        text(
            """
            SELECT total_amount, real_amount, bonus_amount, used_total, used_real, used_bonus
            FROM customer_balances WHERE customer_id = :cid
            """
        ),
        {"cid": customer_id},
    ).first()


@pytest.mark.asyncio
async def test_confirm_mixed_invoice_deducts_only_pricing_segment(
    test_client, auth_token, test_customer_with_balance, db_session
):
    """包年+定价混合单：客户确认只扣定价段，包年段不扣余额"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer_with_balance["id"]

    invoice_id, gen_res = await _generate_and_submit(
        test_client, headers, customer_id, [_package_item(), _fixed_item()]
    )
    assert Decimal(str(gen_res.json["data"]["total_amount"])) == Decimal("816.80")

    # 冻结列随生成落库
    stored = db_session.execute(
        text(
            "SELECT pricing_type, subtotal FROM invoice_items WHERE invoice_id = :iid ORDER BY id"
        ),
        {"iid": invoice_id},
    ).all()
    assert [(row[0], Decimal(str(row[1]))) for row in stored] == [
        ("package", Decimal("546.80")),
        ("fixed", Decimal("270.00")),
    ]

    # 详情返回实扣口径
    _, detail_res = await test_client.get(f"/api/v1/billing/invoices/{invoice_id}", headers=headers)
    assert Decimal(str(detail_res.json["data"]["deductible_amount"])) == Decimal("270.00")
    assert Decimal(str(detail_res.json["data"]["package_excluded_amount"])) == Decimal("546.80")

    _, confirm_res = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/confirm", headers=headers
    )
    assert confirm_res.status == 200, confirm_res.json
    assert confirm_res.json["code"] == 0

    # 余额只减 270（先赠后实，bonus 10000 → 9730）
    balance = _balance_row(db_session, customer_id)
    assert Decimal(str(balance[0])) == Decimal("49730.00")
    assert Decimal(str(balance[1])) == Decimal("40000.00")
    assert Decimal(str(balance[2])) == Decimal("9730.00")
    assert Decimal(str(balance[3])) == Decimal("5270.00")  # used_total 5000 + 270
    assert Decimal(str(balance[4])) == Decimal("4000.00")  # used_real 不变（先赠后实）
    assert Decimal(str(balance[5])) == Decimal("1270.00")  # used_bonus 1000 + 270

    records = db_session.execute(
        text("SELECT amount, invoice_id FROM consumption_records WHERE customer_id = :cid"),
        {"cid": customer_id},
    ).all()
    assert len(records) == 1
    assert Decimal(str(records[0][0])) == Decimal("270.00")
    assert records[0][1] == invoice_id

    _, final_detail = await test_client.get(
        f"/api/v1/billing/invoices/{invoice_id}", headers=headers
    )
    assert final_detail.json["data"]["status"] == "completed"


@pytest.mark.asyncio
async def test_confirm_pure_package_invoice_skips_balance_deduction(
    test_client, auth_token, test_customer_with_balance, db_session
):
    """纯包年单：客户确认直接完成，余额不变、不写消费流水"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer_with_balance["id"]

    invoice_id, gen_res = await _generate_and_submit(
        test_client, headers, customer_id, [_package_item()]
    )
    assert Decimal(str(gen_res.json["data"]["total_amount"])) == Decimal("546.80")

    _, confirm_res = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/confirm", headers=headers
    )
    assert confirm_res.status == 200, confirm_res.json
    assert confirm_res.json["code"] == 0

    balance = _balance_row(db_session, customer_id)
    assert Decimal(str(balance[0])) == Decimal("50000.00")
    assert Decimal(str(balance[2])) == Decimal("10000.00")

    count = db_session.execute(
        text("SELECT count(*) FROM consumption_records WHERE customer_id = :cid"),
        {"cid": customer_id},
    ).scalar()
    assert count == 0

    _, detail_res = await test_client.get(f"/api/v1/billing/invoices/{invoice_id}", headers=headers)
    assert detail_res.json["data"]["status"] == "completed"


@pytest.mark.asyncio
async def test_confirm_discount_offsets_only_deductible_segment(
    test_client, auth_token, test_customer_with_balance, db_session
):
    """减免只冲抵应扣段：816.80（包年 546.80 + 定价 270）减免 100 → 实扣 170"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer_with_balance["id"]

    invoice_id, _ = await _generate_and_submit(
        test_client, headers, customer_id, [_package_item(), _fixed_item()]
    )
    db_session.execute(
        text("UPDATE invoices SET discount_amount = 100 WHERE id = :iid"),
        {"iid": invoice_id},
    )
    db_session.commit()

    _, confirm_res = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/confirm", headers=headers
    )
    assert confirm_res.status == 200, confirm_res.json

    records = db_session.execute(
        text("SELECT amount FROM consumption_records WHERE customer_id = :cid"),
        {"cid": customer_id},
    ).all()
    assert len(records) == 1
    assert Decimal(str(records[0][0])) == Decimal("170.00")


@pytest.mark.asyncio
async def test_confirm_invoice_without_items_falls_back_to_total(
    test_client, auth_token, test_customer_with_balance, db_session
):
    """无明细单（Excel 导入只建单头）：回退整单扣款，保持既有行为"""
    headers = {"Authorization": f"Bearer {auth_token}"}
    customer_id = test_customer_with_balance["id"]

    invoice_id, _ = await _generate_and_submit(
        test_client, headers, customer_id, [_package_item(), _fixed_item()]
    )
    db_session.execute(
        text("DELETE FROM invoice_items WHERE invoice_id = :iid"), {"iid": invoice_id}
    )
    db_session.commit()

    _, confirm_res = await test_client.post(
        f"/api/v1/billing/invoices/{invoice_id}/confirm", headers=headers
    )
    assert confirm_res.status == 200, confirm_res.json

    records = db_session.execute(
        text("SELECT amount FROM consumption_records WHERE customer_id = :cid"),
        {"cid": customer_id},
    ).all()
    assert len(records) == 1
    assert Decimal(str(records[0][0])) == Decimal("816.80")
