"""Operational alerts, job execution records and integration health checks (spec 5).

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "operational_alerts",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("severity", sa.String(10), nullable=False),
        sa.Column("dedupe_key", sa.String(200), nullable=False),
        sa.Column("subject", sa.String(120), nullable=False),
        sa.Column("message", sa.String(500), nullable=False),
        sa.Column("details", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("source_job", sa.String(40), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_operational_alerts")),
        sa.UniqueConstraint("dedupe_key", name=op.f("uq_operational_alerts_dedupe_key")),
        sa.CheckConstraint("severity IN ('INFO', 'WARNING', 'CRITICAL')", name=op.f("ck_operational_alerts_severity_valid")),
        sa.CheckConstraint("status IN ('OPEN', 'RESOLVED')", name=op.f("ck_operational_alerts_status_valid")),
        sa.CheckConstraint("(status = 'RESOLVED') = (resolved_at IS NOT NULL)", name=op.f("ck_operational_alerts_resolution_consistent")),
    )
    op.create_index(op.f("ix_operational_alerts_status"), "operational_alerts", ["status"])

    op.create_table(
        "job_executions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("job_name", sa.String(40), nullable=False),
        sa.Column("task_id", sa.String(64), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("summary", postgresql.JSONB(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_job_executions")),
        sa.CheckConstraint(
            "status IN ('RUNNING', 'SUCCEEDED', 'FAILED', 'SKIPPED_LOCKED')", name=op.f("ck_job_executions_status_valid")
        ),
    )
    op.create_index(op.f("ix_job_executions_started_at"), "job_executions", ["started_at"])
    op.create_index(
        op.f("ix_job_executions_job_name_started_at"), "job_executions", ["job_name", "started_at"]
    )

    op.create_table(
        "integration_checks",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("integration", sa.String(32), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_integration_checks")),
        sa.CheckConstraint("status IN ('UP', 'DEGRADED', 'DOWN')", name=op.f("ck_integration_checks_status_valid")),
    )
    op.create_index(op.f("ix_integration_checks_checked_at"), "integration_checks", ["checked_at"])
    op.create_index(
        op.f("ix_integration_checks_integration_checked_at"),
        "integration_checks",
        ["integration", "checked_at"],
    )


def downgrade() -> None:
    op.drop_table("integration_checks")
    op.drop_table("job_executions")
    op.drop_table("operational_alerts")
