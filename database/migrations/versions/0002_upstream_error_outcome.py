"""Allow 'upstream_error' as a tool invocation outcome (failures caused by an upstream system, e.g. the ERP).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-10
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD = "outcome IN ('success', 'tool_error', 'forbidden', 'internal_error')"
_NEW = "outcome IN ('success', 'tool_error', 'upstream_error', 'forbidden', 'internal_error')"


def upgrade() -> None:
    op.drop_constraint("ck_tool_invocations_outcome_valid", "tool_invocations", type_="check")
    op.create_check_constraint("ck_tool_invocations_outcome_valid", "tool_invocations", _NEW)


def downgrade() -> None:
    # Rows recorded as upstream_error must be reclassified before the narrower constraint can return.
    op.execute("UPDATE tool_invocations SET outcome = 'internal_error' WHERE outcome = 'upstream_error'")
    op.drop_constraint("ck_tool_invocations_outcome_valid", "tool_invocations", type_="check")
    op.create_check_constraint("ck_tool_invocations_outcome_valid", "tool_invocations", _OLD)
