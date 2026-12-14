"""Audit-query indexes justified by measured plans (spec 7a, FR-7a-3; docs/performance/DATABASE.md).

On 200k synthetic invocations: filtering by outcome discarded ~100k rows per page, and filtering by
correlation ID or tool name fell back to sequential scans.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(op.f("ix_tool_invocations_outcome_occurred_at"), "tool_invocations", ["outcome", "occurred_at"])
    op.create_index(op.f("ix_tool_invocations_tool_name_occurred_at"), "tool_invocations", ["tool_name", "occurred_at"])
    op.create_index(op.f("ix_tool_invocations_correlation_id"), "tool_invocations", ["correlation_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_tool_invocations_correlation_id"), table_name="tool_invocations")
    op.drop_index(op.f("ix_tool_invocations_tool_name_occurred_at"), table_name="tool_invocations")
    op.drop_index(op.f("ix_tool_invocations_outcome_occurred_at"), table_name="tool_invocations")
