"""Orders application service: one implementation behind orders-mcp (and later the REST API)."""

from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Protocol
from zoneinfo import ZoneInfo

from promoops.orders.domain import (
    OpenOrderRecord,
    OrderStatusRecord,
    PurchaseOrderRecord,
    at_risk,
    days_late,
    delay_reasons,
    extended_price,
    lifecycle_for,
)
from promoops.orders.schemas import (
    DelayedOrdersResult,
    DelayedOrderView,
    FactoryOrderView,
    OpenOrdersResult,
    OpenOrderView,
    OrderStatusResult,
    PurchaseOrderLineView,
    PurchaseOrderResult,
)

SOURCE_SYSTEM = "legacy-erp-soap"
OPEN_ORDERS_PAGE_SIZE = 100
MAX_OPEN_ORDER_PAGES = 20  # hard cap on ERP fan-out per call (spec 2a §14)


class OrdersErp(Protocol):
    async def get_order_status(self, purchase_order_number: str) -> OrderStatusRecord: ...
    async def get_purchase_order(self, purchase_order_number: str) -> PurchaseOrderRecord: ...
    async def get_open_orders_page(
        self, page_number: int, page_size: int
    ) -> tuple[list[OpenOrderRecord], int]: ...


def _utcnow() -> datetime:
    return datetime.now(UTC)


class OrdersService:
    def __init__(
        self,
        erp: OrdersErp,
        *,
        business_time_zone: str = "America/New_York",
        clock: Callable[[], datetime] = _utcnow,
        page_size: int = OPEN_ORDERS_PAGE_SIZE,
        max_pages: int = MAX_OPEN_ORDER_PAGES,
    ) -> None:
        self._erp = erp
        self._tz = ZoneInfo(business_time_zone)
        self._clock = clock
        self._page_size = page_size
        self._max_pages = max_pages

    def _business_today(self) -> date:
        # "Late" is judged by the business calendar day, not by UTC.
        return self._clock().astimezone(self._tz).date()

    async def get_order_status(self, purchase_order_number: str) -> OrderStatusResult:
        record = await self._erp.get_order_status(purchase_order_number)
        today = self._business_today()
        views = []
        for fo in record.factory_orders:
            reasons = delay_reasons(fo.lifecycle, fo.expected_ship_date, fo.expected_delivery_date, today)
            views.append(
                FactoryOrderView(
                    factory_order_number=fo.factory_order_number,
                    status_code=fo.status_code,
                    lifecycle=fo.lifecycle,
                    erp_status_text=fo.erp_status_text,
                    expected_ship_date=fo.expected_ship_date,
                    expected_delivery_date=fo.expected_delivery_date,
                    erp_explanation=fo.erp_explanation,
                    status_as_of=fo.status_as_of,
                    is_delayed=bool(reasons),
                    delay_reasons=list(reasons),
                    days_late=days_late(reasons, fo.expected_ship_date, fo.expected_delivery_date, today),
                )
            )
        return OrderStatusResult(
            purchase_order_number=record.purchase_order_number,
            factory_orders=views,
            is_delayed=any(v.is_delayed for v in views),
            as_of_business_date=today,
            source_system=SOURCE_SYSTEM,
            retrieved_at=self._clock(),
        )

    async def get_purchase_order(self, purchase_order_number: str) -> PurchaseOrderResult:
        po = await self._erp.get_purchase_order(purchase_order_number)
        lines = [
            PurchaseOrderLineView(
                line_number=line.line_number,
                erp_item_number=line.erp_item_number,
                description=line.description,
                quantity_ordered=line.quantity_ordered,
                quantity_shipped=line.quantity_shipped,
                unit_price=line.unit_price,
                extended_price=extended_price(line.quantity_ordered, line.unit_price),
                decoration_code=line.decoration_code,
            )
            for line in po.lines
        ]
        return PurchaseOrderResult(
            purchase_order_number=po.purchase_order_number,
            customer_number=po.customer_number,
            customer_name=po.customer_name,
            order_date=po.order_date,
            requested_in_hands_date=po.requested_in_hands_date,
            currency=po.currency,
            lines=lines,
            order_total=sum((line.extended_price for line in lines), Decimal("0.00")),
            source_system=SOURCE_SYSTEM,
            retrieved_at=self._clock(),
        )

    async def list_open_orders(self) -> OpenOrdersResult:
        """Every open order with its delay and at-risk flags (spec 5; dashboard and monitoring jobs)."""
        today = self._business_today()
        out: list[OpenOrderView] = []
        scanned, page, total_pages = 0, 1, 1
        while page <= min(total_pages, self._max_pages):
            orders, total_pages = await self._erp.get_open_orders_page(page, self._page_size)
            scanned += len(orders)
            for o in orders:
                lifecycle = lifecycle_for(o.status_code)
                reasons = delay_reasons(lifecycle, o.expected_ship_date, o.expected_delivery_date, today)
                out.append(
                    OpenOrderView(
                        purchase_order_number=o.purchase_order_number,
                        factory_order_number=o.factory_order_number,
                        status_code=o.status_code,
                        lifecycle=lifecycle,
                        expected_ship_date=o.expected_ship_date,
                        expected_delivery_date=o.expected_delivery_date,
                        requested_in_hands_date=o.requested_in_hands_date,
                        days_late=days_late(reasons, o.expected_ship_date, o.expected_delivery_date, today)
                        if reasons
                        else 0,
                        delay_reasons=list(reasons),
                        is_delayed=bool(reasons),
                        at_risk=at_risk(reasons, o.expected_delivery_date, o.requested_in_hands_date),
                    )
                )
            page += 1
        out.sort(key=lambda d: (-d.days_late, d.purchase_order_number, d.factory_order_number))
        return OpenOrdersResult(
            as_of_business_date=today,
            orders=out,
            orders_scanned=scanned,
            truncated=total_pages > self._max_pages,
            source_system=SOURCE_SYSTEM,
            retrieved_at=self._clock(),
        )

    async def list_delayed_orders(self, limit: int) -> DelayedOrdersResult:
        today = self._business_today()
        delayed: list[DelayedOrderView] = []
        scanned, page, total_pages = 0, 1, 1
        while page <= min(total_pages, self._max_pages):
            orders, total_pages = await self._erp.get_open_orders_page(page, self._page_size)
            scanned += len(orders)
            for o in orders:
                lifecycle = lifecycle_for(o.status_code)
                reasons = delay_reasons(lifecycle, o.expected_ship_date, o.expected_delivery_date, today)
                if reasons:
                    delayed.append(
                        DelayedOrderView(
                            purchase_order_number=o.purchase_order_number,
                            factory_order_number=o.factory_order_number,
                            status_code=o.status_code,
                            lifecycle=lifecycle,
                            expected_ship_date=o.expected_ship_date,
                            expected_delivery_date=o.expected_delivery_date,
                            requested_in_hands_date=o.requested_in_hands_date,
                            days_late=days_late(
                                reasons, o.expected_ship_date, o.expected_delivery_date, today
                            ),
                            delay_reasons=list(reasons),
                        )
                    )
            page += 1
        hit_page_cap = total_pages > self._max_pages
        # Most overdue first, then by PO for a stable order.
        delayed.sort(key=lambda d: (-d.days_late, d.purchase_order_number, d.factory_order_number))
        return DelayedOrdersResult(
            as_of_business_date=today,
            orders=delayed[:limit],
            orders_scanned=scanned,
            truncated=hit_page_cap or len(delayed) > limit,
            source_system=SOURCE_SYSTEM,
            retrieved_at=self._clock(),
        )
