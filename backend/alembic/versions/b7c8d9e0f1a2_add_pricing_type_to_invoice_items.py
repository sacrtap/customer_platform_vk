"""add pricing_type snapshot to invoice items

Revision ID: b7c8d9e0f1a2
Revises: a6b7c8d9e0f1
Create Date: 2026-12-01 10:00:00.000000

结算单扣款口径（B 口径）：包年明细只作应收凭据，不扣客户余额。
判定依据是明细的计费类型，原实现只能实时 JOIN pricing_rules.pricing_type，
规则事后被编辑会漂移已生成单的扣款范围。本列即计费类型冻结快照。

- 生成结算单时写入（invoice_items.pricing_type）
- 历史行回填：取回填时刻 pricing_rules.pricing_type，与旧实现实时判断结果一致，
  因此上线瞬间判定行为零跳变
- pricing_rule_id 为 NULL 的手工/导入明细保持 NULL，判定时视为可扣（与旧行为一致）

回填按 id 窗口分批执行（invoice_items.pricing_rule_id 无索引，避免长事务），
条件 pricing_type IS NULL 保证幂等可重跑。
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "b7c8d9e0f1a2"
down_revision: Union[str, None] = "a6b7c8d9e0f1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_BACKFILL_BATCH_SIZE = 5000


def upgrade() -> None:
    op.add_column(
        "invoice_items",
        sa.Column(
            "pricing_type",
            sa.String(length=20),
            nullable=True,
            comment="计费类型冻结快照（fixed/tiered/package）",
        ),
    )

    # 分批回填：取当前规则类型，与旧实现实时判断结果一致
    conn = op.get_bind()
    while True:
        result = conn.execute(
            sa.text(
                """
                UPDATE invoice_items AS t
                SET pricing_type = r.pricing_type
                FROM pricing_rules AS r
                WHERE t.pricing_rule_id = r.id
                  AND t.pricing_type IS NULL
                  AND t.id IN (
                      SELECT i.id
                      FROM invoice_items AS i
                      WHERE i.pricing_type IS NULL
                        AND i.pricing_rule_id IS NOT NULL
                      LIMIT :batch_size
                  )
                """
            ),
            {"batch_size": _BACKFILL_BATCH_SIZE},
        )
        if not result.rowcount:
            break


def downgrade() -> None:
    op.drop_column("invoice_items", "pricing_type")
