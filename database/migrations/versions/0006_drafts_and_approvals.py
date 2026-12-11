"""Customer assignments, purchase-order drafts and approval requests (spec 4b).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "customer_assignments",
        sa.Column("subject", sa.String(255), nullable=False),
        sa.Column("customer_number", sa.String(16), nullable=False),
        sa.Column("customer_name", sa.String(120), nullable=False),
        sa.PrimaryKeyConstraint("subject", "customer_number", name=op.f("pk_customer_assignments")),
        sa.CheckConstraint("customer_number ~ '^C[0-9]{4}$'", name=op.f("ck_customer_assignments_customer_format")),
    )

    op.create_table(
        "purchase_order_drafts",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("quote_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("requester", sa.String(255), nullable=False),
        sa.Column("customer_number", sa.String(16), nullable=False),
        sa.Column("customer_name", sa.String(120), nullable=False),
        sa.Column("client_reference", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("content", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_purchase_order_drafts")),
        sa.ForeignKeyConstraint(["quote_id"], ["quotes.id"], name=op.f("fk_purchase_order_drafts_quote_id_quotes")),
        sa.UniqueConstraint("quote_id", name=op.f("uq_purchase_order_drafts_quote_id")),
        sa.UniqueConstraint("client_reference", name=op.f("uq_purchase_order_drafts_client_reference")),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'PENDING_APPROVAL', 'APPROVED', 'REJECTED', 'EXPIRED')",
            name=op.f("ck_purchase_order_drafts_status_valid"),
        ),
        sa.CheckConstraint("amount >= 0", name=op.f("ck_purchase_order_drafts_amount_non_negative")),
        sa.CheckConstraint("client_reference ~ '^PRO-[A-Z2-7]{10}$'", name=op.f("ck_purchase_order_drafts_reference_format")),
    )

    op.create_table(
        "approval_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("draft_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("requester", sa.String(255), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("payload_digest", sa.String(64), nullable=False),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_by", sa.String(255), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision_note", sa.String(500), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_approval_requests")),
        sa.ForeignKeyConstraint(
            ["draft_id"], ["purchase_order_drafts.id"], name=op.f("fk_approval_requests_draft_id_purchase_order_drafts")
        ),
        sa.UniqueConstraint("draft_id", name=op.f("uq_approval_requests_draft_id")),
        sa.CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'REJECTED', 'EXPIRED')", name=op.f("ck_approval_requests_status_valid")
        ),
        sa.CheckConstraint("payload_digest ~ '^[0-9a-f]{64}$'", name=op.f("ck_approval_requests_digest_format")),
        sa.CheckConstraint("expires_at > created_at", name=op.f("ck_approval_requests_expiry_after_creation")),
        # Separation of duties at the storage layer too (FR-4b-6).
        sa.CheckConstraint("decided_by IS NULL OR decided_by <> requester", name=op.f("ck_approval_requests_no_self_approval")),
        sa.CheckConstraint(
            "(decided_by IS NOT NULL AND decided_at IS NOT NULL) = (status IN ('APPROVED', 'REJECTED'))",
            name=op.f("ck_approval_requests_decision_consistent"),
        ),
    )
    op.create_index(op.f("ix_approval_requests_status"), "approval_requests", ["status"])


def downgrade() -> None:
    op.drop_table("approval_requests")
    op.drop_table("purchase_order_drafts")
    op.drop_table("customer_assignments")
