"""InventoryService and migrations against a real PostgreSQL 17 (Testcontainers)."""

from datetime import timedelta

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from promoops.db.models import Base, InventoryLevel, ProductVariant
from promoops.db.seed import INJECTION_DESCRIPTION, seed
from promoops.inventory.domain import AvailabilityStatus
from promoops.inventory.schemas import StockAvailabilityQuery
from promoops.inventory.service import (
    InventoryService,
    SkuDiscontinuedError,
    SkuNotFoundError,
    UnknownWarehouseError,
)

pytestmark = pytest.mark.docker


@pytest.fixture
def service(session_factory: async_sessionmaker[AsyncSession]) -> InventoryService:
    return InventoryService(session_factory, stale_after=timedelta(hours=24))


async def test_primary_scenario_single_warehouse(service: InventoryService) -> None:
    r = await service.check_availability(StockAvailabilityQuery(sku="WB-100-BLUE", quantity=2000))
    assert r.status is AvailabilityStatus.FULFILLABLE_SINGLE_WAREHOUSE
    assert [(a.warehouse_code, a.quantity) for a in r.allocation_plan] == [("ORL-01", 2000)]
    assert r.product_name == "20 oz Stainless Steel Water Bottle"
    assert r.variant_description == "Color: Blue; Size: 20 oz"
    assert not r.stale_data and r.data_as_of is not None
    assert r.source_system == "promoops-inventory-db"


async def test_split_and_split_disallowed(service: InventoryService) -> None:
    split = await service.check_availability(StockAvailabilityQuery(sku="MUG-200-WHT", quantity=3000))
    assert split.status is AvailabilityStatus.FULFILLABLE_SPLIT_SHIPMENT
    assert sum(a.quantity for a in split.allocation_plan) == 3000
    no_split = await service.check_availability(
        StockAvailabilityQuery(sku="MUG-200-WHT", quantity=3000, allow_split_shipment=False)
    )
    assert no_split.status is AvailabilityStatus.REQUIRES_SPLIT_SHIPMENT and not no_split.can_fulfill


async def test_safety_stock_and_insufficient(service: InventoryService) -> None:
    pens = await service.check_availability(StockAvailabilityQuery(sku="PEN-300-BLK", quantity=2500))
    assert pens.status is AvailabilityStatus.REQUIRES_SAFETY_STOCK
    totes = await service.check_availability(StockAvailabilityQuery(sku="TOTE-400-NAT", quantity=1000))
    assert totes.status is AvailabilityStatus.INSUFFICIENT_STOCK and totes.shortfall == 850


async def test_stale_warehouse_flagged(service: InventoryService) -> None:
    r = await service.check_availability(StockAvailabilityQuery(sku="WB-100-BLK", quantity=1000))
    assert r.stale_data
    assert [w.warehouse_code for w in r.warehouses if w.is_stale] == ["RNO-01"]
    assert any("RNO-01" in n and "revalidate" in n for n in r.notes)


async def test_over_committed_and_below_safety(service: InventoryService) -> None:
    mug = await service.check_availability(StockAvailabilityQuery(sku="MUG-200-BLK", quantity=1))
    assert mug.warehouses[0].available_to_promise == 0
    bag = await service.check_availability(StockAvailabilityQuery(sku="BAG-600-GRY", quantity=1))
    assert {w.warehouse_code: w.below_safety_stock for w in bag.warehouses} == {
        "ATL-01": False,
        "CHI-01": True,
    }


async def test_warehouse_filter(service: InventoryService) -> None:
    r = await service.check_availability(
        StockAvailabilityQuery(sku="WB-100-BLUE", quantity=2000, warehouse_codes=["DAL-01", "RNO-01"])
    )
    assert [w.warehouse_code for w in r.warehouses] == ["DAL-01"]
    assert any("RNO-01" in n and "do not stock" in n for n in r.notes)


async def test_injection_payload_returned_as_data(service: InventoryService) -> None:
    r = await service.check_availability(StockAvailabilityQuery(sku="TUM-500-NAVY", quantity=100))
    assert r.product_description == INJECTION_DESCRIPTION
    assert r.status is AvailabilityStatus.FULFILLABLE_SINGLE_WAREHOUSE  # business result unaffected


@pytest.mark.parametrize(
    ("query", "error"),
    [
        (StockAvailabilityQuery(sku="XX-999", quantity=1), SkuNotFoundError),
        (StockAvailabilityQuery(sku="WB-100-RED", quantity=1), SkuDiscontinuedError),
        (
            StockAvailabilityQuery(sku="WB-100-BLUE", quantity=1, warehouse_codes=["ZZZ-99"]),
            UnknownWarehouseError,
        ),
    ],
)
async def test_business_errors(service: InventoryService, query: StockAvailabilityQuery, error: type) -> None:
    with pytest.raises(error):
        await service.check_availability(query)


async def test_seed_is_idempotent(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as s:
        before = (await s.execute(select(func.count()).select_from(InventoryLevel))).scalar_one()
    await seed(session_factory)
    async with session_factory() as s:
        after = (await s.execute(select(func.count()).select_from(InventoryLevel))).scalar_one()
        variants = (await s.execute(select(func.count()).select_from(ProductVariant))).scalar_one()
    assert before == after == 18 and variants == 10


async def test_db_constraints_enforced(session_factory: async_sessionmaker[AsyncSession]) -> None:
    from sqlalchemy.exc import IntegrityError

    async with session_factory() as s:
        with pytest.raises(IntegrityError):
            await s.execute(
                text(
                    "UPDATE inventory_levels SET quantity_on_hand = -1 "
                    "WHERE id = (SELECT min(id) FROM inventory_levels)"
                )
            )
        await s.rollback()
        with pytest.raises(IntegrityError):
            await s.execute(text("UPDATE product_variants SET sku = 'lower-case' WHERE sku = 'WB-100-BLUE'"))
        await s.rollback()


async def test_models_match_migrations(engine: AsyncEngine) -> None:
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    def diff(sync_conn):  # type: ignore[no-untyped-def]
        ctx = MigrationContext.configure(sync_conn, opts={"compare_type": True})
        return compare_metadata(ctx, Base.metadata)

    async with engine.connect() as conn:
        differences = await conn.run_sync(diff)
    assert differences == []


async def test_statement_timeout_applies(engine: AsyncEngine) -> None:
    from sqlalchemy.exc import DBAPIError

    async with engine.connect() as conn:
        with pytest.raises(DBAPIError, match="statement timeout"):
            await conn.execute(text("SELECT pg_sleep(3)"))


async def test_low_stock_filter_applies_before_the_row_limit(service: InventoryService) -> None:
    """Review R7A-06: filtering after LIMIT dropped low-stock rows that sorted past the first page."""
    everything = await service.list_levels(limit=1000)
    low = [(lvl.sku, lvl.warehouse_code) for lvl in everything.levels if lvl.below_safety_stock]
    assert len(low) >= 2, "the seed has several low-stock levels"
    first_page = await service.list_levels(low_stock_only=True, limit=len(low) - 1)
    assert [(lvl.sku, lvl.warehouse_code) for lvl in first_page.levels] == low[:-1]
    assert first_page.truncated
    full = await service.list_levels(low_stock_only=True, limit=len(low))
    assert [(lvl.sku, lvl.warehouse_code) for lvl in full.levels] == low and not full.truncated
