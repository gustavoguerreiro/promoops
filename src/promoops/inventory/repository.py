"""Read queries for inventory. Every query uses bound parameters via SQLAlchemy; there is no string SQL."""

from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from promoops.db.models import InventoryLevel, Product, ProductVariant, Warehouse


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


async def list_all_levels(
    session: AsyncSession,
    *,
    search: str | None,
    warehouse_code: str | None,
    limit: int,
    low_stock_only: bool = False,
) -> list[InventoryLevel]:
    """Active variants and warehouses only; `search` is a bound LIKE parameter with wildcards escaped."""
    stmt = (
        select(InventoryLevel)
        .join(InventoryLevel.warehouse)
        .join(InventoryLevel.variant)
        .join(ProductVariant.product)
        .options(
            joinedload(InventoryLevel.warehouse),
            joinedload(InventoryLevel.variant).joinedload(ProductVariant.product),
        )
        .where(Warehouse.is_active.is_(True), ProductVariant.is_active.is_(True), Product.is_active.is_(True))
        .order_by(ProductVariant.sku, Warehouse.code)
        .limit(limit)
    )
    if search:
        escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        stmt = stmt.where(
            ProductVariant.sku.ilike(pattern, escape="\\") | Product.name.ilike(pattern, escape="\\")
        )
    if warehouse_code:
        stmt = stmt.where(Warehouse.code == warehouse_code)
    if low_stock_only:
        # The same rule as WarehouseStock.below_safety_stock, applied before LIMIT so no low-stock row is
        # dropped past the first page of all levels (review R7A-06).
        atp = func.greatest(0, InventoryLevel.quantity_on_hand - InventoryLevel.quantity_reserved)
        stmt = stmt.where(atp < InventoryLevel.safety_stock)
    return list((await session.execute(stmt)).scalars().all())
