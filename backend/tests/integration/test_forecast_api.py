"""
预测消费接口集成测试（真实 PG）

覆盖：
1. GET /api/v1/analytics/consumption/forecast
   - 加权移动平均、当月不完整数据被排除、活跃/总数分离、休眠客户 0 元行
   - forecast_months 不截断明细
2. GET /api/v1/analytics/consumption/forecast-trend
   - 24 个预测月从当前 CST 月起算，可跨年
"""

from datetime import date, datetime, time

import bcrypt
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.utils.timezone import CST, UTC, cst_today


@pytest.fixture(scope="function")
def auth_headers(test_client, db_session: Session):
    """创建带 analytics:view 权限的超级管理员用户并签发 token"""
    username = "forecast_test_user"
    password_hash = bcrypt.hashpw(b"forecast-test-pass", bcrypt.gensalt()).decode()

    db_session.execute(text("DELETE FROM users WHERE username = :u"), {"u": username})
    db_session.execute(
        text("""
        INSERT INTO roles (name, description, is_system, created_at)
        VALUES ('超级管理员', '拥有系统所有权限', true, NOW())
        ON CONFLICT (name) DO NOTHING
        """)
    )
    db_session.execute(
        text("""
        INSERT INTO permissions (code, name, description, module, created_at)
        VALUES ('analytics:view', '查看分析', '查看所有分析报表', 'analytics', NOW())
        ON CONFLICT (code) DO NOTHING
        """)
    )
    role_id = db_session.execute(
        text("SELECT id FROM roles WHERE name = '超级管理员'")
    ).scalar_one()
    perm_id = db_session.execute(
        text("SELECT id FROM permissions WHERE code = 'analytics:view'")
    ).scalar_one()
    db_session.execute(
        text("""
        INSERT INTO role_permissions (role_id, permission_id)
        VALUES (:r, :p) ON CONFLICT (role_id, permission_id) DO NOTHING
        """),
        {"r": role_id, "p": perm_id},
    )
    db_session.execute(
        text("""
        INSERT INTO users (username, password_hash, email, is_active, created_at)
        VALUES (:u, :h, 'forecast_test@example.com', true, NOW())
        """),
        {"u": username, "h": password_hash},
    )
    user_id = db_session.execute(
        text("SELECT id FROM users WHERE username = :u"), {"u": username}
    ).scalar_one()
    db_session.execute(
        text("""
        INSERT INTO user_roles (user_id, role_id) VALUES (:u, :r)
        ON CONFLICT (user_id, role_id) DO NOTHING
        """),
        {"u": user_id, "r": role_id},
    )
    db_session.commit()

    from app.services.auth import AuthService

    token = AuthService.create_access_token(
        user_id=user_id, username=username, roles=["超级管理员"]
    )
    try:
        yield {"Authorization": f"Bearer {token}"}
    finally:
        db_session.execute(text("DELETE FROM user_roles WHERE user_id = :u"), {"u": user_id})
        db_session.execute(text("DELETE FROM users WHERE username = :u"), {"u": username})
        db_session.commit()


def _utc_start(cst_day: date) -> datetime:
    """CST 日期的 UTC 起点（consumption_date 的存储口径）"""
    return datetime.combine(cst_day, time(0, 0), tzinfo=CST).astimezone(UTC)


def _month_day(months_ago: int, day: int) -> date:
    """当前 CST 月往前 months_ago 个月的某一天"""
    today = cst_today()
    y, m = today.year, today.month - months_ago
    while m <= 0:
        m += 12
        y -= 1
    return date(y, m, day)


