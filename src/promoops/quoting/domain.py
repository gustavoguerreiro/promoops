"""Fulfillment quote rules (spec 3 §5). Pure: no I/O, no clock, Decimal money, business-day calendar.

The inputs are *validated tool results* (our own MCP output contracts). Every figure in the quote is taken
from them or computed here; nothing comes from the model.
"""

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from promoops.catalog.schemas import PriceBreakdownResult, ProductDetailsResult
from promoops.errors import DomainError
from promoops.inventory.schemas import StockAvailabilityResult
from promoops.logistics.calendar import BusinessCalendar
from promoops.logistics.schemas import ShippingCostResult, ShippingQuoteView
from promoops.quoting.schemas import (
    FulfillmentQuoteRequest,
    InventorySummary,
    PricingLines,
    Reason,
    ShipmentPlan,
    Verdict,
)

QUOTE_VALIDITY = timedelta(hours=72)
MAX_PACKAGES_PER_SHIPMENT = 500  # logistics-mcp PackageCount bound
MAX_WEIGHT_PER_SHIPMENT = Decimal("20000.0")  # logistics-mcp TotalWeight bound
_CENTS = Decimal("0.01")
_TENTH = Decimal("0.1")
FULFILLABLE = {"FULFILLABLE_SINGLE_WAREHOUSE", "FULFILLABLE_SPLIT_SHIPMENT"}


class QuoteEvidenceMismatchError(DomainError):
    """A tool result does not answer the question that was asked (wrong SKU, quantity, origin...)."""

    code = "QUOTE_EVIDENCE_MISMATCH"
    audit_outcome = "upstream_error"


class CarrierQuoteExpiredError(DomainError):
    """Every carrier option has already expired: re-quote instead of storing a stale price (review R3-07)."""

    code = "CARRIER_QUOTE_EXPIRED"
    audit_outcome = "upstream_error"


class ShipmentTooLargeError(DomainError):
    code = "SHIPMENT_EXCEEDS_CARRIER_LIMITS"


@dataclass(frozen=True)
class Schedule:
    business_date: date
    production_start: date
    ship_date: date
    deadline: date
    production_exceeds_deadline: bool


@dataclass(frozen=True)
class Consignment:
    origin_warehouse_code: str
    quantity: int
    cartons: int
    total_weight_lb: Decimal


def plan_schedule(
    today: date, calendar: BusinessCalendar, *, production_business_days: int, required_business_days: int
) -> Schedule:
    """Production starts on the first business day on/after today (assumes artwork approved today)."""
    start = calendar.next_business_day_on_or_after(today)
    ship = calendar.add_business_days(start, production_business_days)
    deadline = calendar.add_business_days(start, required_business_days)
    return Schedule(today, start, ship, deadline, production_business_days > required_business_days)


def plan_consignments(
    allocation: Sequence[tuple[str, int]], *, units_per_carton: int, carton_weight_lb: Decimal
) -> list[Consignment]:
    """One consignment per allocated warehouse: cartons = ceil(qty / units per carton), weight = cartons x
    full-carton weight (a partial carton is charged as full: conservative)."""
    out = []
    for origin, qty in allocation:
        if qty <= 0:
            raise QuoteEvidenceMismatchError("The allocation plan contains a non-positive quantity.")
        cartons = math.ceil(qty / units_per_carton)
        weight = (Decimal(cartons) * carton_weight_lb).quantize(_TENTH, rounding=ROUND_HALF_UP)
        if cartons > MAX_PACKAGES_PER_SHIPMENT or weight > MAX_WEIGHT_PER_SHIPMENT:
            raise ShipmentTooLargeError(
                f"Shipment from {origin} ({cartons} cartons, {weight} lb) exceeds the carrier's limits; "
                "it needs manual freight planning."
            )
        out.append(Consignment(origin, qty, cartons, weight))
    return out


def select_service(
    quotes: Sequence[ShippingQuoteView], deadline: date, now: datetime
) -> tuple[ShippingQuoteView, bool]:
    """Cheapest unexpired service arriving by the deadline; if none does, the fastest (flagged as a miss)."""
    if not quotes:
        raise QuoteEvidenceMismatchError("The carrier returned no service options.")
    quotes = [q for q in quotes if q.quote_expires_at > now]
    if not quotes:
        raise CarrierQuoteExpiredError("Every carrier rate has already expired; request freight again.")
    on_time = [q for q in quotes if q.estimated_delivery_date <= deadline]
    if on_time:
        return min(on_time, key=lambda q: (q.amount, q.estimated_delivery_date, q.service_level)), True
    return min(quotes, key=lambda q: (q.estimated_delivery_date, q.amount, q.service_level)), False


def check_price(price: PriceBreakdownResult, request: FulfillmentQuoteRequest) -> None:
    if (price.sku, price.quantity, price.decoration_method_code, price.imprint_colors, price.locations) != (
        request.sku,
        request.quantity,
        request.decoration_method_code,
        request.imprint_colors,
        request.locations,
    ):
        raise QuoteEvidenceMismatchError("The price breakdown does not match the requested item.")


