"""Deterministic alert rules (spec 5, FR-5-2): same input, same alerts, stable dedupe keys."""

from datetime import UTC, date, datetime
from typing import Any

import pytest

from promoops.inventory.schemas import InventoryLevelView
from promoops.logistics.schemas import ShipmentExceptionView
from promoops.monitoring.rules import (
    IntegrationResult,
    integration_alerts,
    inventory_alerts,
    order_alerts,
    shipment_alerts,
)
from promoops.orders.domain import DelayReason, Lifecycle, at_risk
from promoops.orders.schemas import OpenOrderView


def level(**over: Any) -> InventoryLevelView:
    base: dict[str, Any] = {
        "sku": "MUG-200-BLK",
        "product_name": "Mug",
        "color": "Black",
        "warehouse_code": "DAL-01",
        "warehouse_name": "Dallas",
        "on_hand": 500,
        "reserved": 100,
        "available_to_promise": 400,
        "safety_stock": 100,
        "allocatable": 300,
        "below_safety_stock": False,
        "last_updated_at": datetime(2026, 12, 10, 9, 30, tzinfo=UTC),
        "is_stale": False,
    }
    return InventoryLevelView(**(base | over))


def order(**over: Any) -> OpenOrderView:
    base: dict[str, Any] = {
        "purchase_order_number": "PO-10245",
        "factory_order_number": "F0010245",
        "status_code": 60,
        "lifecycle": Lifecycle.IN_PRODUCTION,
        "expected_ship_date": date(2026, 12, 14),
        "expected_delivery_date": date(2026, 12, 17),
        "requested_in_hands_date": date(2026, 12, 18),
        "days_late": 0,
        "delay_reasons": [],
        "is_delayed": False,
        "at_risk": False,
    }
    return OpenOrderView(**(base | over))


def test_healthy_stock_raises_nothing() -> None:
    assert inventory_alerts([level()]) == []


@pytest.mark.parametrize(("atp", "severity"), [(50, "WARNING"), (0, "CRITICAL"), (-20, "CRITICAL")])
def test_low_stock_severity(atp: int, severity: str) -> None:
    [alert] = inventory_alerts([level(available_to_promise=atp, below_safety_stock=True)])
    assert (alert.kind, alert.severity) == ("LOW_STOCK", severity)
    assert alert.dedupe_key == "LOW_STOCK:MUG-200-BLK:DAL-01"
    assert alert.details["available_to_promise"] == atp


def test_stale_reading_is_informational_and_readable() -> None:
    [alert] = inventory_alerts([level(is_stale=True)])
    assert (alert.kind, alert.severity) == ("STALE_INVENTORY", "INFO")
    assert "2026-12-10 09:30 UTC" in alert.message


def test_low_and_stale_are_separate_alerts() -> None:
    kinds = {a.kind for a in inventory_alerts([level(below_safety_stock=True, is_stale=True)])}
    assert kinds == {"LOW_STOCK", "STALE_INVENTORY"}


@pytest.mark.parametrize(
    ("days", "severity"), [(1, "WARNING"), (4, "WARNING"), (5, "CRITICAL"), (12, "CRITICAL")]
)
def test_delayed_order_severity(days: int, severity: str) -> None:
    [alert] = order_alerts(
        [order(is_delayed=True, days_late=days, delay_reasons=[DelayReason.SHIP_DATE_PASSED])]
    )
    assert (alert.kind, alert.severity) == ("ORDER_DELAYED", severity)
    assert alert.dedupe_key == "ORDER_DELAYED:PO-10245:F0010245"
    assert alert.details["delay_reasons"] == ["SHIP_DATE_PASSED"]


def test_at_risk_order_and_delay_take_precedence() -> None:
    [risk] = order_alerts([order(at_risk=True, expected_delivery_date=date(2026, 12, 20))])
    assert (risk.kind, risk.severity) == ("ORDER_AT_RISK", "WARNING")
    # A late order is reported once, as delayed, even if it is also after the in-hands date.
    both = order_alerts([order(is_delayed=True, at_risk=True, days_late=1)])
    assert [a.kind for a in both] == ["ORDER_DELAYED"]


@pytest.mark.parametrize(
    ("reasons", "delivery", "in_hands", "expected"),
    [
        ((), date(2026, 12, 20), date(2026, 12, 18), True),
        ((), date(2026, 12, 18), date(2026, 12, 18), False),  # same day is on time
        ((DelayReason.SHIP_DATE_PASSED,), date(2026, 12, 20), date(2026, 12, 18), False),  # already late
        ((), None, date(2026, 12, 18), False),
        ((), date(2026, 12, 20), None, False),
    ],
)
def test_at_risk_rule(
    reasons: tuple[DelayReason, ...], delivery: date | None, in_hands: date | None, expected: bool
) -> None:
    assert at_risk(reasons, delivery, in_hands) is expected


def test_shipment_exception_uses_validated_reason_code() -> None:
    view = ShipmentExceptionView(
        tracking_number="PZ0000000003",
        exception_reason="ADDRESS_ISSUE",
        promised_delivery_date=date(2026, 12, 10),
        is_late=True,
        last_event=None,
    )
    [alert] = shipment_alerts([view])
    assert alert.dedupe_key == "SHIPMENT_EXCEPTION:PZ0000000003"
    assert alert.message == "Shipment PZ0000000003 reports an exception (ADDRESS_ISSUE)."
    unspecified = shipment_alerts([view.model_copy(update={"exception_reason": None})])
    assert "UNSPECIFIED" in unspecified[0].message


def test_integration_alerts_only_for_unhealthy_systems() -> None:
    alerts = integration_alerts(
        [
            IntegrationResult("legacy_erp", "UP", 20, None),
            IntegrationResult("carrier_api", "DEGRADED", 1800, None),
            IntegrationResult("object_storage", "DOWN", 5000, "TIMEOUT"),
        ]
    )
    assert [(a.kind, a.severity, a.dedupe_key) for a in alerts] == [
        ("INTEGRATION_DEGRADED", "WARNING", "INTEGRATION:carrier_api"),
        ("INTEGRATION_DOWN", "CRITICAL", "INTEGRATION:object_storage"),
    ]
    assert alerts[1].message == "object_storage is DOWN (TIMEOUT)."


def test_rules_are_deterministic() -> None:
    levels = [level(below_safety_stock=True, available_to_promise=0), level(sku="WB-100-BLK", is_stale=True)]
    assert inventory_alerts(levels) == inventory_alerts(list(levels))
