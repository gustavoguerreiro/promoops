from datetime import UTC, datetime, timedelta

import pytest

from promoops.inventory.domain import (
    AvailabilityStatus,
    WarehouseStock,
    decide_availability,
    is_stale,
)

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def stock(code: str, on_hand: int, reserved: int = 0, safety: int = 0) -> WarehouseStock:
    return WarehouseStock(code, on_hand, reserved, safety, NOW)


class TestStockArithmetic:
    def test_atp_and_allocatable(self) -> None:
        s = stock("ORL-01", 1000, reserved=200, safety=100)
        assert (s.available_to_promise, s.allocatable, s.below_safety_stock) == (800, 700, False)

    def test_over_committed_stock_clamps_to_zero(self) -> None:
        s = stock("DAL-01", 500, reserved=700, safety=50)
        assert (s.available_to_promise, s.allocatable, s.below_safety_stock) == (0, 0, True)

    def test_below_safety_stock(self) -> None:
        assert stock("CHI-01", 150, reserved=100, safety=200).below_safety_stock


class TestDecision:
    def test_single_warehouse_prefers_most_allocatable(self) -> None:
        d = decide_availability(
            [stock("AAA-01", 3000), stock("BBB-01", 5000)], 2000, allow_split_shipment=True
        )
        assert d.status is AvailabilityStatus.FULFILLABLE_SINGLE_WAREHOUSE
        assert [(a.warehouse_code, a.quantity) for a in d.allocation_plan] == [("BBB-01", 2000)]
        assert d.can_fulfill and d.shortfall == 0

    def test_single_warehouse_tie_breaks_by_code(self) -> None:
        d = decide_availability([stock("ZZZ-01", 500), stock("AAA-01", 500)], 100, allow_split_shipment=True)
        assert d.allocation_plan[0].warehouse_code == "AAA-01"

    def test_exact_fit_is_single_warehouse(self) -> None:
        d = decide_availability([stock("AAA-01", 100, safety=0)], 100, allow_split_shipment=False)
        assert d.status is AvailabilityStatus.FULFILLABLE_SINGLE_WAREHOUSE

    def test_split_shipment_greedy_plan(self) -> None:
        stocks = [
            stock("ORL-01", 1400, 100, 100),
            stock("DAL-01", 1300, 0, 100),
            stock("CHI-01", 900, 0, 100),
        ]
        d = decide_availability(stocks, 3000, allow_split_shipment=True)
        assert d.status is AvailabilityStatus.FULFILLABLE_SPLIT_SHIPMENT
        assert [(a.warehouse_code, a.quantity) for a in d.allocation_plan] == [
            ("DAL-01", 1200),
            ("ORL-01", 1200),
            ("CHI-01", 600),
        ]
        assert sum(a.quantity for a in d.allocation_plan) == 3000

    def test_split_plan_never_exceeds_allocatable(self) -> None:
        stocks = [WarehouseStock(f"AA{chr(65 + i)}-01", 100 * (i + 1), 0, 10, NOW) for i in range(7)]
        total = sum(s.allocatable for s in stocks)
        d = decide_availability(stocks, total, allow_split_shipment=True)
        by_code = {s.warehouse_code: s for s in stocks}
        assert all(a.quantity <= by_code[a.warehouse_code].allocatable for a in d.allocation_plan)
        assert sum(a.quantity for a in d.allocation_plan) == total

    def test_split_disallowed_requires_split_decision(self) -> None:
        d = decide_availability(
            [stock("AAA-01", 600), stock("BBB-01", 600)], 1000, allow_split_shipment=False
        )
        assert d.status is AvailabilityStatus.REQUIRES_SPLIT_SHIPMENT
        assert not d.can_fulfill and d.allocation_plan == () and d.shortfall == 0

    def test_requires_safety_stock(self) -> None:
        stocks = [stock("ORL-01", 2000, 0, 800), stock("ATL-01", 1000, 0, 500)]
        d = decide_availability(stocks, 2500, allow_split_shipment=True)
        assert d.status is AvailabilityStatus.REQUIRES_SAFETY_STOCK
        assert not d.can_fulfill
        assert (d.total_available_to_promise, d.total_allocatable, d.shortfall) == (3000, 1700, 800)

    def test_insufficient_stock(self) -> None:
        d = decide_availability([stock("DAL-01", 300, 100, 50)], 1000, allow_split_shipment=True)
        assert d.status is AvailabilityStatus.INSUFFICIENT_STOCK
        assert d.shortfall == 850 and d.allocation_plan == ()

    def test_no_stock_records(self) -> None:
        d = decide_availability([], 1, allow_split_shipment=True)
        assert d.status is AvailabilityStatus.INSUFFICIENT_STOCK

    @pytest.mark.parametrize("qty", [0, -5])
    def test_non_positive_quantity_rejected(self, qty: int) -> None:
        with pytest.raises(ValueError, match="positive"):
            decide_availability([stock("AAA-01", 10)], qty, allow_split_shipment=True)


def test_staleness_boundary() -> None:
    window = timedelta(hours=24)
    assert not is_stale(NOW - window, NOW, window)
    assert is_stale(NOW - window - timedelta(seconds=1), NOW, window)