def check_details(details: ProductDetailsResult, price: PriceBreakdownResult) -> None:
    if details.product_code != price.product_code or details.currency != price.currency:
        raise QuoteEvidenceMismatchError("Product details do not match the priced product.")
    if price.sku not in {v.sku for v in details.variants}:
        raise QuoteEvidenceMismatchError("The priced SKU is not a variant of this product.")


def check_availability(availability: StockAvailabilityResult, request: FulfillmentQuoteRequest) -> None:
    if availability.sku != request.sku or availability.requested_quantity != request.quantity:
        raise QuoteEvidenceMismatchError("Stock availability does not match the requested item.")
    if availability.can_fulfill and sum(a.quantity for a in availability.allocation_plan) != request.quantity:
        raise QuoteEvidenceMismatchError("The allocation plan does not add up to the requested quantity.")


def check_shipping(
    shipping: ShippingCostResult, consignment: Consignment, request: FulfillmentQuoteRequest, ship_date: date
) -> None:
    if (
        shipping.origin_warehouse_code != consignment.origin_warehouse_code
        or shipping.destination_postal_code != request.destination_postal_code
        or shipping.total_weight_lb != consignment.total_weight_lb
        or shipping.package_count != consignment.cartons
    ):
        raise QuoteEvidenceMismatchError("A freight quote does not match the planned consignment.")
    if any(q.ship_date != ship_date for q in shipping.quotes):
        # The carrier rolled the date (holiday mismatch between calendars): our deadline maths would be off.
        raise QuoteEvidenceMismatchError("The carrier quoted a different ship date than planned.")


def money(value: Decimal) -> Decimal:
    return value.quantize(_CENTS, rounding=ROUND_HALF_UP)


def inventory_summary(availability: StockAvailabilityResult) -> InventorySummary:
    return InventorySummary(
        status=availability.status,
        can_fulfill=availability.can_fulfill,
        total_allocatable=availability.total_allocatable,
        shortfall=availability.shortfall,
        data_as_of=availability.data_as_of,
        stale_data=availability.stale_data,
        allocation=[
            {"warehouse_code": a.warehouse_code, "quantity": a.quantity} for a in availability.allocation_plan
        ],
    )


def pricing_lines(price: PriceBreakdownResult) -> PricingLines:
    return PricingLines(
        currency=price.currency,
        tier_min_quantity=price.tier_min_quantity,
        unit_price=price.unit_price,
        product_subtotal=price.product_subtotal,
        setup_total=price.setup_total,
        run_charge_total=price.run_charge_total,
        merchandise_total=price.grand_total,
        decorated_unit_price=price.decorated_unit_price,
        pricing_version=price.pricing_version,
    )


def shipment_plan(
    consignment: Consignment,
    chosen: ShippingQuoteView,
    meets: bool,
    deadline: date,
    calendar: BusinessCalendar,
) -> ShipmentPlan:
    slack = calendar.business_days_between(chosen.estimated_delivery_date, deadline) if meets else 0
    return ShipmentPlan(
        origin_warehouse_code=consignment.origin_warehouse_code,
        quantity=consignment.quantity,
        cartons=consignment.cartons,
        total_weight_lb=consignment.total_weight_lb,
        service_level=chosen.service_level,
        freight_amount=money(chosen.amount),
        currency=chosen.currency,
        ship_date=chosen.ship_date,
        transit_business_days=chosen.transit_business_days,
        estimated_delivery_date=chosen.estimated_delivery_date,
        meets_deadline=meets,
        slack_business_days=slack,
        carrier_quote_expires_at=chosen.quote_expires_at,
    )


def decide(
    availability: StockAvailabilityResult, schedule: Schedule, shipments: Sequence[ShipmentPlan]
) -> tuple[Verdict, list[Reason]]:
    blocking: list[Reason] = []
    if not availability.can_fulfill:
        blocking.append(
            "REQUIRES_SAFETY_STOCK"
            if availability.status == "REQUIRES_SAFETY_STOCK"
            else "INSUFFICIENT_STOCK"
        )
    if schedule.production_exceeds_deadline:
        blocking.append("PRODUCTION_EXCEEDS_DEADLINE")
    elif any(not s.meets_deadline for s in shipments):
        blocking.append("DEADLINE_MISSED")
    if blocking:
        return "NOT_FEASIBLE", blocking
    risks: list[Reason] = []
    if availability.stale_data:
        risks.append("STALE_INVENTORY_DATA")
    if any(s.slack_business_days == 0 for s in shipments):
        risks.append("NO_SCHEDULE_SLACK")
    return ("AT_RISK", risks) if risks else ("FEASIBLE", [])


def quote_expiry(now: datetime, shipments: Sequence[ShipmentPlan]) -> datetime:
    return min([now + QUOTE_VALIDITY, *(s.carrier_quote_expires_at for s in shipments)])


def evidence_digest(
    request: FulfillmentQuoteRequest, evidence: Sequence[Mapping[str, Any]], business_date: date
) -> str:
    """SHA-256 over canonical JSON of the request and every tool call/result the quote used (spec 3,
    FR-3-6). Phase 4 recomputes it before a PO draft is created from the quote."""
    canonical = json.dumps(
        {
            "request": request.model_dump(mode="json"),
            "business_date": business_date.isoformat(),
            "evidence": list(evidence),
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        default=str,
    )
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()
