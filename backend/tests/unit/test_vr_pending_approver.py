"""_build_pending_approvers 单元测试：VR 结算单当前待审批人的实时解析

验证口径：
- 销售/客户确认节点绑定客户“当前” sales_manager_id（变更即时生效，无快照）；
- 销售经理缺少节点权限时给出 warning；
- 客服主管/减免节点是角色权限节点，不指定具体人；
- 未指定销售经理时给出阻塞 warning。
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.routes.billing import vr_settlements

_DB = MagicMock()


def _settlement(status: str, sales_manager_id=None, settlement_id: int = 1):
    return SimpleNamespace(
        id=settlement_id,
        status=status,
        customer=SimpleNamespace(sales_manager_id=sales_manager_id),
    )


def _patch_lookups(monkeypatch, permissions: dict[int, set[str]], names: dict[int, str]):
    async def fake_permissions(_db, user_ids):
        return {uid: permissions.get(uid, set()) for uid in user_ids}

    async def fake_names(_db, user_ids):
        return {uid: names[uid] for uid in user_ids if uid in names}

    monkeypatch.setattr(vr_settlements, "_load_permissions_map", fake_permissions)
    monkeypatch.setattr(vr_settlements, "_resolve_operator_names", fake_names)


@pytest.mark.asyncio
async def test_pending_sales_follows_current_sales_manager(monkeypatch):
    """销售节点审批人 = 客户当前 sales_manager_id（换人后立即换审批人）"""
    _patch_lookups(
        monkeypatch,
        {7: {"vr_settlement:sales_approve"}, 8: {"vr_settlement:sales_approve"}},
        {7: "旧销售", 8: "新销售"},
    )

    result = await vr_settlements._build_pending_approvers(
        _DB, [_settlement("pending_sales", sales_manager_id=8)]
    )

    approver = result[1]
    assert approver["node"] == "pending_sales"
    assert approver["assignee_type"] == "customer_sales"
    assert approver["user_id"] == 8
    assert approver["user_name"] == "新销售"
    assert approver["has_permission"] is True
    assert approver["warning"] is None


@pytest.mark.asyncio
async def test_pending_sales_warns_when_sales_lacks_permission(monkeypatch):
    """销售经理没有 sales_approve 权限 → warning，节点可能卡住"""
    _patch_lookups(monkeypatch, {8: set()}, {8: "新销售"})

    result = await vr_settlements._build_pending_approvers(
        _DB, [_settlement("pending_sales", sales_manager_id=8)]
    )

    approver = result[1]
    assert approver["has_permission"] is False
    assert "vr_settlement:sales_approve" in approver["warning"]
    assert "新销售" in approver["warning"]


@pytest.mark.asyncio
async def test_pending_sales_warns_when_customer_has_no_sales(monkeypatch):
    """客户未指定销售经理 → 阻塞 warning，且无 user_id"""
    _patch_lookups(monkeypatch, {}, {})

    result = await vr_settlements._build_pending_approvers(
        _DB, [_settlement("pending_sales", sales_manager_id=None)]
    )

    approver = result[1]
    assert approver["user_id"] is None
    assert approver["warning"] == "该客户未指定销售经理，节点无法流转"


@pytest.mark.asyncio
async def test_permission_role_nodes_have_no_assignee(monkeypatch):
    """客服主管/减免节点是角色权限节点，不绑定具体人"""
    _patch_lookups(monkeypatch, {}, {})

    result = await vr_settlements._build_pending_approvers(
        _DB,
        [
            _settlement("pending_cs_supervisor", settlement_id=1),
            _settlement("pending_discount_approval", settlement_id=2),
        ],
    )

    cs = result[1]
    assert cs["assignee_type"] == "permission_role"
    assert cs["label"] == "客服主管审批"
    assert cs["user_id"] is None
    assert cs["warning"] is None

    discount = result[2]
    assert discount["assignee_type"] == "permission_role"
    assert discount["label"] == "减免审批"
    assert discount["user_id"] is None


@pytest.mark.asyncio
async def test_terminal_status_has_no_pending_approver(monkeypatch):
    """终态/草稿无待审批人"""
    _patch_lookups(monkeypatch, {}, {})

    result = await vr_settlements._build_pending_approvers(_DB, [_settlement("completed")])

    approver = result[1]
    assert approver["assignee_type"] == "none"
    assert approver["label"] == "已完成"
    assert approver["user_id"] is None
