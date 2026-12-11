"""Executions of approved purchase orders: claim-before-send, idempotency, uncertainty (spec 4c).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUSES = "'IN_PROGRESS', 'SUBMITTED', 'REJECTED', 'EXECUTION_UNCERTAIN', 'NOT_SENT', 'NEEDS_ATTENTION'"


def upgrade() -> None:
    op.create_table(
        "po_executions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("approval_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("draft_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("requester", sa.String(255), nullable=False),
        sa.Column("client_reference", sa.String(20), nullable=False),
        sa.Column("idempotency_key", sa.String(64), nullable=False),
        sa.Column("payload_digest", sa.String(64), nullable=False),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("erp_purchase_order_number", sa.String(16), nullable=True),
        sa.Column("erp_factory_order_number", sa.String(16), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_error_code", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reconciled_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_po_executions")),
        sa.ForeignKeyConstraint(["approval_id"], ["approval_requests.id"], name=op.f("fk_po_executions_approval_id_approval_requests")),
        sa.UniqueConstraint("approval_id", name=op.f("uq_po_executions_approval_id")),
        # Keys are per requester (review R4c-05): no cross-user collisions or existence oracle.
        sa.UniqueConstraint("requester", "idempotency_key", name=op.f("uq_po_executions_requester")),
        sa.CheckConstraint(f"status IN ({STATUSES})", name=op.f("ck_po_executions_status_valid")),
        sa.CheckConstraint("attempts >= 1", name=op.f("ck_po_executions_attempts_positive")),
        sa.CheckConstraint("idempotency_key ~ '^[A-Za-z0-9_-]{16,64}$'", name=op.f("ck_po_executions_key_format")),
        sa.CheckConstraint(
            "(status <> 'SUBMITTED' OR erp_purchase_order_number IS NOT NULL) "
            "AND (status IN ('SUBMITTED', 'NEEDS_ATTENTION') OR erp_purchase_order_number IS NULL)",
            name=op.f("ck_po_executions_erp_number_consistent"),
        ),
    )
    op.create_index(op.f("ix_po_executions_status"), "po_executions", ["status"])


def downgrade() -> None:
    op.drop_table("po_executions")
