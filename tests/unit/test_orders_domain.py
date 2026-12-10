from datetime import date
from decimal import Decimal

import pytest

from promoops.orders.domain import (
    DelayReason,
    Lifecycle,
    days_late,
    delay_reasons,
    extended_price,
    from_erp_po_number,
    lifecycle_for,
    to_erp_po_number,
)

TODAY = date(2026, 12, 10)
YESTERDAY, TOMORROW = date(2026, 12, 9), date(2026, 12, 11)


@pytest.mark.parametrize(
    ("code", "lifecycle"),
    [(10, Lifecycle.RECEIVED), (42, Lifecycle.ON_HOLD), (60, Lifecycle.IN_PRODUCTION),
     (75, Lifecycle.PARTIALLY_SHIPPED), (80, Lifecycle.COMPLETE), (99, Lifecycle.CANCELED),
     (55, Lifecycle.UNKNOWN), (-1, Lifecycle.UNKNOWN)],
)  # fmt: skip
def test_lifecycle_mapping(code: int, lifecycle: Lifecycle) -> None:
    assert lifecycle_for(code) is lifecycle


class TestDelayRule:
    def test_due_today_is_not_late(self) -> None:
        assert delay_reasons(Lifecycle.IN_PRODUCTION, TODAY, TODAY, TODAY) == ()

    def test_ship_date_passed(self) -> None:
        assert delay_reasons(Lifecycle.ON_HOLD, YESTERDAY, TOMORROW, TODAY) == (DelayReason.SHIP_DATE_PASSED,)

    def test_both_dates_passed(self) -> None:
        reasons = delay_reasons(Lifecycle.ON_HOLD, date(2026, 12, 5), YESTERDAY, TODAY)
        assert reasons == (DelayReason.SHIP_DATE_PASSED, DelayReason.DELIVERY_DATE_PASSED)
        assert days_late(reasons, date(2026, 12, 5), YESTERDAY, TODAY) == 5

    @pytest.mark.parametrize("terminal", [Lifecycle.COMPLETE, Lifecycle.CANCELED])
    def test_terminal_orders_are_never_late(self, terminal: Lifecycle) -> None:
        assert delay_reasons(terminal, date(2026, 1, 1), date(2026, 1, 2), TODAY) == ()

    def test_partially_shipped_only_delivery_counts(self) -> None:
        assert delay_reasons(Lifecycle.PARTIALLY_SHIPPED, YESTERDAY, TOMORROW, TODAY) == ()
        assert delay_reasons(Lifecycle.PARTIALLY_SHIPPED, YESTERDAY, YESTERDAY, TODAY) == (
            DelayReason.DELIVERY_DATE_PASSED,
        )

    def test_missing_dates_are_not_late(self) -> None:
        assert delay_reasons(Lifecycle.RECEIVED, None, None, TODAY) == ()

    def test_unknown_status_still_subject_to_rule(self) -> None:
        assert delay_reasons(Lifecycle.UNKNOWN, YESTERDAY, None, TODAY) == (DelayReason.SHIP_DATE_PASSED,)

    def test_days_late_zero_when_not_late(self) -> None:
        assert days_late((), YESTERDAY, YESTERDAY, TODAY) == 0


@pytest.mark.parametrize(
    ("qty", "price", "expected"),
    [(2000, "4.8500", "9700.00"), (1500, "2.3125", "3468.75"), (3, "0.3333", "1.00"), (1, "0.005", "0.01"),
     (7, "0.0049", "0.03")],
)  # fmt: skip
def test_extended_price_is_decimal_half_up(qty: int, price: str, expected: str) -> None:
    result = extended_price(qty, Decimal(price))
    assert result == Decimal(expected) and str(result) == expected


def test_po_number_mapping_round_trip() -> None:
    assert to_erp_po_number("PO-10245") == "10245"
    assert from_erp_po_number(" 10245  ") == "PO-10245"


@pytest.mark.parametrize(
    "bad", ["10245", "PO-12", "PO-ABC12", "po-10245", "PO-10245; DROP", "PO-12345678901"]
)
def test_po_number_rejects_bad_input(bad: str) -> None:
    with pytest.raises(ValueError, match="PO-"):
        to_erp_po_number(bad)


def test_erp_po_number_format_enforced() -> None:
    with pytest.raises(ValueError, match="ERP"):
        from_erp_po_number("10245<script>")
