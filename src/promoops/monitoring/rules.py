"""Deterministic alert rules (spec 5, FR-5-2/5-3). Pure: inputs are validated service results.

Alerts carry codes and identifiers only, never upstream free text (ERP notes, carrier event text), so an
injected instruction can never surface in the dashboard as an "alert".
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC
from typing import Any, Literal

from promoops.inventory.schemas import InventoryLevelView
from promoops.logistics.schemas import ShipmentExceptionView
from promoops.orders.schemas import OpenOrderView

Severity = Literal["INFO", "WARNING", "CRITICAL"]
LATE_DAYS_CRITICAL = 5


@dataclass(frozen=True)
class AlertCandidate:
    kind: str
    severity: Severity
    dedupe_key: str
    subject: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class IntegrationResult:
    integration: str
    status: Literal["UP", "DEGRADED", "DOWN"]
    latency_ms: int | None
    error_code: str | None


def inventory_alerts(levels: Iterable[InventoryLevelView]) -> list[AlertCandidate]:
    out: list[AlertCandidate] = []
    for lvl in levels:
        where = f"{lvl.sku} at {lvl.warehouse_code}"
        if lvl.below_safety_stock:
            out.append(
                AlertCandidate(
                    kind="LOW_STOCK",
                    severity="CRITICAL" if lvl.available_to_promise <= 0 else "WARNING",
                    dedupe_key=f"LOW_STOCK:{lvl.sku}:{lvl.warehouse_code}",
                    subject=where,
                    message=f"{where}: {lvl.available_to_promise} available to promise, "
                    f"safety stock {lvl.safety_stock}.",
                    details={
                        "sku": lvl.sku,
                        "warehouse_code": lvl.warehouse_code,
                        "on_hand": lvl.on_hand,
                        "available_to_promise": lvl.available_to_promise,
                        "safety_stock": lvl.safety_stock,
                    },
                )
            )
        if lvl.is_stale:
            out.append(
                AlertCandidate(
                    kind="STALE_INVENTORY",
                    severity="INFO",
                    dedupe_key=f"STALE_INVENTORY:{lvl.sku}:{lvl.warehouse_code}",
                    subject=where,
                    message=f"{where}: stock last updated {lvl.last_updated_at.astimezone(UTC):%Y-%m-%d %H:%M} UTC.",  # noqa: E501
                    details={
                        "sku": lvl.sku,
                        "warehouse_code": lvl.warehouse_code,
                        "last_updated_at": lvl.last_updated_at.isoformat(),
                    },
                )
            )
    return out


def order_alerts(orders: Iterable[OpenOrderView]) -> list[AlertCandidate]:
    out: list[AlertCandidate] = []
    for o in orders:
        ref = f"{o.purchase_order_number} / {o.factory_order_number}"
        base = {
            "purchase_order_number": o.purchase_order_number,
            "factory_order_number": o.factory_order_number,
            "lifecycle": o.lifecycle.value,
            "expected_ship_date": _iso(o.expected_ship_date),
            "expected_delivery_date": _iso(o.expected_delivery_date),
            "requested_in_hands_date": _iso(o.requested_in_hands_date),
        }
        if o.is_delayed:
            out.append(
                AlertCandidate(
                    kind="ORDER_DELAYED",
                    severity="CRITICAL" if o.days_late >= LATE_DAYS_CRITICAL else "WARNING",
                    dedupe_key=f"ORDER_DELAYED:{o.purchase_order_number}:{o.factory_order_number}",
                    subject=ref,
                    message=f"{ref} is {o.days_late} day(s) late "
                    f"({', '.join(r.value for r in o.delay_reasons)}).",
                    details={
                        **base,
                        "days_late": o.days_late,
                        "delay_reasons": [r.value for r in o.delay_reasons],
                    },
                )
            )
        elif o.at_risk:
            out.append(
                AlertCandidate(
                    kind="ORDER_AT_RISK",
                    severity="WARNING",
                    dedupe_key=f"ORDER_AT_RISK:{o.purchase_order_number}:{o.factory_order_number}",
                    subject=ref,
                    message=f"{ref} is expected {_iso(o.expected_delivery_date)}, after the in-hands date "
                    f"{_iso(o.requested_in_hands_date)}.",
                    details=base,
                )
            )
    return out


def shipment_alerts(shipments: Sequence[ShipmentExceptionView]) -> list[AlertCandidate]:
    return [
        AlertCandidate(
            kind="SHIPMENT_EXCEPTION",
            severity="WARNING",
            dedupe_key=f"SHIPMENT_EXCEPTION:{s.tracking_number}",
            subject=s.tracking_number,
            message=f"Shipment {s.tracking_number} reports an exception "
            f"({s.exception_reason or 'UNSPECIFIED'}).",
            details={
                "tracking_number": s.tracking_number,
                "exception_reason": s.exception_reason,
                "is_late": s.is_late,
                "promised_delivery_date": s.promised_delivery_date.isoformat(),
            },
        )
        for s in shipments
    ]


def integration_alerts(results: Iterable[IntegrationResult]) -> list[AlertCandidate]:
    out: list[AlertCandidate] = []
    for r in results:
        if r.status == "UP":
            continue
        out.append(
            AlertCandidate(
                kind="INTEGRATION_DOWN" if r.status == "DOWN" else "INTEGRATION_DEGRADED",
                severity="CRITICAL" if r.status == "DOWN" else "WARNING",
                dedupe_key=f"INTEGRATION:{r.integration}",
                subject=r.integration,
                message=f"{r.integration} is {r.status}" + (f" ({r.error_code})." if r.error_code else "."),
                details={
                    "integration": r.integration,
                    "latency_ms": r.latency_ms,
                    "error_code": r.error_code,
                },
            )
        )
    return out


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None
