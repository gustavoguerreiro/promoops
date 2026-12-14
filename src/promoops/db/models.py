"""SQLAlchemy ORM models.

The Alembic migrations in ``database/migrations`` are the source of truth for DDL; these models must stay in
sync with them (checked by ``test_models_match_migrations`` in tests/integration/test_inventory_service.py).
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class Product(Base):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    product_code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    # Untrusted free text: may contain prompt-injection payloads. Never interpreted, only returned as data.
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    category: Mapped[str] = mapped_column(String(64))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")

    variants: Mapped[list["ProductVariant"]] = relationship(back_populates="product")


class ProductVariant(Base):
    __tablename__ = "product_variants"
    __table_args__ = (CheckConstraint("sku = upper(sku)", name="sku_uppercase"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    sku: Mapped[str] = mapped_column(String(64), unique=True)
    color: Mapped[str | None] = mapped_column(String(64))
    size: Mapped[str | None] = mapped_column(String(32))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")

    product: Mapped[Product] = relationship(back_populates="variants")


class Warehouse(Base):
    __tablename__ = "warehouses"
    __table_args__ = (
        CheckConstraint("code ~ '^[A-Z]{3}-[0-9]{2}$'", name="code_format"),
        CheckConstraint("postal_code ~ '^[0-9]{5}$'", name="postal_code_format"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    code: Mapped[str] = mapped_column(String(16), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    city: Mapped[str] = mapped_column(String(80))
    state: Mapped[str] = mapped_column(String(2))
    time_zone: Mapped[str] = mapped_column(String(64))
    # Shipping origin for freight quotes; never taken from tool arguments (spec 2b, FR-2b-6).
    postal_code: Mapped[str] = mapped_column(String(5))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")


class InventoryLevel(Base):
    __tablename__ = "inventory_levels"
    __table_args__ = (
        UniqueConstraint("variant_id", "warehouse_id", name="uq_inventory_levels_variant_warehouse"),
        CheckConstraint("quantity_on_hand >= 0", name="on_hand_non_negative"),
        CheckConstraint("quantity_reserved >= 0", name="reserved_non_negative"),
        CheckConstraint("safety_stock >= 0", name="safety_stock_non_negative"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    variant_id: Mapped[int] = mapped_column(ForeignKey("product_variants.id"))
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"), index=True)
    quantity_on_hand: Mapped[int] = mapped_column(Integer)
    quantity_reserved: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    safety_stock: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    warehouse: Mapped[Warehouse] = relationship()
    variant: Mapped[ProductVariant] = relationship()


class ProductAsset(Base):
    """File metadata for objects in the asset bucket. The key is server-generated (asset_registry)."""

    __tablename__ = "product_assets"
    __table_args__ = (
        CheckConstraint(
            "asset_type IN ('SPEC_SHEET', 'DECORATION_TEMPLATE', 'SAMPLE_ARTWORK')",
            name="asset_type_valid",
        ),
        CheckConstraint("size_bytes > 0", name="size_positive"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_format"),
        CheckConstraint("etag_md5 ~ '^[0-9a-f]{32}$'", name="etag_md5_format"),
        CheckConstraint("object_key ~ '^products/[A-Z0-9-]+/[a-z_]+/[a-z0-9._-]+$'", name="key_format"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    product_code: Mapped[str] = mapped_column(String(32), index=True)
    asset_type: Mapped[str] = mapped_column(String(32))
    object_key: Mapped[str] = mapped_column(String(512), unique=True)
    filename: Mapped[str] = mapped_column(String(128))
    content_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    etag_md5: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ToolInvocation(Base):
    __tablename__ = "tool_invocations"
    __table_args__ = (
        CheckConstraint(
            "outcome IN ('success', 'tool_error', 'upstream_error', 'forbidden', 'internal_error')",
            name="outcome_valid",
        ),
        # Audit filters, newest first (migration 0009, measured in docs/performance/DATABASE.md).
        Index("ix_tool_invocations_outcome_occurred_at", "outcome", "occurred_at"),
        Index("ix_tool_invocations_tool_name_occurred_at", "tool_name", "occurred_at"),
        Index("ix_tool_invocations_correlation_id", "correlation_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    server_name: Mapped[str] = mapped_column(String(64))
    tool_name: Mapped[str] = mapped_column(String(64))
    subject: Mapped[str | None] = mapped_column(String(255))
    client_id: Mapped[str | None] = mapped_column(String(255))
    outcome: Mapped[str] = mapped_column(String(16))
    error_code: Mapped[str | None] = mapped_column(String(64))
    duration_ms: Mapped[int] = mapped_column(Integer)
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    arguments: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


_RUN_STATUSES = (
    "'running', 'completed', 'budget_exceeded', 'refused', 'truncated', 'timeout', 'provider_error', "
    "'unsupported', 'failed'"
)


class AgentRun(Base):
    """One agent run: who asked what, which provider answered, how it ended, what it cost (spec 3)."""

    __tablename__ = "agent_runs"
    __table_args__ = (
        CheckConstraint("mode IN ('anthropic', 'scripted')", name="mode_valid"),
        CheckConstraint(f"status IN ({_RUN_STATUSES})", name="status_valid"),
        CheckConstraint("char_length(question) BETWEEN 1 AND 2000", name="question_length"),
        CheckConstraint(
            "model_turns >= 0 AND tool_calls >= 0 AND input_tokens >= 0 AND output_tokens >= 0 "
            "AND cache_creation_input_tokens >= 0 AND cache_read_input_tokens >= 0 "
            "AND estimated_cost_usd >= 0",
            name="counters_non_negative",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    requested_by: Mapped[str] = mapped_column(String(255))
    question: Mapped[str] = mapped_column(Text)
    mode: Mapped[str] = mapped_column(String(16))
    provider_label: Mapped[str] = mapped_column(String(200))
    model: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24))
    stop_reason: Mapped[str | None] = mapped_column(String(64))
    error_code: Mapped[str | None] = mapped_column(String(64))
    answer: Mapped[str | None] = mapped_column(Text)
    model_turns: Mapped[int] = mapped_column(Integer)
    tool_calls: Mapped[int] = mapped_column(Integer)
    input_tokens: Mapped[int] = mapped_column(BigInteger)
    output_tokens: Mapped[int] = mapped_column(BigInteger)
    cache_creation_input_tokens: Mapped[int] = mapped_column(BigInteger)
    cache_read_input_tokens: Mapped[int] = mapped_column(BigInteger)
    estimated_cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    pricing_version: Mapped[str] = mapped_column(String(40))
    cost_includes_unpriced_model: Mapped[bool] = mapped_column(Boolean)
    ungrounded_figures: Mapped[list[str]] = mapped_column(JSONB)
    unavailable_servers: Mapped[dict[str, str]] = mapped_column(JSONB)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgentStep(Base):
    __tablename__ = "agent_steps"
    __table_args__ = (
        UniqueConstraint("run_id", "seq"),
        CheckConstraint("kind IN ('model_turn', 'tool_call', 'workflow_step')", name="kind_valid"),
        CheckConstraint("seq >= 1 AND duration_ms >= 0", name="counters_valid"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_runs.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(128))
    outcome: Mapped[str] = mapped_column(String(16))
    error_code: Mapped[str | None] = mapped_column(String(64))
    duration_ms: Mapped[int] = mapped_column(Integer)
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    arguments: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Quote(Base):
    """A persisted fulfillment quote (spec 3, FR-3-6). Phase 4 drafts POs only from these."""

    __tablename__ = "quotes"
    __table_args__ = (
        CheckConstraint("verdict IN ('FEASIBLE', 'AT_RISK')", name="verdict_valid"),
        CheckConstraint(
            "quantity > 0 AND merchandise_total >= 0 AND freight_total >= 0 "
            "AND grand_total = merchandise_total + freight_total",
            name="totals_consistent",
        ),
        CheckConstraint("expires_at > created_at", name="expiry_after_creation"),
        CheckConstraint("evidence_sha256 ~ '^[0-9a-f]{64}$'", name="digest_format"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_format"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="SET NULL"), index=True
    )
    sku: Mapped[str] = mapped_column(String(64))
    product_code: Mapped[str] = mapped_column(String(32))
    quantity: Mapped[int] = mapped_column(Integer)
    decoration: Mapped[dict[str, Any]] = mapped_column(JSONB)
    destination_postal_code: Mapped[str] = mapped_column(String(5))
    required_business_days: Mapped[int] = mapped_column(Integer)
    verdict: Mapped[str] = mapped_column(String(16))
    merchandise_total: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    freight_total: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    grand_total: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3))
    pricing_version: Mapped[str] = mapped_column(String(40))
    business_date: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    evidence_sha256: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)


class CustomerAssignment(Base):
    """Which person may draft purchase orders for which ERP customer (spec 4b)."""

    __tablename__ = "customer_assignments"
    __table_args__ = (CheckConstraint("customer_number ~ '^C[0-9]{4}$'", name="customer_format"),)

    subject: Mapped[str] = mapped_column(String(255), primary_key=True)
    customer_number: Mapped[str] = mapped_column(String(16), primary_key=True)
    customer_name: Mapped[str] = mapped_column(String(120))


class PurchaseOrderDraft(Base):
    __tablename__ = "purchase_order_drafts"
    __table_args__ = (
        CheckConstraint(
            "status IN ('DRAFT', 'PENDING_APPROVAL', 'APPROVED', 'REJECTED', 'EXPIRED')", name="status_valid"
        ),
        CheckConstraint("amount >= 0", name="amount_non_negative"),
        CheckConstraint("client_reference ~ '^PRO-[A-Z2-7]{10}$'", name="reference_format"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    quote_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("quotes.id"), unique=True)
    requester: Mapped[str] = mapped_column(String(255))
    customer_number: Mapped[str] = mapped_column(String(16))
    customer_name: Mapped[str] = mapped_column(String(120))
    client_reference: Mapped[str] = mapped_column(String(20), unique=True)
    status: Mapped[str] = mapped_column(String(20))
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3))
    content: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ApprovalRequest(Base):
    """A request for a human decision on one draft, bound to the payload digest (ADR-0005, spec 4b)."""

    __tablename__ = "approval_requests"
    __table_args__ = (
        CheckConstraint("status IN ('PENDING', 'APPROVED', 'REJECTED', 'EXPIRED')", name="status_valid"),
        CheckConstraint("payload_digest ~ '^[0-9a-f]{64}$'", name="digest_format"),
        CheckConstraint("expires_at > created_at", name="expiry_after_creation"),
        CheckConstraint("decided_by IS NULL OR decided_by <> requester", name="no_self_approval"),
        CheckConstraint(
            "(decided_by IS NOT NULL AND decided_at IS NOT NULL) = (status IN ('APPROVED', 'REJECTED'))",
            name="decision_consistent",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    draft_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("purchase_order_drafts.id"), unique=True)
    requester: Mapped[str] = mapped_column(String(255))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    payload_digest: Mapped[str] = mapped_column(String(64))
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3))
    status: Mapped[str] = mapped_column(String(16), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[str | None] = mapped_column(String(255))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str | None] = mapped_column(String(500))


_EXECUTION_STATUSES = (
    "'IN_PROGRESS', 'SUBMITTED', 'REJECTED', 'EXECUTION_UNCERTAIN', 'NOT_SENT', 'NEEDS_ATTENTION'"
)


class PoExecution(Base):
    """One execution of one approved draft in the ERP (spec 4c). Claimed before the ERP is called."""

    __tablename__ = "po_executions"
    __table_args__ = (
        CheckConstraint(f"status IN ({_EXECUTION_STATUSES})", name="status_valid"),
        CheckConstraint("attempts >= 1", name="attempts_positive"),
        CheckConstraint("idempotency_key ~ '^[A-Za-z0-9_-]{16,64}$'", name="key_format"),
        CheckConstraint(
            "(status <> 'SUBMITTED' OR erp_purchase_order_number IS NOT NULL) "
            "AND (status IN ('SUBMITTED', 'NEEDS_ATTENTION') OR erp_purchase_order_number IS NULL)",
            name="erp_number_consistent",
        ),
        UniqueConstraint("requester", "idempotency_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    approval_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("approval_requests.id"), unique=True)
    draft_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    requester: Mapped[str] = mapped_column(String(255))
    client_reference: Mapped[str] = mapped_column(String(20))
    idempotency_key: Mapped[str] = mapped_column(String(64))
    payload_digest: Mapped[str] = mapped_column(String(64))
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3))
    status: Mapped[str] = mapped_column(String(24), index=True)
    erp_purchase_order_number: Mapped[str | None] = mapped_column(String(16))
    erp_factory_order_number: Mapped[str | None] = mapped_column(String(16))
    attempts: Mapped[int] = mapped_column(Integer)
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OperationalAlert(Base):
    """Raised and resolved only by background jobs (spec 5, FR-5-3); deduplicated by `dedupe_key`."""

    __tablename__ = "operational_alerts"
    __table_args__ = (
        CheckConstraint("severity IN ('INFO', 'WARNING', 'CRITICAL')", name="severity_valid"),
        CheckConstraint("status IN ('OPEN', 'RESOLVED')", name="status_valid"),
        CheckConstraint("(status = 'RESOLVED') = (resolved_at IS NOT NULL)", name="resolution_consistent"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(32))
    severity: Mapped[str] = mapped_column(String(10))
    dedupe_key: Mapped[str] = mapped_column(String(200), unique=True)
    subject: Mapped[str] = mapped_column(String(120))
    message: Mapped[str] = mapped_column(String(500))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(10), index=True)
    source_job: Mapped[str] = mapped_column(String(40))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class JobExecution(Base):
    __tablename__ = "job_executions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('RUNNING', 'SUCCEEDED', 'FAILED', 'SKIPPED_LOCKED')", name="status_valid"
        ),
        # Latest run per job (overview, abandoned-run cleanup) without scanning history (review R5-14).
        Index("ix_job_executions_job_name_started_at", "job_name", "started_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_name: Mapped[str] = mapped_column(String(40))
    task_id: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(64))
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB)


class IntegrationCheck(Base):
    __tablename__ = "integration_checks"
    __table_args__ = (
        CheckConstraint("status IN ('UP', 'DEGRADED', 'DOWN')", name="status_valid"),
        Index("ix_integration_checks_integration_checked_at", "integration", "checked_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    integration: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(10))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(64))
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