@pytest.fixture(scope="function")
def forecast_customers(db_session: Session):
    """造 3 个客户：A 活跃（3 月用量 + 当月不完整数据）、B 活跃（基线月）、C 休眠"""
    ids = [960001, 960002, 960003]
    for cid, name in zip(ids, ("预测测试_A", "预测测试_B", "预测测试_C")):
        db_session.execute(
            text("""
            INSERT INTO customers (id, company_id, name, account_type,
                                   settlement_cycle, settlement_type,
                                   created_at, updated_at)
            VALUES (:id, :cid, :name, 'enterprise', 'monthly', 'prepaid', NOW(), NOW())
            """),
            {"id": cid, "cid": cid, "name": name},
        )

    # 基线月 = 当前 CST 月上一月（当月进行中且有更早数据 → 回退）
    today = cst_today()
    rows = [
        # A：基线月及前 2 月 = 300/200/100（越近越大）
        (ids[0], _month_day(3, 10), "L", 100),
        (ids[0], _month_day(2, 10), "L", 200),
        (ids[0], _month_day(1, 10), "L", 300),
        # 当前进行中的月：不参与基线（999 若被计入，估算会明显偏离 233）
        (ids[0], date(today.year, today.month, min(today.day, 5)), "L", 999),
        (ids[1], _month_day(1, 15), "N", 50),
        (ids[2], _month_day(6, 20), "L", 1),
    ]
    for cid, day, dev, orders in rows:
        db_session.execute(
            text("""
            INSERT INTO daily_consumptions
                (customer_id, consumption_date, device_type, layer_type,
                 order_count, total_cost, created_at, updated_at)
            VALUES (:cid, :d, :dev, 'L', :n, 0, NOW(), NOW())
            """),
            {"cid": cid, "d": _utc_start(day), "dev": dev, "n": orders},
        )
    db_session.commit()

    yield ids

    db_session.execute(
        text("DELETE FROM daily_consumptions WHERE customer_id = ANY(:ids)"), {"ids": ids}
    )
    db_session.execute(text("DELETE FROM customers WHERE id = ANY(:ids)"), {"ids": ids})
    db_session.commit()


@pytest.mark.asyncio
async def test_forecast_algorithm_and_counts(
    test_client, auth_headers, forecast_customers, mock_cache
):
    """加权移动平均 233、当月 999 不参与、active/total 分离、休眠 0 元"""
    request, response = await test_client.get(
        "/api/v1/analytics/consumption/forecast?force_refresh=true", headers=auth_headers
    )
    assert response.status == 200, response.body
    data = response.json["data"]
    forecasts = {(f["customer_id"], f["device_type"]): f for f in data["forecasts"]}

    a = forecasts[(960001, "L")]
    assert a["estimated_usage"] == 233  # (300*3 + 200*2 + 100*1) / 6，当月 999 排除
    assert a["forecast_method"] == "moving_average"
    assert a["is_active"] is True

    b = forecasts[(960002, "N")]
    assert b["estimated_usage"] == 50
    assert b["forecast_method"] == "historical_hold"

    c = forecasts[(960003, "L")]
    assert c["is_active"] is False
    assert c["forecast_amount"] == 0
    assert c["forecast_method"] == "dormant"

    summary = data["summary"]
    assert summary["active_customer_count"] == 2
    assert summary["total_customer_count"] == 3
    assert summary["total_forecast"] == round(233 * 14.5, 2) + round(50 * 30.0, 2)


@pytest.mark.asyncio
async def test_forecast_months_does_not_truncate_rows(
    test_client, auth_headers, forecast_customers, mock_cache
):
    """forecast_months 只影响趋势范围，不截断明细"""
    _, base = await test_client.get(
        "/api/v1/analytics/consumption/forecast?force_refresh=true", headers=auth_headers
    )
    _, limited = await test_client.get(
        "/api/v1/analytics/consumption/forecast?force_refresh=true&forecast_months=3",
        headers=auth_headers,
    )
    assert len(limited.json["data"]["forecasts"]) == len(base.json["data"]["forecasts"])


@pytest.mark.asyncio
async def test_forecast_trend_24_months_cross_year(
    test_client, auth_headers, forecast_customers, mock_cache
):
    """24 个预测月从当前 CST 月起算，可跨年"""
    year = cst_today().year
    request, response = await test_client.get(
        f"/api/v1/analytics/consumption/forecast-trend?year={year}"
        "&forecast_months=24&force_refresh=true",
        headers=auth_headers,
    )
    assert response.status == 200, response.body
    trend = response.json["data"]

    today = cst_today()
    idx = today.year * 12 + today.month - 1 + 23
    expected_last = f"{idx // 12}-{idx % 12 + 1:02d}"
    assert trend[-1]["month"] == expected_last
    assert trend[0]["month"] == f"{year}-01"
    # 序列跨年：2026-01 到 2028-07 至少两个年份
    assert len({item["month"][:4] for item in trend}) >= 2
