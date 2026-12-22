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
from urllib.parse import quote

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
    """造 5 个客户：A 活跃（8 个用量月过季节门槛）、B 活跃（基线月）、C 休眠、D 内部、E stale 设备"""
    ids = [960001, 960002, 960003, 960004, 960005]
    rows_meta = (
        (960001, "预测测试_A", "正式账号"),
        (960002, "预测测试_B", "正式账号"),
        (960003, "预测测试_C", "正式账号"),
        (960004, "预测测试_内部", "内部账号"),
        (960005, "预测测试_E", "正式账号"),
    )
    for cid, name, acct in rows_meta:
        db_session.execute(
            text("""
            INSERT INTO customers (id, company_id, name, account_type,
                                   settlement_cycle, settlement_type,
                                   created_at, updated_at)
            VALUES (:id, :cid, :name, :acct, 'monthly', 'prepaid', NOW(), NOW())
            """),
            {"id": cid, "cid": cid, "name": name, "acct": acct},
        )

    # 基线月 = 当前 CST 月上一月（当月进行中且有更早数据 → 回退）
    today = cst_today()
    rows = [
        # A：基线月及前 2 月 = 300/200/100（越近越大）
        (ids[0], _month_day(3, 10), "L", 100),
        (ids[0], _month_day(2, 10), "L", 200),
        (ids[0], _month_day(1, 10), "L", 300),
        # A：更早 4 个月 + 去年同月（凑 ≥6 可用月；去年同月用量翻倍 → 当前月因子 ≠1）
        (ids[0], _month_day(4, 10), "L", 100),
        (ids[0], _month_day(5, 10), "L", 100),
        (ids[0], _month_day(6, 10), "L", 100),
        (ids[0], _month_day(7, 10), "L", 100),
        (ids[0], _month_day(12, 10), "L", 300),
        # 当前进行中的月：不参与基线（999 若被计入，估算会明显偏离 233）
        (ids[0], date(today.year, today.month, min(today.day, 5)), "L", 999),
        (ids[1], _month_day(1, 15), "N", 50),
        (ids[2], _month_day(6, 20), "L", 1),
        # 内部账号：订单量巨大但无金额 → 单价补齐会虚增，必须被排除
        (ids[3], _month_day(1, 10), "L", 30000),
        # E：活跃（L 基线月），N 设备仅去年同月 6 单 → 应回退自身历史 180 元而非 peers 均值
        (ids[4], _month_day(1, 10), "L", 10),
        (ids[4], _month_day(12, 10), "N", 6),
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
    # 当前进行中的月：带金额实盘（不参与基线），用于验证实盘/趋势的设备与客户筛选
    today_row = date(today.year, today.month, min(today.day, 5))
    db_session.execute(
        text("""
        UPDATE daily_consumptions SET total_cost = 123.45
        WHERE customer_id = :cid AND device_type = 'L' AND consumption_date = :d
        """),
        {"cid": ids[0], "d": _utc_start(today_row)},
    )
    db_session.execute(
        text("""
        INSERT INTO daily_consumptions
            (customer_id, consumption_date, device_type, layer_type,
             order_count, total_cost, created_at, updated_at)
        VALUES (:cid, :d, 'N', 'L', 0, 67.89, NOW(), NOW())
        """),
        {"cid": ids[1], "d": _utc_start(today_row)},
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
    """金额优先:缺金额月用 单价×用量 补齐;当月 999 不参与;active/total 分离"""
    request, response = await test_client.get(
        "/api/v1/analytics/consumption/forecast?force_refresh=true", headers=auth_headers
    )
    assert response.status == 200, response.body
    data = response.json["data"]
    forecasts = {(f["customer_id"], f["device_type"]): f for f in data["forecasts"]}

    a = forecasts[(960001, "L")]
    # 月金额 = orders×14.5 → 1450/2900/4350,3:2:1 加权 = 3383.33(不是先平均用量再乘单价)
    # 当前月日历因子 = 4350 / (18850/8) = 1.8462 → 3383.33 × 1.8462 = 6246.15
    assert a["forecast_amount"] == 6246.15
    assert a["seasonal_factor"] == 1.85
    assert a["estimated_usage"] == 233  # (300*3 + 200*2 + 100*1) / 6,查看用
    assert a["forecast_method"] == "moving_average"
    assert a["is_active"] is True

    b = forecasts[(960002, "N")]
    assert b["estimated_usage"] == 50
    assert b["forecast_method"] == "historical_hold"

    c = forecasts[(960003, "L")]
    assert c["is_active"] is False
    assert c["forecast_amount"] == 0
    assert c["forecast_method"] == "dormant"

    # 内部账号不进入预测宇宙：无论订单量多大都不出现
    assert (960004, "L") not in forecasts

    # E：stale 设备回退自身近 12 月历史（6 单 × 30 = 180），不是 peers 月均
    e_n = forecasts[(960005, "N")]
    assert e_n["forecast_amount"] == 180.0
    assert e_n["forecast_method"] == "historical_hold"
    assert forecasts[(960005, "L")]["forecast_amount"] == 145.0

    # 明细随所选月：offset 6 的日历月因子 = 1450/2356.25 = 0.6154
    today = cst_today()
    low_cal = (today.month - 6 - 1) % 12 + 1
    _, sel = await test_client.get(
        f"/api/v1/analytics/consumption/forecast?force_refresh=true&month={low_cal}",
        headers=auth_headers,
    )
    a_sel = {(f["customer_id"], f["device_type"]): f for f in sel.json["data"]["forecasts"]}[
        (960001, "L")
    ]
    assert a_sel["forecast_amount"] == 2082.05
    assert a_sel["forecast_amount"] != a["forecast_amount"]

    summary = data["summary"]
    assert summary["active_customer_count"] == 3
    assert summary["total_customer_count"] == 4
    assert summary["total_forecast"] == round(6246.15 + 1500 + 145 + 180, 2)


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

    # 日历月因子：当前月 ≠ 无历史月 ≠ 低用量月（base 合计 5208.33）
    by_month = {item["month"]: item for item in trend}
    cur = by_month[f"{today.year}-{today.month:02d}"]
    assert cur["forecast"] == 8071.15
    low_cal = (today.month - 6 - 1) % 12 + 1
    low_year = today.year if low_cal >= today.month else today.year + 1
    assert by_month[f"{low_year}-{low_cal:02d}"]["forecast"] == 3907.05
    absent_cal = (today.month + 2) % 12 + 1
    absent_year = today.year if absent_cal >= today.month else today.year + 1
    absent = by_month[f"{absent_year}-{absent_cal:02d}"]
    assert absent["forecast"] == 5208.33
    # 展示参数与预测同源：基准合计、平均因子、活跃客户数
    assert absent["base_total"] == 5208.33
    assert absent["season_factor"] == 1.0
    assert absent["active_customer_count"] > 0
    # 已结束月按实盘计，不返回预测参数
    past = next(item for item in trend if item["month_status"] == "past")
    assert past["base_total"] is None
    assert past["season_factor"] is None
    assert past["active_customer_count"] is None


@pytest.mark.asyncio
async def test_forecast_invalid_month_and_year_params(
    test_client, auth_headers, forecast_customers, mock_cache
):
    """非法 month/year 查询参数回退默认值而非 500（前端「全年」曾回传 label「全年」）"""
    _, base = await test_client.get(
        "/api/v1/analytics/consumption/forecast?force_refresh=true", headers=auth_headers
    )
    assert base.status == 200, base.body

    for param in ("month=%E5%85%A8%E5%B9%B4", "month=13", "month=abc", "year=abc"):
        request, response = await test_client.get(
            f"/api/v1/analytics/consumption/forecast?force_refresh=true&{param}",
            headers=auth_headers,
        )
        assert response.status == 200, response.body
        assert response.json["data"]["forecasts"] == base.json["data"]["forecasts"]

    request, response = await test_client.get(
        "/api/v1/analytics/consumption/forecast-trend?year=abc&force_refresh=true",
        headers=auth_headers,
    )
    assert response.status == 200, response.body


@pytest.mark.asyncio
async def test_forecast_trend_follows_filters(
    test_client, auth_headers, forecast_customers, mock_cache
):
    """趋势范围由年份+月份筛选决定：全年 1-12 月，指定月仅该月"""
    year = cst_today().year

    _, full = await test_client.get(
        f"/api/v1/analytics/consumption/forecast-trend?year={year}&force_refresh=true",
        headers=auth_headers,
    )
    assert full.status == 200, full.body
    assert [item["month"] for item in full.json["data"]] == [
        f"{year}-{m:02d}" for m in range(1, 13)
    ]

    _, single = await test_client.get(
        f"/api/v1/analytics/consumption/forecast-trend?year={year}&month=3&force_refresh=true",
        headers=auth_headers,
    )
    assert single.status == 200, single.body
    assert [item["month"] for item in single.json["data"]] == [f"{year}-03"]


@pytest.mark.asyncio
async def test_forecast_filters_apply_to_summary(
    test_client, auth_headers, forecast_customers, mock_cache
):
    """设备/客户筛选作用于预测、实盘、覆盖客户与全年合计"""
    _, base = await test_client.get(
        "/api/v1/analytics/consumption/forecast?force_refresh=true", headers=auth_headers
    )
    base_summary = base.json["data"]["summary"]
    assert base_summary["actual_this_month"] == round(123.45 + 67.89, 2)
    assert base_summary["year_forecast"] > 0

    _, dev_l = await test_client.get(
        "/api/v1/analytics/consumption/forecast?force_refresh=true&device_type=L",
        headers=auth_headers,
    )
    l_summary = dev_l.json["data"]["summary"]
    assert l_summary["actual_this_month"] == 123.45
    assert l_summary["total_forecast"] < base_summary["total_forecast"]
    assert l_summary["year_forecast"] < base_summary["year_forecast"]

    _, dev_n = await test_client.get(
        "/api/v1/analytics/consumption/forecast?force_refresh=true&device_type=N",
        headers=auth_headers,
    )
    assert dev_n.json["data"]["summary"]["actual_this_month"] == 67.89

    _, kw_a = await test_client.get(
        f"/api/v1/analytics/consumption/forecast?force_refresh=true&keyword={quote('预测测试_A')}",
        headers=auth_headers,
    )
    a_summary = kw_a.json["data"]["summary"]
    assert a_summary["actual_this_month"] == 123.45
    assert a_summary["active_customer_count"] == 1
    assert a_summary["year_forecast"] < base_summary["year_forecast"]


@pytest.mark.asyncio
async def test_forecast_year_total_matches_trend_and_filters(
    test_client, auth_headers, forecast_customers, mock_cache
):
    """全年合计与趋势图 12 柱严格同口径；趋势与缓存键均随设备/客户筛选收窄"""
    # 当前年：已结束月走实盘，全年合计仍须等于趋势图柱之和（纯模型求和的旧实现会失败）
    current_year = cst_today().year
    _, cur_annual = await test_client.get(
        f"/api/v1/analytics/consumption/forecast?force_refresh=true&year={current_year}",
        headers=auth_headers,
    )
    _, cur_trend = await test_client.get(
        f"/api/v1/analytics/consumption/forecast-trend?force_refresh=true&year={current_year}",
        headers=auth_headers,
    )
    assert cur_annual.json["data"]["summary"]["year_forecast"] == round(
        sum(item["forecast"] for item in cur_trend.json["data"]), 2
    )

    year = cst_today().year + 1
    _, annual = await test_client.get(
        f"/api/v1/analytics/consumption/forecast?force_refresh=true&year={year}",
        headers=auth_headers,
    )
    _, trend = await test_client.get(
        f"/api/v1/analytics/consumption/forecast-trend?force_refresh=true&year={year}",
        headers=auth_headers,
    )
    base_trend = trend.json["data"]
    trend_total = round(sum(item["forecast"] for item in base_trend), 2)
    assert annual.json["data"]["summary"]["year_forecast"] == trend_total

    _, trend_l = await test_client.get(
        f"/api/v1/analytics/consumption/forecast-trend?force_refresh=true&year={year}&device_type=L",
        headers=auth_headers,
    )
    _, trend_a = await test_client.get(
        f"/api/v1/analytics/consumption/forecast-trend?force_refresh=true&year={year}"
        f"&keyword={quote('预测测试_A')}",
        headers=auth_headers,
    )
    for item, l_item, a_item in zip(base_trend, trend_l.json["data"], trend_a.json["data"]):
        assert l_item["forecast"] < item["forecast"]
        assert a_item["forecast"] < l_item["forecast"]

    # 当前月实盘同样按设备收窄（趋势 actual 与 summary 同口径）
    now = cst_today()
    _, cur_all = await test_client.get(
        f"/api/v1/analytics/consumption/forecast-trend?force_refresh=true&year={now.year}"
        f"&month={now.month}",
        headers=auth_headers,
    )
    _, cur_n = await test_client.get(
        f"/api/v1/analytics/consumption/forecast-trend?force_refresh=true&year={now.year}"
        f"&month={now.month}&device_type=N",
        headers=auth_headers,
    )
    assert cur_all.json["data"][0]["actual"] == round(123.45 + 67.89, 2)
    assert cur_n.json["data"][0]["actual"] == 67.89

    # 缓存键纳入筛选维度：同一路径不同设备不串用（force_refresh=false 才写缓存）
    from unittest.mock import AsyncMock, patch

    with patch("app.routes.analytics.cache_service") as cache_mock:
        cache_mock.get = AsyncMock(return_value=None)
        cache_mock.set = AsyncMock(return_value=True)
        for dev in ("L", "N"):
            await test_client.get(
                f"/api/v1/analytics/consumption/forecast-trend?year={year}&device_type={dev}",
                headers=auth_headers,
            )
        keys = [str(call.args[2]) for call in cache_mock.set.await_args_list]
    assert any(":L:" in key for key in keys)
    assert any(":N:" in key for key in keys)
