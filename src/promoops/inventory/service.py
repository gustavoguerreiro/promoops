"""Inventory application service: the single implementation behind both the MCP tool and the REST API."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from promoops.inventory import repository
from promoops.inventory.domain import WarehouseStock, decide_availability, is_stale
from promoops.inventory.schemas import (
    AllocationLine,
    StockAvailabilityQuery,
    StockAvailabilityResult,
    WarehouseAvailability,
)

SOURCE_SYSTEM = "promoops-inventory-db"


class InventoryError(Exception):
    """A business-level failure with a stable, client-visible code."""

    code: str = "INVENTORY_ERROR"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class SkuNotFoundError(InventoryError):
    code = "SKU_NOT_FOUND"


class SkuDiscontinuedError(InventoryError):
    code = "SKU_DISCONTINUED"


class UnknownWarehouseError(InventoryError):
    code = "UNKNOWN_WAREHOUSE"


def _utcnow() -> datetime:
    return datetime.now(UTC)


class InventoryService:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        stale_after: timedelta,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._session_factory = session_factory
        self._stale_after = stale_after
        self._clock = clock

    async def check_availability(self, query: StockAvailabilityQuery) -> StockAvailabilityResult:
        async with self._session_factory() as session:
            variant = await repository.get_variant_by_sku(session, query.sku)
            if variant is None:
                raise SkuNotFoundError(f"No product variant with SKU {query.sku}.")
            if not (variant.is_active and variant.product.is_active):
                raise SkuDiscontinuedError(f"SKU {query.sku} is discontinued and cannot be supplied.")

            if query.warehouse_codes is not None:
                known = await repository.get_active_warehouse_codes(session, query.warehouse_codes)
                unknown = sorted(set(query.warehouse_codes) - known)
                if unknown:
                    raise UnknownWarehouseError(
                        f"Unknown or inactive warehouse code(s): {', '.join(unknown)}."
                    )

            levels = await repository.list_levels_for_variant(session, variant.id, query.warehouse_codes)

        now = self._clock()
        stocks = [
            WarehouseStock(
                warehouse_code=lvl.warehouse.code,
                on_hand=lvl.quantity_on_hand,
                reserved=lvl.quantity_reserved,
                safety_stock=lvl.safety_stock,
                last_updated_at=lvl.last_updated_at,
            )
            for lvl in levels
        ]
        decision = decide_availability(
            stocks, query.quantity, allow_split_shipment=query.allow_split_shipment
        )

        warehouses = [
            WarehouseAvailability(
                warehouse_code=lvl.warehouse.code,
                warehouse_name=lvl.warehouse.name,
                city=lvl.warehouse.city,
                state=lvl.warehouse.state,
                on_hand=stock.on_hand,
                reserved=stock.reserved,
                available_to_promise=stock.available_to_promise,
                safety_stock=stock.safety_stock,
                allocatable=stock.allocatable,
                below_safety_stock=stock.below_safety_stock,
                last_updated_at=stock.last_updated_at,
                is_stale=is_stale(stock.last_updated_at, now, self._stale_after),
            )
            for lvl, stock in zip(levels, stocks, strict=True)
        ]

        notes = list(decision.notes)
        stale_codes = [w.warehouse_code for w in warehouses if w.is_stale]
        if stale_codes:
            notes.append(
                f"Inventory data for {', '.join(stale_codes)} is older than "
                f"{int(self._stale_after.total_seconds() // 3600)}h; revalidate before committing."
            )
        if query.warehouse_codes is not None:
            without_stock_record = sorted(set(query.warehouse_codes) - {w.warehouse_code for w in warehouses})
            if without_stock_record:
                notes.append(f"Warehouse(s) {', '.join(without_stock_record)} do not stock this SKU.")
        if not warehouses:
            notes.append("No warehouse holds stock records for this SKU.")

        attributes = [
            f"Color: {variant.color}" if variant.color else "",
            f"Size: {variant.size}" if variant.size else "",
        ]
        return StockAvailabilityResult(
            sku=variant.sku,
            product_name=variant.product.name,
            variant_description="; ".join(a for a in attributes if a),
            product_description=variant.product.description,
            requested_quantity=query.quantity,
            status=decision.status,
            can_fulfill=decision.can_fulfill,
            total_available_to_promise=decision.total_available_to_promise,
            total_allocatable=decision.total_allocatable,
            shortfall=decision.shortfall,
            allocation_plan=[
                AllocationLine(warehouse_code=a.warehouse_code, quantity=a.quantity)
                for a in decision.allocation_plan
            ],
            warehouses=warehouses,
            data_as_of=min((w.last_updated_at for w in warehouses), default=None),
            stale_data=bool(stale_codes),
            source_system=SOURCE_SYSTEM,
            notes=notes,
        )
