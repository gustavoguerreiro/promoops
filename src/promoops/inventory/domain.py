"""Pure inventory allocation rules. No I/O, so the rules are exhaustively unit-testable.

Rules (specs/MCP_CONTRACTS.md, check_stock_availability):
1. ATP = max(0, on_hand - reserved); allocatable = max(0, ATP - safety_stock).
2. Prefer one warehouse: the one with the most allocatable stock (ties broken by code).
3. Otherwise, if split shipments are allowed, allocate greedily by descending allocatable stock.
4. Enough allocatable stock only across warehouses, split disallowed: REQUIRES_SPLIT_SHIPMENT.
5. If only possible by consuming safety stock: REQUIRES_SAFETY_STOCK.
6. Otherwise INSUFFICIENT_STOCK.
Statuses 4 and 5 are deliberately not "fulfillable": they need a human decision.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum


class AvailabilityStatus(StrEnum):
    FULFILLABLE_SINGLE_WAREHOUSE = "FULFILLABLE_SINGLE_WAREHOUSE"
    FULFILLABLE_SPLIT_SHIPMENT = "FULFILLABLE_SPLIT_SHIPMENT"
    REQUIRES_SPLIT_SHIPMENT = "REQUIRES_SPLIT_SHIPMENT"
    REQUIRES_SAFETY_STOCK = "REQUIRES_SAFETY_STOCK"
    INSUFFICIENT_STOCK = "INSUFFICIENT_STOCK"


@dataclass(frozen=True)
class WarehouseStock:
    warehouse_code: str
    on_hand: int
    reserved: int
    safety_stock: int
    last_updated_at: datetime

    @property
    def available_to_promise(self) -> int:
        # Reserved can exceed on-hand when orders are over-committed; clamp rather than go negative.
        return max(0, self.on_hand - self.reserved)

    @property
    def allocatable(self) -> int:
        return max(0, self.available_to_promise - self.safety_stock)

    @property
    def below_safety_stock(self) -> bool:
        return self.available_to_promise < self.safety_stock


@dataclass(frozen=True)
class Allocation:
    warehouse_code: str
    quantity: int


@dataclass(frozen=True)
class AvailabilityDecision:
    status: AvailabilityStatus
    allocation_plan: tuple[Allocation, ...]
    total_available_to_promise: int
    total_allocatable: int
    shortfall: int
    notes: tuple[str, ...]

    @property
    def can_fulfill(self) -> bool:
        return self.status in (
            AvailabilityStatus.FULFILLABLE_SINGLE_WAREHOUSE,
            AvailabilityStatus.FULFILLABLE_SPLIT_SHIPMENT,
        )


def decide_availability(
    stocks: list[WarehouseStock], quantity: int, *, allow_split_shipment: bool
) -> AvailabilityDecision:
    if quantity <= 0:
        raise ValueError("quantity must be positive")

    total_atp = sum(s.available_to_promise for s in stocks)
    total_allocatable = sum(s.allocatable for s in stocks)
    shortfall = max(0, quantity - total_allocatable)
    # Deterministic order: most allocatable first, then warehouse code.
    ranked = sorted(stocks, key=lambda s: (-s.allocatable, s.warehouse_code))

    if ranked and ranked[0].allocatable >= quantity:
        best = ranked[0]
        return AvailabilityDecision(
            status=AvailabilityStatus.FULFILLABLE_SINGLE_WAREHOUSE,
            allocation_plan=(Allocation(best.warehouse_code, quantity),),
            total_available_to_promise=total_atp,
            total_allocatable=total_allocatable,
            shortfall=0,
            notes=(),
        )

    if total_allocatable >= quantity:
        if allow_split_shipment:
            plan: list[Allocation] = []
            remaining = quantity
            for stock in ranked:
                if remaining == 0:
                    break
                take = min(stock.allocatable, remaining)
                if take > 0:
                    plan.append(Allocation(stock.warehouse_code, take))
                    remaining -= take
            return AvailabilityDecision(
                status=AvailabilityStatus.FULFILLABLE_SPLIT_SHIPMENT,
                allocation_plan=tuple(plan),
                total_available_to_promise=total_atp,
                total_allocatable=total_allocatable,
                shortfall=0,
                notes=(f"Requires shipping from {len(plan)} warehouses.",),
            )
        return AvailabilityDecision(
            status=AvailabilityStatus.REQUIRES_SPLIT_SHIPMENT,
            allocation_plan=(),
            total_available_to_promise=total_atp,
            total_allocatable=total_allocatable,
            shortfall=0,
            notes=(
                "Enough stock exists across warehouses, but no single warehouse can cover the quantity "
                "and split shipment was not allowed.",
            ),
        )

    if total_atp >= quantity:
        return AvailabilityDecision(
            status=AvailabilityStatus.REQUIRES_SAFETY_STOCK,
            allocation_plan=(),
            total_available_to_promise=total_atp,
            total_allocatable=total_allocatable,
            shortfall=shortfall,
            notes=(
                f"Only fulfillable by consuming safety stock ({shortfall} units below the safety buffer).",
                "A human decision is required before committing this quantity.",
            ),
        )

    return AvailabilityDecision(
        status=AvailabilityStatus.INSUFFICIENT_STOCK,
        allocation_plan=(),
        total_available_to_promise=total_atp,
        total_allocatable=total_allocatable,
        shortfall=shortfall,
        notes=(f"Short by {quantity - total_atp} units even if safety stock were released.",),
    )


def is_stale(last_updated_at: datetime, now: datetime, stale_after: timedelta) -> bool:
    return now - last_updated_at > stale_after
