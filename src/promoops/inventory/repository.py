"""Read queries for inventory. Every query uses bound parameters via SQLAlchemy; there is no string SQL."""

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from promoops.db.models import InventoryLevel, ProductVariant, Warehouse


async def get_variant_by_sku(session: AsyncSession, sku: str) -> ProductVariant | None:
    stmt = select(ProductVariant).options(joinedload(ProductVariant.product)).where(ProductVariant.sku == sku)
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_active_warehouse_codes(session: AsyncSession, codes: Sequence[str]) -> set[str]:
    stmt = select(Warehouse.code).where(Warehouse.code.in_(codes), Warehouse.is_active.is_(True))
    return set((await session.execute(stmt)).scalars().all())


async def list_levels_for_variant(
    session: AsyncSession, variant_id: int, warehouse_codes: Sequence[str] | None
) -> list[InventoryLevel]:
    stmt = (
        select(InventoryLevel)
        .join(InventoryLevel.warehouse)
        .options(joinedload(InventoryLevel.warehouse))
        .where(InventoryLevel.variant_id == variant_id, Warehouse.is_active.is_(True))
        .order_by(Warehouse.code)
    )
    if warehouse_codes is not None:
        stmt = stmt.where(Warehouse.code.in_(warehouse_codes))
    return list((await session.execute(stmt)).scalars().all())
