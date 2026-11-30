"""审批节点「当前待审批人」解析 —— 结算单 / VR 结算单共用。

口径要点（与业务流转校验同源，避免展示与实际权限漂移）：

- 客户负责人节点（customer_ops / customer_sales）绑定 Customer 的**当前**
  ``manager_id`` / ``sales_manager_id``，无审批人快照：客户换人后刷新即由
  新负责人审批，旧负责人立即失去权限；
- 角色权限节点（role）不指定个人，只按权限码判定，是否流转取决于是否存在
  持该权限的账号；
- 同时给出 ``has_permission`` / ``warning``，供前端标记「节点可能卡住」
  （未指定负责人或负责人缺节点权限）。
"""

from dataclasses import dataclass
from typing import Any, Iterable, Literal, Mapping, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.users import Permission, Role, User, role_permissions, user_roles

# customer_ops=客户运营经理；customer_sales=客户销售经理；
# permission_role=角色权限节点（无指定人）；none=无待办
AssigneeType = Literal["customer_ops", "customer_sales", "permission_role", "none"]


@dataclass(frozen=True)
class ApprovalNodeRule:
    """单个审批节点的待办人解析规则。

    missing_warning: 客户未指定负责人时的提示文案。留空走默认「节点无法流转」；
    展示口径与实际校验不一致的节点（如「客户确认」实际由负责人或管理员操作）
    显式传入，避免误导。
    """

    label: str
    assignee_type: AssigneeType
    permission: str | None = None
    missing_warning: str | None = None

    @property
    def _is_customer_bound(self) -> bool:
        return self.assignee_type in ("customer_ops", "customer_sales")

    def missing_message(self) -> str:
        if self.missing_warning:
            return self.missing_warning
        who = "运营经理" if self.assignee_type == "customer_ops" else "销售经理"
        return f"该客户未指定{who}，节点无法流转"

    def permission_message(self, user_name: str | None) -> str:
        return f"{user_name or '该客户负责人'} 缺少 {self.permission} 权限，节点可能无法流转"


def collect_assignee_ids(
    records: Sequence[Any],
    rules: Mapping[str, ApprovalNodeRule],
) -> set[int]:
    """收集待解析的负责人 ID（一批查询权限，避免列表 N+1）。"""
    assignee_ids: set[int] = set()
    for record in records:
        rule = rules.get(record.status)
        if rule is None or not rule._is_customer_bound:
            continue
        assignee_id = _assignee_id(record, rule)
        if assignee_id:
            assignee_ids.add(assignee_id)
    return assignee_ids


def _assignee_id(record: Any, rule: ApprovalNodeRule) -> int | None:
    customer = getattr(record, "customer", None)
    if customer is None:
        return None
    if rule.assignee_type == "customer_ops":
        return getattr(customer, "manager_id", None)
    if rule.assignee_type == "customer_sales":
        return getattr(customer, "sales_manager_id", None)
    return None


def build_pending_approvers(
    records: Sequence[Any],
    rules: Mapping[str, ApprovalNodeRule],
    terminal_labels: Mapping[str, str],
    permissions_map: Mapping[int, set[str]],
    names: Mapping[int, str],
) -> dict[int, dict[str, Any]]:
    """纯函数：按记录当前状态组装「当前待审批人」（展示口径）。"""
    result: dict[int, dict[str, Any]] = {}
    for record in records:
        rule = rules.get(record.status)
        if rule is None:
            result[record.id] = {
                "node": record.status,
                "label": terminal_labels.get(record.status) or "无待办",
                "assignee_type": "none",
                "user_id": None,
                "user_name": None,
                "has_permission": None,
                "warning": None,
            }
            continue

        payload: dict[str, Any] = {
            "node": record.status,
            "label": rule.label,
            "assignee_type": rule.assignee_type,
            "user_id": None,
            "user_name": None,
            "has_permission": None,
            "warning": None,
        }

        if rule._is_customer_bound:
            assignee_id = _assignee_id(record, rule)
            if not assignee_id:
                payload["warning"] = rule.missing_message()
            else:
                user_name = names.get(assignee_id)
                has_permission = bool(rule.permission) and rule.permission in permissions_map.get(
                    assignee_id, set()
                )
                payload["user_id"] = assignee_id
                payload["user_name"] = user_name
                payload["has_permission"] = has_permission
                if not has_permission:
                    payload["warning"] = rule.permission_message(user_name)

        result[record.id] = payload

    return result


async def load_permissions_map(db: AsyncSession, user_ids: set[int]) -> dict[int, set[str]]:
    """批量查询用户权限码（一次 JOIN，避免列表 N+1）。

    不读权限缓存：待审批人展示需要尽量反映最新的角色授权状态。
    """
    if not user_ids:
        return {}
    stmt = (
        select(User.id, Permission.code)
        .select_from(User)
        .join(user_roles, User.id == user_roles.c.user_id)
        .join(Role, Role.id == user_roles.c.role_id)
        .join(role_permissions, Role.id == role_permissions.c.role_id)
        .join(Permission, Permission.id == role_permissions.c.permission_id)
        .where(User.id.in_(user_ids), User.deleted_at.is_(None))
    )
    result = await db.execute(stmt)
    permissions_map: dict[int, set[str]] = {uid: set() for uid in user_ids}
    for user_id, code in result:
        permissions_map[user_id].add(code)
    return permissions_map


async def resolve_user_names(db: AsyncSession, user_ids: Iterable[int | None]) -> dict[int, str]:
    """批量查询用户展示名（真实姓名优先，回退用户名）。"""
    ids = {uid for uid in user_ids if uid is not None}
    if not ids:
        return {}
    result = await db.execute(
        select(User.id, User.real_name, User.username).where(User.id.in_(ids))
    )
    return {row.id: row.real_name or row.username for row in result}
