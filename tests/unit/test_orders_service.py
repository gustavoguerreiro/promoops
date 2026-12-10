"""OrdersService with a scripted ERP: page cap and truncation (review R2a-12)."""

from datetime import UTC, date, datetime

from promoops.orders.domain import OpenOrderRecord
from promoops.orders.service import OrdersService

NOW = datetime(2026, 12, 10, 15, 0, tzinfo=UTC)  # 10:00 in New York


class PagedErp:
    def __init__(self, total_pages: int, per_page: int) -> None:
        self.total_pages, self.per_page, self.calls = total_pages, per_page, 0

    async def get_open_orders_page(
        self, page_number: int, page_size: int
    ) -> tuple[list[OpenOrderRecord], int]:
        self.calls += 1
        late = date(2026, 12, 9)
        rows = [
            OpenOrderRecord(f"PO-{page_number:03d}{i:02d}00", f"F{page_number}{i}", 30, late, None, None)
            for i in range(self.per_page)
        ]
        return rows, self.total_pages

    async def get_order_status(self, purchase_order_number: str) -> object:
        raise NotImplementedError

    async def get_purchase_order(self, purchase_order_number: str) -> object:
        raise NotImplementedError


async def test_page_cap_bounds_fan_out_and_sets_truncated() -> None:
    erp = PagedErp(total_pages=50, per_page=3)
    service = OrdersService(erp, clock=lambda: NOW, page_size=3, max_pages=4)  # type: ignore[arg-type]
    result = await service.list_delayed_orders(limit=100)
    assert erp.calls == 4
    assert result.orders_scanned == 12 and len(result.orders) == 12
    assert result.truncated is True


async def test_business_date_uses_new_york_not_utc() -> None:
    erp = PagedErp(total_pages=1, per_page=1)
    late_night_utc = datetime(2026, 12, 10, 3, 0, tzinfo=UTC)  # still Dec 9 in New York
    service = OrdersService(erp, clock=lambda: late_night_utc)  # type: ignore[arg-type]
    result = await service.list_delayed_orders(limit=10)
    assert result.as_of_business_date == date(2026, 12, 9)
    assert result.orders == []  # an order due Dec 9 is not late on Dec 9
