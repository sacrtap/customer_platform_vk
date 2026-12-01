"""结算单管理「当前审批人」解析单元测试

验证口径（与 VR 结算单共用 services.approval_assignee 规则引擎）：

- 运营/销售确认节点绑定客户**当前** manager_id / sales_manager_id，
  换人后立即换审批人（无快照）；
- 负责人缺少节点权限时给出 warning（节点可能卡住）；
- 「客户确认」展示口径对齐 VR：显示客户当前销售经理，未指定销售时不提示
  「无法流转」（实际由运营负责人或管理员确认）；
- 减免审批是角色权限节点，不指定具体人；
- 终态（completed/cancelled/draft）无待审批人。
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.routes.billing import invoices

_DB = MagicMock()


def _invoice(
    status: str,
    manager_id=None,
    sales_manager_id=None,
    invoice_id: int = 1,
):
    return SimpleNamespace(
        id=invoice_id,
        status=status,
        customer=SimpleNamespace(manager_id=manager_id, sales_manager_id=sales_manager_id),
    )


def _patch_lookups(monkeypatch, permissions: dict[int, set[str]], names: dict[int, str]):
    async def fake_permissions(_db, user_ids):
        return {uid: permissions.get(uid, set()) for uid in user_ids}

    async def fake_names(_db, user_ids):
        return {uid: names[uid] for uid in user_ids if uid in names}

    monkeypatch.setattr(invoices, "load_permissions_map", fake_permissions)
    monkeypatch.setattr(invoices, "resolve_user_names", fake_names)


@pytest.mark.asyncio
async def test_pending_ops_follows_current_ops_manager(monkeypatch):
    """运营节点审批人 = 客户当前 manager_id"""
    _patch_lookups(
        monkeypatch,
        {7: {"billing:ops_approve"}},
        {7: "运营A"},
    )

    result = await invoices._build_pending_approvers(
        _DB, [_invoice("pending_ops", manager_id=7, sales_manager_id=8)]
    )

    approver = result[1]
    assert approver["node"] == "pending_ops"
    assert approver["label"] == "运营经理确认"
    assert approver["assignee_type"] == "customer_ops"
    assert approver["user_id"] == 7
    assert approver["user_name"] == "运营A"
    assert approver["has_permission"] is True
    assert approver["warning"] is None


@pytest.mark.asyncio
async def test_pending_sales_follows_current_sales_manager(monkeypatch):
    """销售节点审批人 = 客户当前 sales_manager_id（换人后立即换审批人）"""
    _patch_lookups(
        monkeypatch,
        {7: {"billing:sales_approve"}, 8: {"billing:sales_approve"}},
        {7: "旧销售", 8: "新销售"},
    )

    result = await invoices._build_pending_approvers(
        _DB, [_invoice("pending_sales", manager_id=6, sales_manager_id=8)]
    )

    approver = result[1]
    assert approver["assignee_type"] == "customer_sales"
    assert approver["user_id"] == 8
    assert approver["user_name"] == "新销售"
    assert approver["has_permission"] is True
    assert approver["warning"] is None


@pytest.mark.asyncio
async def test_pending_sales_warns_when_sales_lacks_permission(monkeypatch):
    """新销售缺少节点权限：展示审批人但给出阻塞 warning"""
    _patch_lookups(monkeypatch, {}, {8: "新销售"})

    result = await invoices._build_pending_approvers(
        _DB, [_invoice("pending_sales", sales_manager_id=8)]
    )

    approver = result[1]
    assert approver["user_name"] == "新销售"
    assert approver["has_permission"] is False
    assert approver["warning"] and "billing:sales_approve" in approver["warning"]


@pytest.mark.asyncio
async def test_pending_ops_warns_when_customer_has_no_manager(monkeypatch):
    """客户未指定运营经理：节点无法流转"""
    _patch_lookups(monkeypatch, {}, {})

    result = await invoices._build_pending_approvers(_DB, [_invoice("pending_ops")])

    approver = result[1]
    assert approver["user_id"] is None
    assert approver["user_name"] is None
    assert approver["warning"] == "该客户未指定运营经理，节点无法流转"


@pytest.mark.asyncio
async def test_pending_customer_shows_sales_without_flow_warning(monkeypatch):
    """客户确认节点显示当前销售；未指定销售时不误报「无法流转」"""
    _patch_lookups(monkeypatch, {8: {"billing:confirm"}}, {8: "销售B"})

    approved = await invoices._build_pending_approvers(
        _DB, [_invoice("pending_customer", manager_id=6, sales_manager_id=8)]
    )
    assert approved[1]["assignee_type"] == "customer_sales"
    assert approved[1]["user_name"] == "销售B"
    assert approved[1]["warning"] is None

    missing = await invoices._build_pending_approvers(
        _DB, [_invoice("pending_customer", manager_id=6)]
    )
    assert missing[1]["user_id"] is None
    assert missing[1]["warning"] == "该客户未指定销售经理，将由运营负责人或管理员确认"


@pytest.mark.asyncio
async def test_permission_role_nodes_have_no_assignee(monkeypatch):
    """减免审批是角色权限节点：不指定具体人，也不做个体权限告警"""
    _patch_lookups(monkeypatch, {}, {})

    result = await invoices._build_pending_approvers(
        _DB, [_invoice("pending_discount_approval", manager_id=6, sales_manager_id=8)]
    )

    approver = result[1]
    assert approver["label"] == "减免审批"
    assert approver["assignee_type"] == "permission_role"
    assert approver["user_id"] is None
    assert approver["has_permission"] is None
    assert approver["warning"] is None


@pytest.mark.asyncio
async def test_terminal_status_has_no_pending_approver(monkeypatch):
    """终态/草稿：无待审批人，只给阶段标签"""
    _patch_lookups(monkeypatch, {}, {})

    result = await invoices._build_pending_approvers(
        _DB,
        [
            _invoice("draft", invoice_id=1),
            _invoice("completed", invoice_id=2),
            _invoice("cancelled", invoice_id=3),
        ],
    )

    assert result[1]["assignee_type"] == "none"
    assert result[1]["label"] == "待提交"
    assert result[2]["label"] == "已完成"
    assert result[3]["label"] == "已取消"
    assert all(result[i]["warning"] is None for i in (1, 2, 3))
