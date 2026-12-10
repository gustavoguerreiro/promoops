"""Agent runs, their steps, and persisted fulfillment quotes (spec 3, FR-3-6, FR-3-9).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RUN_STATUSES = (
    "'running', 'completed', 'budget_exceeded', 'refused', 'truncated', 'timeout', 'provider_error', "
    "'unsupported', 'failed'"
)


def upgrade() -> None:
    op.create_table(
        "agent_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("requested_by", sa.String(255), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("provider_label", sa.String(200), nullable=False),
        sa.Column("model", sa.String(64), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("stop_reason", sa.String(64), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("answer", sa.Text(), nullable=True),
        sa.Column("model_turns", sa.Integer(), nullable=False),
        sa.Column("tool_calls", sa.Integer(), nullable=False),
        sa.Column("input_tokens", sa.BigInteger(), nullable=False),
        sa.Column("output_tokens", sa.BigInteger(), nullable=False),
        sa.Column("cache_creation_input_tokens", sa.BigInteger(), nullable=False),
        sa.Column("cache_read_input_tokens", sa.BigInteger(), nullable=False),
        sa.Column("estimated_cost_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("pricing_version", sa.String(40), nullable=False),
        sa.Column("cost_includes_unpriced_model", sa.Boolean(), nullable=False),
        sa.Column("ungrounded_figures", postgresql.JSONB(), nullable=False),
        sa.Column("unavailable_servers", postgresql.JSONB(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_runs")),
        sa.CheckConstraint("mode IN ('anthropic', 'scripted')", name=op.f("ck_agent_runs_mode_valid")),
        sa.CheckConstraint(f"status IN ({RUN_STATUSES})", name=op.f("ck_agent_runs_status_valid")),
        sa.CheckConstraint("char_length(question) BETWEEN 1 AND 2000", name=op.f("ck_agent_runs_question_length")),
        sa.CheckConstraint(
            "model_turns >= 0 AND tool_calls >= 0 AND input_tokens >= 0 AND output_tokens >= 0 "
            "AND cache_creation_input_tokens >= 0 AND cache_read_input_tokens >= 0 "
            "AND estimated_cost_usd >= 0",
            name=op.f("ck_agent_runs_counters_non_negative"),
        ),
    )
    op.create_index(op.f("ix_agent_runs_started_at"), "agent_runs", ["started_at"])

    op.create_table(
        "agent_steps",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("arguments", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_steps")),
        sa.ForeignKeyConstraint(
            ["run_id"], ["agent_runs.id"], name=op.f("fk_agent_steps_run_id_agent_runs"), ondelete="CASCADE"
        ),
        sa.UniqueConstraint("run_id", "seq", name=op.f("uq_agent_steps_run_id")),
        sa.CheckConstraint(
            "kind IN ('model_turn', 'tool_call', 'workflow_step')", name=op.f("ck_agent_steps_kind_valid")
        ),
        sa.CheckConstraint("seq >= 1 AND duration_ms >= 0", name=op.f("ck_agent_steps_counters_valid")),
    )

    op.create_table(
        "quotes",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("sku", sa.String(64), nullable=False),
        sa.Column("product_code", sa.String(32), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("decoration", postgresql.JSONB(), nullable=False),
        sa.Column("destination_postal_code", sa.String(5), nullable=False),
        sa.Column("required_business_days", sa.Integer(), nullable=False),
        sa.Column("verdict", sa.String(16), nullable=False),
        sa.Column("merchandise_total", sa.Numeric(14, 2), nullable=False),
        sa.Column("freight_total", sa.Numeric(14, 2), nullable=False),
        sa.Column("grand_total", sa.Numeric(14, 2), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("pricing_version", sa.String(40), nullable=False),
        sa.Column("business_date", sa.Date(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("evidence_sha256", sa.String(64), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("evidence", postgresql.JSONB(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_quotes")),
        sa.ForeignKeyConstraint(
            ["run_id"], ["agent_runs.id"], name=op.f("fk_quotes_run_id_agent_runs"), ondelete="SET NULL"
        ),
        # Only quotes worth acting on are stored; NOT_FEASIBLE answers have no quote ID (spec 3 §5).
        sa.CheckConstraint("verdict IN ('FEASIBLE', 'AT_RISK')", name=op.f("ck_quotes_verdict_valid")),
        sa.CheckConstraint(
            "quantity > 0 AND merchandise_total >= 0 AND freight_total >= 0 "
            "AND grand_total = merchandise_total + freight_total",
            name=op.f("ck_quotes_totals_consistent"),
        ),
        sa.CheckConstraint("expires_at > created_at", name=op.f("ck_quotes_expiry_after_creation")),
        sa.CheckConstraint("evidence_sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_quotes_digest_format")),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f("ck_quotes_currency_format")),
    )
    op.create_index(op.f("ix_quotes_run_id"), "quotes", ["run_id"])


def downgrade() -> None:
    op.drop_table("quotes")
    op.drop_table("agent_steps")
    op.drop_table("agent_runs")
