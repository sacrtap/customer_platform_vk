"""fix permission module placement

Revision ID: c8d9e0f1a2b3
Revises: b7c8d9e0f1a2
Create Date: 2026-12-22 10:00:00.000000

5 个业务 manage 权限码的 module 历史上被统一写成 system，导致权限清单里
「同一业务的 manage 码与 import/export 码分裂成两张卡」。

归位目标以 scripts/seed.py 的 ALL_PERMISSIONS 为唯一定义（该文件早已按业务模块定义，
seed 幂等执行时会同步修订 name/description/module）。

执行路径说明：staging/production 部署（deploy/scripts/deploy.sh）会依次运行
alembic upgrade head 与 seed，而 seed 本身也能归位，因此本迁移不是唯一的修复路径。
它的价值在于：把归位变成显式的、在 seed 之前执行的数据契约，并覆盖只跑 alembic
不跑 seed 的环境（本地 `make db-migrate`、CI 的 pr-checks 等）。

- 只改 module（影响权限清单分组与排序），权限码、角色绑定均不变
- 幂等：WHERE 同时限定 code 与旧值 system，重复执行或已由 seed 修正过均不生效
- 回滚：把 5 个码的 module 写回 system，无数据丢失
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "c8d9e0f1a2b3"
down_revision: Union[str, None] = "b7c8d9e0f1a2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# (权限码, 正确的 module)
_MODULE_FIXES: tuple[tuple[str, str], ...] = (
    ("industry_types:manage", "industry_types"),
    ("cooperation_statuses:manage", "cooperation_statuses"),
    ("erp_systems:manage", "erp_systems"),
    ("balance_whitelist:manage", "balance_whitelist"),
    ("api_keys:manage", "api_keys"),
)


def upgrade() -> None:
    for code, module in _MODULE_FIXES:
        op.execute(
            sa.text(
                "UPDATE permissions SET module = :module WHERE code = :code AND module = 'system'"
            ).bindparams(code=code, module=module)
        )


def downgrade() -> None:
    for code, module in _MODULE_FIXES:
        op.execute(
            sa.text(
                "UPDATE permissions SET module = 'system' WHERE code = :code AND module = :module"
            ).bindparams(code=code, module=module)
        )
