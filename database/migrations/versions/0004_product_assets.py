"""Product assets (spec sheets, templates, sample artwork) stored in object storage (spec 2d, FR-2d-2).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "product_assets",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_code", sa.String(32), nullable=False),
        sa.Column("asset_type", sa.String(32), nullable=False),
        sa.Column("object_key", sa.String(512), nullable=False),
        sa.Column("filename", sa.String(128), nullable=False),
        sa.Column("content_type", sa.String(100), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        # MD5 hex = S3 ETag of a single-part upload; compared with HEAD before signing (review R2d-02).
        sa.Column("etag_md5", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_product_assets")),
        sa.UniqueConstraint("object_key", name=op.f("uq_product_assets_object_key")),
        sa.CheckConstraint(
            "asset_type IN ('SPEC_SHEET', 'DECORATION_TEMPLATE', 'SAMPLE_ARTWORK')",
            name=op.f("ck_product_assets_asset_type_valid"),
        ),
        sa.CheckConstraint("size_bytes > 0", name=op.f("ck_product_assets_size_positive")),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_product_assets_sha256_format")),
        sa.CheckConstraint("etag_md5 ~ '^[0-9a-f]{32}$'", name=op.f("ck_product_assets_etag_md5_format")),
        sa.CheckConstraint("object_key ~ '^products/[A-Z0-9-]+/[a-z_]+/[a-z0-9._-]+$'", name=op.f("ck_product_assets_key_format")),
    )
    op.create_index(op.f("ix_product_assets_product_code"), "product_assets", ["product_code"])


def downgrade() -> None:
    op.drop_table("product_assets")
