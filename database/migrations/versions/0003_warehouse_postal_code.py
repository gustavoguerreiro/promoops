"""Warehouses get a US postal code: the shipping origin for freight quotes (spec 2b, FR-2b-6).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Backfill for the known (synthetic) warehouses; any other row must be given a code before upgrading.
_KNOWN = {"ORL-01": "32801", "DAL-01": "75201", "ATL-01": "30303", "CHI-01": "60601", "RNO-01": "89501"}


def upgrade() -> None:
    op.add_column("warehouses", sa.Column("postal_code", sa.String(5), nullable=True))
    warehouses = sa.table("warehouses", sa.column("code", sa.String), sa.column("postal_code", sa.String))
    for code, postal in _KNOWN.items():
        op.execute(warehouses.update().where(warehouses.c.code == code).values(postal_code=postal))
    bind = op.get_bind()
    missing = bind.execute(sa.text("SELECT count(*) FROM warehouses WHERE postal_code IS NULL")).scalar_one()
    if missing:
        raise RuntimeError(f"{missing} warehouse(s) have no postal code; set them before running 0003")
    op.alter_column("warehouses", "postal_code", nullable=False)
    # op.f(): the name is final; without it the naming convention prefixes it a second time (review I-3).
    op.create_check_constraint(op.f("ck_warehouses_postal_code_format"), "warehouses", "postal_code ~ '^[0-9]{5}$'")


def downgrade() -> None:
    op.drop_constraint(op.f("ck_warehouses_postal_code_format"), "warehouses", type_="check")
    op.drop_column("warehouses", "postal_code")
