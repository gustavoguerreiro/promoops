"""Order domain: ERP status interpretation, delay rule and money arithmetic. Pure, no I/O.

Status code names are project-defined fiction (docs/research/business-domain.md); the ERP's own
`statusName` text is untrusted and only passed through for display.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum

from promoops.errors import DomainError


class Lifecycle(StrEnum):
    RECEIVED = "RECEIVED"
    PRE_PRODUCTION = "PRE_PRODUCTION"
    ON_HOLD = "ON_HOLD"
    IN_PRODUCTION = "IN_PRODUCTION"
    IN_STORAGE = "IN_STORAGE"
    PARTIALLY_SHIPPED = "PARTIALLY_SHIPPED"
    COMPLETE = "COMPLETE"
    CANCELED = "CANCELED"
    UNKNOWN = "UNKNOWN"


STATUS_LIFECYCLE: dict[int, Lifecycle] = {
    10: Lifecycle.RECEIVED,
    11: Lifecycle.ON_HOLD,
    20: Lifecycle.RECEIVED,
    30: Lifecycle.PRE_PRODUCTION,
    40: Lifecycle.ON_HOLD,
    41: Lifecycle.ON_HOLD,
    42: Lifecycle.ON_HOLD,
    43: Lifecycle.ON_HOLD,
    44: Lifecycle.ON_HOLD,
    60: Lifecycle.IN_PRODUCTION,
    70: Lifecycle.IN_STORAGE,
    75: Lifecycle.PARTIALLY_SHIPPED,
    80: Lifecycle.COMPLETE,
    99: Lifecycle.CANCELED,
}
TERMINAL = frozenset({Lifecycle.COMPLETE, Lifecycle.CANCELED})


class DelayReason(StrEnum):
    SHIP_DATE_PASSED = "SHIP_DATE_PASSED"
    DELIVERY_DATE_PASSED = "DELIVERY_DATE_PASSED"


class OrderNotFoundError(DomainError):
    code = "ORDER_NOT_FOUND"


def lifecycle_for(status_code: int) -> Lifecycle:
    # Unknown codes are reported, never fatal: the ERP may add codes before we do.
    return STATUS_LIFECYCLE.get(status_code, Lifecycle.UNKNOWN)


_PO_RE = re.compile(r"^PO-([0-9]{4,10})$")
_ERP_PO_RE = re.compile(r"^[0-9]{4,10}$")


def to_erp_po_number(purchase_order_number: str) -> str:
    match = _PO_RE.match(purchase_order_number)
    if not match:
        raise ValueError("purchase order number must look like PO-12345")
    return match.group(1)


def from_erp_po_number(erp_number: str) -> str:
    erp_number = erp_number.strip()
    if not _ERP_PO_RE.match(erp_number):
        raise ValueError("unexpected ERP purchase order number format")
    return f"PO-{erp_number}"


def delay_reasons(
    lifecycle: Lifecycle, expected_ship: date | None, expected_delivery: date | None, today: date
) -> tuple[DelayReason, ...]:
    """A non-terminal order is late once a promised date is *before* today (due today is not late).

    A partially shipped order has started shipping, so only its delivery promise can be missed.
    """
    if lifecycle in TERMINAL:
        return ()
    reasons: list[DelayReason] = []
    if expected_ship is not None and expected_ship < today and lifecycle is not Lifecycle.PARTIALLY_SHIPPED:
        reasons.append(DelayReason.SHIP_DATE_PASSED)
    if expected_delivery is not None and expected_delivery < today:
        reasons.append(DelayReason.DELIVERY_DATE_PASSED)
    return tuple(reasons)


def at_risk(
    reasons: tuple["DelayReason", ...] | list["DelayReason"],
    expected_delivery: date | None,
    requested_in_hands: date | None,
) -> bool:
    """Spec 5, FR-5-2: open, not yet late, but expected to deliver after the customer's in-hands date."""
    return (
        not reasons
        and expected_delivery is not None
        and requested_in_hands is not None
        and expected_delivery > requested_in_hands
    )


def days_late(
    reasons: tuple[DelayReason, ...], expected_ship: date | None, expected_delivery: date | None, today: date
) -> int:
    late = [0]
    if DelayReason.SHIP_DATE_PASSED in reasons and expected_ship is not None:
        late.append((today - expected_ship).days)
    if DelayReason.DELIVERY_DATE_PASSED in reasons and expected_delivery is not None:
        late.append((today - expected_delivery).days)
    return max(late)


CENT = Decimal("0.01")


def extended_price(quantity: int, unit_price: Decimal) -> Decimal:
    """Money is Decimal end to end; round once per line, half-up to cents (no binary floats anywhere)."""
    return (Decimal(quantity) * unit_price).quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class FactoryOrderStatus:
    factory_order_number: str
    status_code: int
    erp_status_text: str | None
    expected_ship_date: date | None
    expected_delivery_date: date | None
    erp_explanation: str | None
    status_as_of: datetime

    @property
    def lifecycle(self) -> Lifecycle:
        return lifecycle_for(self.status_code)


@dataclass(frozen=True)
class OrderStatusRecord:
    purchase_order_number: str
    factory_orders: tuple[FactoryOrderStatus, ...]


@dataclass(frozen=True)
class PurchaseOrderLineRecord:
    line_number: int
    erp_item_number: str
    description: str
    quantity_ordered: int
    quantity_shipped: int
    unit_price: Decimal
    decoration_code: str | None


@dataclass(frozen=True)
class PurchaseOrderRecord:
    purchase_order_number: str
    customer_number: str
    customer_name: str
    order_date: date
    requested_in_hands_date: date | None
    currency: str
    lines: tuple[PurchaseOrderLineRecord, ...]


@dataclass(frozen=True)
class OpenOrderRecord:
    purchase_order_number: str
    factory_order_number: str
    status_code: int
    expected_ship_date: date | None
    expected_delivery_date: date | None
    requested_in_hands_date: date | None
